import os, sys, time, urllib.request

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.environ.get("BILI_INSIGHT_MODELS", os.path.join(SKILL_DIR, "models"))
BASE = "https://hf-mirror.com"
REFRESH = "--refresh" in sys.argv[1:]

FILES = [
    ("csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17", "model.int8.onnx", "sensevoice/model.int8.onnx"),
    ("csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17", "tokens.txt", "sensevoice/tokens.txt"),
    ("csukuangfj/sherpa-onnx-pyannote-segmentation-3-0", "model.onnx", "pyannote/model.onnx"),
    ("bitsydarel/campplus-onnx", "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx", "campplus/bitsy_adv.onnx"),
]

def download(repo, fname, rel):
    dst = os.path.join(MODELS, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if not REFRESH and os.path.exists(dst) and os.path.getsize(dst) > 0:
        print(f"SKIP exists {rel} {os.path.getsize(dst):,}", flush=True)
        return True
    url = f"{BASE}/{repo}/resolve/main/{fname}"
    tmp = dst + ".part"
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
        os.replace(tmp, dst)
        dt = time.time() - t0
        print(f"OK {rel} {done:,} bytes in {dt:.1f}s ({done/1e6/dt:.2f} MB/s)", flush=True)
        return True
    except Exception as e:
        print(f"FAIL {rel}: {type(e).__name__}: {str(e)[:150]}", flush=True)
        try: os.remove(tmp)
        except Exception: pass
        return False

ok = True
for repo, fname, rel in FILES:
    if not download(repo, fname, rel):
        ok = False
print("ALL_OK" if ok else "SOME_FAILED")
