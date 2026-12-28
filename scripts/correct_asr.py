#!/usr/bin/env python
"""bili-insight ASR 二次纠正工具（候选错词检测 + 应用人工核实后的更正）。

为什么需要：SenseVoice 对专名/术语/同音词会写错（例：黎曼猜想 -> 李万猜想，千禧难题 -> 迁徙难题），
官方字幕没有、只能跑 ASR 的视频尤其明显。本脚本不自动改字——它把「疑似同音/近音错词」连同
视频自身的主题词库（标题/简介/标签/UP 名/评论/相关推荐/内置术语表）找出来，交给 agent 用
web_search / 画面抽帧 / 评论等证据逐条核实，再应用核实后的 corrections.json。

用法（$VPY = <skill>/venv/Scripts/python.exe）：
  $VPY scripts/correct_asr.py suggest <transcript> [--meta meta.json] [--comments comments_all.txt]
        [--related related.json] [--glossary references/glossary.md] [--out DIR] [--top 40] [--min-score 0.8]
  $VPY scripts/correct_asr.py apply <transcript> --corrections corrections.json [--out DIR] [--in-place]

<transcript> 支持：transcript.json（[{start,end,speaker,text}]）、subtitle.json（{items:[{from,to,content}]}）、
transcript.md（"[  12.3–  15.0] SPEAKER_0: ..."）、普通 .txt（按行）。

suggest 输出：<out>/asr_candidates.json + asr_candidates.md（候选错词、拼音、建议词、来源、上下文）。
apply 输出：corrected.json / corrected.md（或 --in-place 覆盖原文件）+ corrections_report.md。
"""
from __future__ import annotations

import argparse
import difflib
import io
import json
import os
import re
import sys
from collections import Counter

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_GLOSSARY = os.path.join(SKILL_DIR, "references", "glossary.md")

CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.\-+]{1,}")
MARK_RE = re.compile(r"【\?\s*([^】]*)】")


# --------------------------------------------------------------------------- pinyin
def _lazy_pinyin():
    try:
        from pypinyin import lazy_pinyin
        return lazy_pinyin
    except Exception:
        return None


_LP = _lazy_pinyin()


def py_syllables(text: str):
    """Return syllable list (no tones) for a CJK string, or None if pypinyin unavailable."""
    if _LP is None:
        return None
    out = []
    for ch in text:
        if not ("\u4e00" <= ch <= "\u9fff"):
            continue
        try:
            p = _LP(ch)
        except Exception:
            p = [ch]
        out.append(p[0] if p else ch)
    return out


def _init_final(syl: str):
    if syl[:2] in ("zh", "ch", "sh"):
        return syl[:2], syl[2:]
    if syl and syl[0] in "bpmfdtnlgkhjqxrzcsyw":
        return syl[0], syl[1:]
    return "", syl


def syl_sim(a: str, b: str) -> float:
    if a == b:
        return 1.0
    ia, fa = _init_final(a)
    ib, fb = _init_final(b)
    if ia == ib or fa == fb:
        return 0.6
    return 0.0


def py_sim(a, b) -> float:
    if not a or not b:
        return 0.0
    if len(a) != len(b):
        return difflib.SequenceMatcher(None, a, b).ratio()
    return sum(syl_sim(x, y) for x, y in zip(a, b)) / len(a)


# --------------------------------------------------------------------------- input
def load_segments(path: str):
    """Return (kind, segments, raw) where segments = [(start, text), ...]."""
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = f.read()
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        try:
            d = json.loads(raw)
        except Exception:
            d = None
        if isinstance(d, list) and d and isinstance(d[0], dict) and "text" in d[0]:
            return "transcript", [(float(x.get("start", 0) or 0), str(x.get("text", ""))) for x in d], d
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            segs = []
            for x in d["items"]:
                if isinstance(x, dict):
                    t = x.get("content", x.get("text", ""))
                    st = x.get("from", x.get("start", 0) or 0)
                    segs.append((float(st or 0), str(t or "")))
            return "subtitle", segs, d
        # unknown json: treat as text
    segs = []
    for line in raw.splitlines():
        m = re.match(r"^\s*\[\s*([\d.]+)\s*[–\-~]\s*[\d.]+\s*\]\s*(?:SPEAKER_\d+:\s*)?(.*)$", line)
        if m:
            segs.append((float(m.group(1)), m.group(2).strip()))
        elif line.strip() and not line.lstrip().startswith("#"):
            segs.append((0.0, line.strip()))
    return "text", segs, raw


