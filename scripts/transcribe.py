#!/usr/bin/env python
"""Transcribe + diarize a 16 kHz mono wav into a speaker-labelled transcript.

Usage:
    <skill>/venv/Scripts/python.exe scripts/transcribe.py <audio.wav> \
        [--out DIR] [--speakers N] [--threshold 0.7] [--language zh]

Outputs (in --out, default ./bili-insight-out/<wav-stem>/):
    transcript.json   full segments (start, end, speaker, text)
    transcript.md     compact by-speaker merged blocks (token-friendly)

Model paths default to <skill>/models/... and can be overridden with env
BILI_INSIGHT_MODELS.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import wave

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.environ.get("BILI_INSIGHT_MODELS", os.path.join(SKILL_DIR, "models"))
SENSEVOICE_DIR = os.path.join(MODELS, "sensevoice")
PYANNOTE = os.path.join(MODELS, "pyannote", "model.onnx")
CAMPP = os.path.join(MODELS, "campplus", "bitsy_adv.onnx")

_INSTALL_HINT = (
    "Missing Python dependency: {name}\n"
    "Run the one-shot installer (Windows PowerShell):\n"
    "    powershell -ExecutionPolicy Bypass -File scripts\\install.ps1\n"
    "or install manually into your current Python:\n"
    "    python -m pip install sherpa-onnx av imageio-ffmpeg numpy pillow\n"
    "(see README.md - Installation)"
)


def _require(name: str):
    """Import a third-party module, with an install hint when it is missing."""
    try:
        import importlib
        return importlib.import_module(name)
    except ImportError:
        raise SystemExit(_INSTALL_HINT.format(name=name)) from None


np = _require("numpy")
so = _require("sherpa_onnx")


def _require_models() -> None:
    """Fail early, with a clear hint, when the offline models are absent."""
    missing = [
        p for p in (
            os.path.join(SENSEVOICE_DIR, "model.int8.onnx"),
            os.path.join(SENSEVOICE_DIR, "tokens.txt"),
            PYANNOTE,
            CAMPP,
        )
        if not os.path.exists(p)
    ]
    if missing:
        raise SystemExit(
            "Missing model file(s):\n  " + "\n  ".join(missing) + "\n"
            "Download them (about 275 MB, from hf-mirror):\n"
            "    <venv>\\Scripts\\python.exe scripts\\download_models.py\n"
            "or run scripts\\install.ps1 (see README.md - Installation)"
        )


def load_wav(path: str):
    with wave.open(path, "rb") as w:
        sr = w.getframerate()
        nch = w.getnchannels()
        sw = w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sr != 16000 or nch != 1 or sw != 2:
        raise SystemExit(f"expected 16k mono s16 wav, got sr={sr} ch={nch} sw={sw}")
    return sr, np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def diarize(audio, sr: int, speakers: int, threshold: float):
    cfg = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=PYANNOTE),
            num_threads=8,
            provider="cpu",
        ),
        embedding=so.SpeakerEmbeddingExtractorConfig(
            model=CAMPP, num_threads=8, provider="cpu"
        ),
        clustering=so.FastClusteringConfig(num_clusters=speakers, threshold=threshold),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    sd = so.OfflineSpeakerDiarization(cfg)
    t0 = time.time()
    res = sd.process(audio)
    segs = res.sort_by_start_time()
    return segs, time.time() - t0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("wav")
    ap.add_argument("--out", default=None)
    ap.add_argument("--speakers", type=int, default=-1, help="number of speakers; -1 = auto")
    ap.add_argument("--threshold", type=float, default=0.7)
    ap.add_argument("--language", default="zh")
    ap.add_argument("--min-seg", type=float, default=0.3)
    args = ap.parse_args()

    _require_models()

    sr, audio = load_wav(args.wav)
    dur = len(audio) / sr

    segs, dt_diar = diarize(audio, sr, args.speakers, args.threshold)
    nspk = len({int(s.speaker) for s in segs})

    rec = so.OfflineRecognizer.from_sense_voice(
        model=os.path.join(SENSEVOICE_DIR, "model.int8.onnx"),
        tokens=os.path.join(SENSEVOICE_DIR, "tokens.txt"),
        num_threads=8,
        language=args.language,
        use_itn=True,
    )
    t0 = time.time()
    items = []
    for s in segs:
        if (s.end - s.start) < args.min_seg:
            continue
        a, b = int(s.start * sr), int(s.end * sr)
        chunk = audio[a:b]
        st = rec.create_stream()
        st.accept_waveform(sr, chunk)
        rec.decode_stream(st)
        items.append({
            "start": round(float(s.start), 2),
            "end": round(float(s.end), 2),
            "speaker": int(s.speaker),
            "text": st.result.text.strip(),
        })
    dt_asr = time.time() - t0

    out = args.out or os.path.join(os.getcwd(), "bili-insight-out", os.path.splitext(os.path.basename(args.wav))[0])
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "transcript.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)

    # by-speaker merged blocks (turn-based: consecutive same speaker within 5 s gap)
    blocks = []
    for it in items:
        if blocks and blocks[-1]["speaker"] == it["speaker"] and it["start"] - blocks[-1]["end"] <= 5.0:
            blocks[-1]["end"] = it["end"]
            blocks[-1]["text"] += it["text"]
        else:
            blocks.append({"start": it["start"], "end": it["end"], "speaker": it["speaker"], "text": it["text"]})
    lines = ["# Transcript (by speaker)", ""]
    for b in blocks:
        lines.append(f"[{b['start']:7.1f}–{b['end']:7.1f}] SPEAKER_{b['speaker']}: {b['text']}")
        lines.append("")
    with open(os.path.join(out, "transcript.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    sys.stdout.write(json.dumps({
        "ok": True,
        "duration_s": round(dur, 1),
        "speakers": nspk,
        "segments": len(items),
        "blocks": len(blocks),
        "diar_seconds": round(dt_diar, 1),
        "asr_seconds": round(dt_asr, 1),
        "realtime_factor": round(dur / max(1e-6, dt_diar + dt_asr), 1),
        "out": out,
        "files": ["transcript.json", "transcript.md"],
    }, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