def load_meta(path: str | None):
    if not path or not os.path.exists(path):
        return {}
    try:
        d = json.loads(open(path, "r", encoding="utf-8-sig").read())
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def load_comments(path: str | None):
    if not path or not os.path.exists(path):
        return []
    try:
        raw = open(path, "r", encoding="utf-8-sig").read()
    except Exception:
        return []
    if path.lower().endswith(".json"):
        try:
            d = json.loads(raw)
        except Exception:
            return [raw]
        out = []

        def walk(x):
            if isinstance(x, dict):
                msg = x.get("message") or x.get("content") or x.get("text")
                if isinstance(msg, str) and msg.strip():
                    out.append(msg)
                for v in x.values():
                    if isinstance(v, (dict, list)):
                        walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)

        walk(d)
        return out
    out = []
    for line in raw.splitlines():
        m = re.match(r"^\s*\[like\s+\d+\]\s*[^:：]+[:：]\s*(.*)$", line)
        if m:
            out.append(m.group(1).strip())
        elif line.strip() and not line.lstrip().startswith(("=", "#", "[")):
            out.append(line.strip())
    return out


def load_related(path: str | None):
    if not path or not os.path.exists(path):
        return []
    try:
        d = json.loads(open(path, "r", encoding="utf-8-sig").read())
    except Exception:
        return []
    out = []

    def walk(x):
        if isinstance(x, dict):
            t = x.get("title")
            if isinstance(t, str) and t.strip():
                out.append(t)
            for v in x.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(d)
    return out


def load_glossary(path: str | None):
    """Return (terms, pairs): terms = [term...], pairs = [(wrong, right)]."""
    terms, pairs = [], []
    if not path or not os.path.exists(path):
        return terms, pairs
    try:
        raw = open(path, "r", encoding="utf-8-sig").read()
    except Exception:
        return terms, pairs
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.lstrip("-* ").strip()
        if not line:
            continue
        if "=>" in line:
            a, b = [x.strip() for x in line.split("=>", 1)]
            if a and b:
                pairs.append((a, b))
            continue
        # drop trailing notes like （...） or (...) and " — ..."
        line = re.split(r"[（(]|\s[—–-]\s", line, maxsplit=1)[0].strip()
        if "|" in line:
            parts = [x.strip() for x in line.split("|") if x.strip()]
            if parts:
                terms.extend(parts)
        elif line:
            terms.append(line)
    return terms, pairs


# --------------------------------------------------------------------------- lexicon
def _cjk_ngrams(text: str, nmin=2, nmax=8):
    out = set()
    for run in CJK_RE.findall(text or ""):
        for n in range(nmin, min(nmax, len(run)) + 1):
            for i in range(len(run) - n + 1):
                out.add(run[i:i + n])
    return out


def build_lexicon(meta: dict, comments, related, glossary_terms):
    """term -> {"sources": set, "weight": float, "py": tuple}"""
    lex = {}

    def add(term, source, weight):
        term = (term or "").strip()
        if not term or len(term) < 2:
            return
        e = lex.get(term)
        if e is None:
            e = {"sources": set(), "weight": 0.0, "py": None}
            lex[term] = e
        e["sources"].add(source)
        e["weight"] = max(e["weight"], weight)

    for t in glossary_terms:
        add(t, "glossary", 1.0)

    title = str(meta.get("title") or "")
    desc = str(meta.get("desc") or "")
    owner = meta.get("owner") or {}
    if isinstance(owner, dict):
        owner = owner.get("name") or ""
    tags = meta.get("tags") or []
    tname = str(meta.get("tname") or "")

    # 自由文本（标题/简介/评论/相关推荐）的 n-gram 会产生大量「半个词」的垃圾词条
    # （如 "一个视频" 切出 "一个视" 去匹配 "一个是"），因此自由文本只收 >=4 字的 n-gram；
    # 术语表 / 标签 / UP 名不受此限（标签整串 + >=3 字 n-gram；UP 名整串）。
    for t in _cjk_ngrams(title, 4, 8):
        add(t, "title", 0.95)
    for t in _cjk_ngrams(desc, 4, 8):
        add(t, "desc", 0.8)
    if isinstance(owner, str) and owner.strip():
        add(owner.strip(), "owner", 0.9)
    for t in _cjk_ngrams(owner, 4, 8):
        add(t, "owner", 0.9)
    for t in _cjk_ngrams(tname, 4, 8):
        add(t, "tname", 0.85)
    if isinstance(tags, list):
        for tg in tags:
            s = str(tg).strip()
            if s:
                add(s, "tag", 0.9)
    # comments: keep n-grams seen at least twice (topic words)
    cc = Counter()
    for c in comments or []:
        for t in _cjk_ngrams(c, 4, 6):
            cc[t] += 1
    for t, n in cc.items():
        if n >= 2:
            add(t, "comments", 0.6)
    for r in related or []:
        for t in _cjk_ngrams(r, 4, 8):
            add(t, "related", 0.7)

    # pinyin cache
    for term, e in lex.items():
        e["py"] = py_syllables(term)
    return lex


def _signatures(py):
    """Yield (sig_key) for 1-position-different (initial/final-normalised) matching."""
    L = len(py)
    if L < 2:
        return
    for k in range(L):
        ini, fin = _init_final(py[k])
        for norm in (fin, ini):
            key = (L, k, tuple(py[:k] + [norm] + py[k + 1:]))
            yield key


def build_index(lex):
    idx = {}
    for term, e in lex.items():
        py = e["py"]
        if not py or len(py) < 3:
            continue
        for key in _signatures(py):
            idx.setdefault(key, set()).add(term)
    return idx


# --------------------------------------------------------------------------- suggest
def suggest(segments, lex, pairs, top=40, min_score=0.9):
    text_all = "\n".join(t for _, t in segments)
    # transcript n-gram counts (len 3..8) and pinyin cache
    cnt = Counter()
    runs = []
    for st, t in segments:
        for run in CJK_RE.findall(t or ""):
            runs.append((st, run))
            for n in range(3, min(9, len(run) + 1)):
                for i in range(len(run) - n + 1):
                    cnt[run[i:i + n]] += 1

    idx = build_index(lex)
    cands = {}
    for ng, c in cnt.items():
        if c > 4 or ng in lex:
            continue
        py = py_syllables(ng)
        if not py or len(py) < 3:
            continue
        hits = set()
        for key in _signatures(py):
            s = idx.get(key)
            if s:
                hits |= s
        if not hits:
            continue
        best = []
        for term in hits:
            e = lex[term]
            if len(term) != len(ng):
                continue
            sim = py_sim(py, e["py"])
            if sim < min_score:
                continue
            # require at least 2 exact syllables (or 1 exact for len 3)
            exact = sum(1 for a, b in zip(py, e["py"]) if a == b)
            if exact < (1 if len(ng) <= 3 else 2):
                continue
            bonus = 0.15 if "glossary" in e["sources"] else 0.0
            bonus += 0.08 if e["sources"] & {"title", "tag", "owner", "tname"} else 0.0
            score = min(1.0, sim + bonus)
            best.append({
                "term": term,
                "pinyin": " ".join(e["py"]),
                "similarity": round(sim, 3),
                "score": round(score, 3),
                "sources": sorted(e["sources"]),
            })
        if not best:
            continue
        best.sort(key=lambda x: (-x["score"], x["term"]))
        cands[ng] = {"wrong": ng, "pinyin": " ".join(py), "count": c, "suggestions": best[:3]}

    # glossary explicit pairs
    for wrong, right in pairs:
        if wrong in text_all:
            cands.setdefault(wrong, {"wrong": wrong, "pinyin": "", "count": text_all.count(wrong), "suggestions": []})
            c = cands[wrong]
            if not any(s["term"] == right for s in c["suggestions"]):
                c["suggestions"].insert(0, {"term": right, "pinyin": "", "similarity": 1.0, "score": 1.0, "sources": ["glossary-pair"]})
            c["count"] = max(c["count"], text_all.count(wrong))

    # existing uncertainty markers 【?...】
    for m in MARK_RE.finditer(text_all):
        inner = (m.group(1) or "").strip()
        ctx = text_all[max(0, m.start() - 14): m.end() + 8].replace("\n", " ")
        key = "【?】" + (inner[:20] if inner else str(m.start()))
        cands[key] = {
            "wrong": "【?】" + (inner if inner else ""),
            "pinyin": "",
            "count": 1,
            "suggestions": ([{"term": inner, "pinyin": "", "similarity": 1.0, "score": 1.0, "sources": ["marker"]}] if inner else []),
            "context": ctx,
        }

    # de-noise: drop candidates that are substrings of a longer candidate with same suggestion
    # 1) 候选几乎就是某个完整词库词 + 1 个字（如 "载人飞船飞" = "载人飞船" + "飞"）——多半是词边界切出来的假候选
    long_terms = [t for t in lex if len(t) >= 4 and not t.startswith("【")]
    for ng in list(cands.keys()):
        if ng.startswith("【?】"):
            continue
        if any(t in ng and len(t) >= len(ng) - 1 for t in long_terms):
            cands.pop(ng, None)
    # 2) 短候选是某个长候选的子串（如 "人飞船飞" ⊂ "载人飞船飞"）——一并去掉
    for ng in list(cands.keys()):
        if ng.startswith("【?】"):
            continue
        if any(ng != other and ng in other for other in cands):
            cands.pop(ng, None)

    drop = set()
    keys = [k for k in cands if not k.startswith("【?】")]
    for a in keys:
        for b in keys:
            if a != b and a in b and len(a) < len(b):
                ta = {s["term"] for s in cands[a]["suggestions"]}
                tb = {s["term"] for s in cands[b]["suggestions"]}
                if ta & tb:
                    drop.add(a)
                    break
    out = []
    for key, c in cands.items():
        if key in drop:
            continue
        # context
        ctxs = []
        for st, t in segments:
            pos = t.find(key if not key.startswith("【?】") else "【?")
            if pos >= 0:
                s = max(0, pos - 16)
                e = min(len(t), pos + len(key) + 16)
                ctxs.append({"t": round(st, 1), "text": t[s:e]})
                if len(ctxs) >= 3:
                    break
        c["contexts"] = ctxs or ([{"t": 0, "text": c.get("context", "")}] if c.get("context") else [])
        c.pop("context", None)
        out.append(c)

    def rank(c):
        s = c["suggestions"][0]["score"] if c["suggestions"] else 0.0
        return (0 if c["wrong"].startswith("【?】") else 1, -s)

    out.sort(key=rank)
    return out[:top]


# --------------------------------------------------------------------------- apply
def apply_corrections(segments, corrections):
    applied = []
    order = sorted(corrections, key=lambda x: -len(x["wrong"]))
    for corr in order:
        wrong, right = corr["wrong"], corr["right"]
        n = 0
        for i, (st, t) in enumerate(segments):
            if wrong and wrong in t:
                n += t.count(wrong)
                segments[i] = (st, t.replace(wrong, right))
        applied.append({"wrong": wrong, "right": right, "count": n, "evidence": corr.get("evidence", "")})
    return applied


def write_outputs(kind, segments, raw, out_dir, base):
    os.makedirs(out_dir, exist_ok=True)
    if kind == "transcript":
        data = [{"start": st, "end": None, "speaker": None, "text": t} for st, t in segments]
        p = os.path.join(out_dir, base + ".json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    elif kind == "subtitle":
        items = [{"from": st, "to": None, "content": t} for st, t in segments]
        p = os.path.join(out_dir, base + ".json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"items": items}, f, ensure_ascii=False, indent=1)
    lines = []
    for st, t in segments:
        lines.append(f"[{st:7.1f}] {t}")
    p2 = os.path.join(out_dir, base + ".txt")
    with open(p2, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return [p, p2]


# --------------------------------------------------------------------------- main
def cmd_suggest(args):
    kind, segs, raw = load_segments(args.transcript)
    meta = load_meta(args.meta)
    comments = load_comments(args.comments)
    related = load_related(args.related)
    gterms, gpairs = load_glossary(args.glossary or DEFAULT_GLOSSARY)
    lex = build_lexicon(meta, comments, related, gterms)
    cands = suggest(segs, lex, gpairs, top=args.top, min_score=args.min_score)
    out_dir = args.out or os.path.dirname(os.path.abspath(args.transcript))
    os.makedirs(out_dir, exist_ok=True)
    jp = os.path.join(out_dir, "asr_candidates.json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"ok": True, "glossary_terms": len(gterms), "pairs": len(gpairs), "lexicon": len(lex), "candidates": cands}, f, ensure_ascii=False, indent=1)

    buf = io.StringIO()
    buf.write("# ASR 疑似错词候选（suggest）\n\n")
    buf.write(f"- 词库：术语表 {len(gterms)} 条、同音误识对 {len(gpairs)} 条、视频词条 {len(lex)} 条\n")
    buf.write(f"- 候选：{len(cands)} 条。**下面只是候选，必须逐条用证据核实后再改**（标题/简介/标签/评论/画面字幕/web_search）；拿不准保留原文并标【?】\n\n")
    buf.write("| # | 原文（疑似错） | 拼音 | 候选更正 | 来源 | 上下文 |\n|---|---|---|---|---|---|\n")
    for i, c in enumerate(cands, 1):
        sug = "; ".join(f"{s['term']}({s['score']}, {','.join(s['sources'])})" for s in c["suggestions"]) or "—"
        ctx = c["contexts"][0]["text"] if c["contexts"] else ""
        ctx = ctx.replace("|", "/").replace("\n", " ")[:70]
        buf.write(f"| {i} | {c['wrong']} | {c['pinyin']} | {sug} | {', '.join(c.get('sources', []))} | {ctx} |\n")
    mp = os.path.join(out_dir, "asr_candidates.md")
    with open(mp, "w", encoding="utf-8") as f:
        f.write(buf.getvalue())
    print(json.dumps({"ok": True, "candidates": len(cands), "files": [jp, mp]}, ensure_ascii=False))


def cmd_apply(args):
    kind, segs, raw = load_segments(args.transcript)
    with open(args.corrections, "r", encoding="utf-8-sig") as f:
        corr = json.load(f)
    if isinstance(corr, dict):
        corr = [{"wrong": k, "right": v} for k, v in corr.items()]
    corr = [{"wrong": str(c.get("wrong", "")), "right": str(c.get("right", "")), "evidence": c.get("evidence", "")} for c in corr if c.get("wrong") and c.get("right") is not None]
    applied = apply_corrections(segs, corr)
    out_dir = args.out or os.path.dirname(os.path.abspath(args.transcript))
    base = "corrected"
    files = write_outputs(kind, segs, raw, out_dir, base)
    buf = io.StringIO()
    buf.write("# ASR 二次纠正报告（apply）\n\n")
    buf.write("| 原文（错） | 更正 | 替换次数 | 依据 |\n|---|---|---|---|\n")
    for a in applied:
        buf.write(f"| {a['wrong']} | {a['right']} | {a['count']} | {str(a['evidence']).replace('|','/')} |\n")
    buf.write(f"\n合计替换 {sum(a['count'] for a in applied)} 处。\n")
    rp = os.path.join(out_dir, "corrections_report.md")
    with open(rp, "w", encoding="utf-8") as f:
        f.write(buf.getvalue())
    print(json.dumps({"ok": True, "applied": applied, "total": sum(a["count"] for a in applied), "files": files + [rp]}, ensure_ascii=False))


def main() -> None:
    ap = argparse.ArgumentParser(description="bili-insight ASR 二次纠正：候选错词检测 + 应用核实后的更正")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("suggest", help="找疑似同音/近音错词候选（不自动改）")
    s.add_argument("transcript")
    s.add_argument("--meta", default=None)
    s.add_argument("--comments", default=None)
    s.add_argument("--related", default=None)
    s.add_argument("--glossary", default=None)
    s.add_argument("--out", default=None)
    s.add_argument("--top", type=int, default=40)
    s.add_argument("--min-score", type=float, default=0.9)
    s.set_defaults(func=cmd_suggest)

    a = sub.add_parser("apply", help="应用核实后的 corrections.json")
    a.add_argument("transcript")
    a.add_argument("--corrections", required=True)
    a.add_argument("--out", default=None)
    a.add_argument("--in-place", action="store_true")
    a.set_defaults(func=cmd_apply)

    args = ap.parse_args()
    if args.cmd == "suggest":
        cmd_suggest(args)
    else:
        cmd_apply(args)


if __name__ == "__main__":
    main()
