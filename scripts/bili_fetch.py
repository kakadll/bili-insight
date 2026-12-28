#!/usr/bin/env python
"""Fetch Bilibili metadata / subtitles / audio stream / video snapshots.

Run with the skill venv:
    <skill>/venv/Scripts/python.exe scripts/bili_fetch.py <command> ...

Commands:
    meta <url|bvid>
    subtitle <url|bvid> [--out DIR] [--page N]
    audio <url|bvid> --out DIR [--page N] [--max-seconds N]
    shots <url|bvid> --out DIR [--every SEC] [--at t1,t2,...] [--page N]
    frame <url|bvid> --out DIR --at t [--page N] [--keep-video]

All output to stdout is compact JSON (no secrets).
SESSDATA is read from $BILI_SESSDATA or <skill-dir>/sessdata and is
never printed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
API = "https://api.bilibili.com"
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Prefer the credential shipped inside the skill dir; fall back to the old
# DSH location so a moved/copied skill keeps working.
SESSDATA_FILE = os.path.join(SKILL_DIR, "sessdata")
SESSDATA_FILE_FALLBACK = os.path.join(os.path.expanduser("~"), ".dsh", "bili-insight", "sessdata")


_INSTALL_HINT = (
    "Missing Python dependency: {name}\n"
    "Run the one-shot installer (Windows PowerShell):\n"
    "    powershell -ExecutionPolicy Bypass -File scripts\\install.ps1\n"
    "or install manually into your current Python:\n"
    "    python -m pip install sherpa-onnx av imageio-ffmpeg numpy pillow\n"
    "(see README.md - Installation)"
)


def _need_import(name: str):
    """Import a third-party module, with an install hint when it is missing."""
    try:
        import importlib
        return importlib.import_module(name)
    except ImportError:
        raise SystemExit(_INSTALL_HINT.format(name=name)) from None


def emit(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def read_sessdata() -> str:
    v = os.environ.get("BILI_SESSDATA", "").strip()
    if v:
        return v
    for path in (SESSDATA_FILE, SESSDATA_FILE_FALLBACK):
        try:
            with open(path, "r", encoding="utf-8") as f:
                s = f.read().strip()
            if s:
                return s
        except OSError:
            continue
    return ""


def bvid_of(text: str) -> str:
    m = re.search(r"BV[0-9A-Za-z]{10}", text or "")
    if not m:
        raise SystemExit(f"cannot find BV id in: {text!r}")
    return m.group(0)


def _with_retry(fn, tries: int = 6, delay: float = 1.5):
    """api.bilibili.com TLS handshake is flaky on this host; retry."""
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - retry any network error
            last = e
            time.sleep(delay)
    raise last


def http_get(url: str, referer: str | None = None, timeout: int = 30) -> bytes:
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer

    def _do():
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    return _with_retry(_do)


def http_json(url: str, referer: str | None = None, timeout: int = 30, cookie: str = "") -> dict:
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    if cookie:
        headers["Cookie"] = cookie

    def _do():
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    return _with_retry(_do)


def get_view(bvid: str) -> dict:
    d = http_json(f"{API}/x/web-interface/view?bvid={bvid}", referer="https://www.bilibili.com/")
    if d.get("code") != 0:
        raise SystemExit(f"view failed: {d.get('code')} {d.get('message')}")
    return d["data"]


def pick_page(view: dict, page: int) -> dict:
    pages = view.get("pages") or []
    if not pages:
        return {"cid": view["cid"], "page": 1, "part": view.get("title", ""), "duration": view.get("duration", 0)}
    for p in pages:
        if int(p.get("page", 0)) == page:
            return p
    return pages[0]


# ---------- WBI signing ----------
_MIXIN_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]


def _wbi_keys() -> tuple[str, str]:
    d = http_json(f"{API}/x/web-interface/nav", referer="https://www.bilibili.com/")
    wbi = (d.get("data") or {}).get("wbi_img") or {}
    img = wbi.get("img_url", "").rsplit("/", 1)[-1].split(".")[0]
    sub = wbi.get("sub_url", "").rsplit("/", 1)[-1].split(".")[0]
    return img, sub


def _sign(params: dict) -> dict:
    img, sub = _wbi_keys()
    mixin = "".join((img + sub)[i] for i in _MIXIN_TAB if i < len(img + sub))[:32]
    p = {k: str(v) for k, v in params.items()}
    p["wts"] = str(int(time.time()))
    # WBI requires filtering these chars from values
    clean = {}
    for k, v in p.items():
        clean[k] = "".join(ch for ch in v if ch not in "!'()*")
    q = urllib.parse.urlencode(sorted(clean.items()))
    clean["w_rid"] = hashlib.md5((q + mixin).encode("utf-8")).hexdigest()
    return clean


# ---------- commands ----------
def cmd_meta(args) -> None:
    bvid = bvid_of(args.target)
    v = get_view(bvid)
    pages = v.get("pages") or []
    tags = []
    try:
        td = http_json(f"{API}/x/tag/archive/tags?bvid={bvid}", referer=f"https://www.bilibili.com/video/{bvid}/")
        if td.get("code") == 0:
            tags = [t.get("tag_name") for t in (td.get("data") or []) if t.get("tag_name")]
    except Exception:
        tags = []
    emit({
        "ok": True,
        "bvid": v.get("bvid"),
        "title": v.get("title"),
        "duration": v.get("duration"),
        "duration_text": v.get("duration", 0),
        "owner": {"mid": (v.get("owner") or {}).get("mid"), "name": (v.get("owner") or {}).get("name")},
        "desc": (v.get("desc") or "")[:800],
        "tname": v.get("tname") or "",
        "tags": tags,
        "stats": v.get("stat"),
        "pages": [{"page": p.get("page"), "cid": p.get("cid"), "part": p.get("part"), "duration": p.get("duration")} for p in pages],
    })


def cmd_subtitle(args) -> None:
    bvid = bvid_of(args.target)
    v = get_view(bvid)
    pg = pick_page(v, args.page)
    cid = pg["cid"]
    sess = read_sessdata()
    cookie = f"SESSDATA={sess}" if sess else ""
    params = _sign({"bvid": bvid, "cid": cid})
    qs = urllib.parse.urlencode(params)
    try:
        d = http_json(
            f"{API}/x/player/wbi/v2?{qs}",
            referer=f"https://www.bilibili.com/video/{bvid}",
            cookie=cookie,
        )
    except Exception as e:
        emit({"ok": False, "reason": f"request failed: {type(e).__name__}: {e}"})
        return
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    data = d.get("data") or {}
    sub_obj = data.get("subtitle") or {}
    subs = sub_obj.get("subtitles") or data.get("subtitles") or []
    if not subs:
        emit({
            "ok": False,
            "reason": "no subtitles",
            "need_login": bool(data.get("need_login_subtitle")),
            "has_cookie": bool(sess),
        })
        return
    # prefer Chinese
    def rank(s):
        lan = (s.get("lan") or "").lower()
        return (0 if lan.startswith("zh") else 1, 0 if s.get("type") == 0 else 1)
    subs.sort(key=rank)
    s = subs[0]
    url = s.get("subtitle_url") or ""
    if url.startswith("//"):
        url = "https:" + url
    try:
        body = json.loads(http_get(url, referer=f"https://www.bilibili.com/video/{bvid}").decode("utf-8"))
        items = body.get("body") or []
    except Exception as e:
        emit({"ok": False, "reason": f"subtitle download failed: {type(e).__name__}: {e}"})
        return
    out = args.out or os.path.join(os.getcwd(), "bili-insight-out", bvid)
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "subtitle.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"language": s.get("lan"), "lan_doc": s.get("lan_doc"), "items": items}, f, ensure_ascii=False)
    emit({"ok": True, "language": s.get("lan"), "lan_doc": s.get("lan_doc"), "items": len(items), "file": path})


def _download_to(url: str, dst: str, referer: str | None = None, timeout: int = 120) -> int:
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    n = 0
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dst, "wb") as f:
        while True:
            chunk = r.read(1024 * 512)
            if not chunk:
                break
            f.write(chunk)
            n += len(chunk)
    return n


def cmd_audio(args) -> None:
    bvid = bvid_of(args.target)
    v = get_view(bvid)
    pg = pick_page(v, args.page)
    cid = pg["cid"]
    d = http_json(
        f"{API}/x/player/playurl?bvid={bvid}&cid={cid}&fnval=16&fourk=0",
        referer=f"https://www.bilibili.com/video/{bvid}",
    )
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"playurl code={d.get('code')} {d.get('message')}"})
        return
    dash = (d.get("data") or {}).get("dash") or {}
    auds = dash.get("audio") or []
    if not auds:
        emit({"ok": False, "reason": "no audio stream"})
        return
    a = max(auds, key=lambda x: x.get("bandwidth") or 0)
    url = a.get("baseUrl") or (a.get("backupUrl") or [None])[0]
    out = args.out or os.path.join(os.getcwd(), "bili-insight-out", bvid)
    os.makedirs(out, exist_ok=True)
    m4s = os.path.join(out, "audio.m4s")
    t0 = time.time()
    n = _download_to(url, m4s, referer=f"https://www.bilibili.com/video/{bvid}")
    # decode to 16k mono wav
    np = _need_import("numpy")
    av = _need_import("av")
    import wave

    c = av.open(m4s)
    stream = c.streams.audio[0]
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    chunks = []
    total = 0
    limit = args.max_seconds
    for frame in c.decode(stream):
        for rf in resampler.resample(frame):
            arr = rf.to_ndarray().reshape(-1)
            chunks.append(arr)
            total += len(arr)
        if limit and total >= limit * 16000:
            break
    c.close()
    if not chunks:
        emit({"ok": False, "reason": "decode produced no audio"})
        return
    audio = np.concatenate(chunks).astype(np.int16)
    if limit:
        audio = audio[: limit * 16000]
    wav = os.path.join(out, "audio.wav")
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(audio.tobytes())
    # drop m4s to save disk
    try:
        os.remove(m4s)
    except OSError:
        pass
    emit({
        "ok": True,
        "wav": wav,
        "seconds": round(len(audio) / 16000, 1),
        "audio_id": a.get("id"),
        "bandwidth": a.get("bandwidth"),
        "download_seconds": round(time.time() - t0, 1),
        "bytes": int(n),
    })


def cmd_shots(args) -> None:
    """Cheap frames from Bilibili's videoshot sprites (~every 6 s, 480x270)."""
    Image = _need_import("PIL").Image
    import io

    bvid = bvid_of(args.target)
    v = get_view(bvid)
    pg = pick_page(v, args.page)
    cid = pg["cid"]
    d = http_json(
        f"{API}/x/player/videoshot?bvid={bvid}&cid={cid}&index=1",
        referer=f"https://www.bilibili.com/video/{bvid}",
    )
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"videoshot code={d.get('code')} {d.get('message')}"})
        return
    data = d.get("data") or {}
    images = data.get("image") or []
    index = data.get("index") or []
    xlen = int(data.get("img_x_len") or 10)
    ylen = int(data.get("img_y_len") or 10)
    cw = int(data.get("img_x_size") or 480)
    ch = int(data.get("img_y_size") or 270)
    if not images or not index:
        emit({"ok": False, "reason": "no videoshot data"})
        return
    per = xlen * ylen
    # choose times
    times: list[float] = []
    if args.at:
        times = [float(x) for x in args.at.split(",") if x.strip()]
    elif args.every:
        step = float(args.every)
        dur = v.get("duration", 0)
        t = 0.0
        while t <= dur:
            times.append(t)
            t += step
    if not times:
        emit({"ok": False, "reason": "specify --every SEC or --at t1,t2"})
        return
    # map to nearest index entry
    picks = []
    for t in times:
        j = min(range(len(index)), key=lambda k: abs(index[k] - t))
        picks.append((t, j))
    needed = sorted({j // per for _, j in picks})
    out = args.out or os.path.join(os.getcwd(), "bili-insight-out", bvid)
    frames_dir = os.path.join(out, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    sprites = {}
    for si in needed:
        u = images[si]
        if u.startswith("//"):
            u = "https:" + u
        raw = http_get(u, referer=f"https://www.bilibili.com/video/{bvid}")
        sprites[si] = Image.open(io.BytesIO(raw)).convert("RGB")
    saved = []
    for t, j in picks:
        si = j // per
        cell = j % per
        row, col = divmod(cell, xlen)
        im = sprites[si]
        box = (col * cw, row * ch, (col + 1) * cw, (row + 1) * ch)
        cellimg = im.crop(box)
        name = f"shot_{int(index[j]):06d}s.png"
        p = os.path.join(frames_dir, name)
        cellimg.save(p)
        saved.append({"t": index[j], "path": p})
    emit({"ok": True, "frames": saved, "cell": [cw, ch]})


def cmd_frame(args) -> None:
    """Precise frame via full video stream + ffmpeg seek (expensive; on demand)."""
    import subprocess
    imageio_ffmpeg = _need_import("imageio_ffmpeg")

    bvid = bvid_of(args.target)
    v = get_view(bvid)
    pg = pick_page(v, args.page)
    cid = pg["cid"]
    d = http_json(
        f"{API}/x/player/playurl?bvid={bvid}&cid={cid}&fnval=16&fourk=0",
        referer=f"https://www.bilibili.com/video/{bvid}",
    )
    dash = (d.get("data") or {}).get("dash") or {}
    vids = dash.get("video") or []
    if not vids:
        emit({"ok": False, "reason": "no video stream"})
        return
    avc = [s for s in vids if "avc" in (s.get("codecs") or "")]
    best = max(avc or vids, key=lambda s: (s.get("height") or 0))
    url = best.get("baseUrl") or (best.get("backupUrl") or [None])[0]
    out = args.out or os.path.join(os.getcwd(), "bili-insight-out", bvid)
    os.makedirs(out, exist_ok=True)
    mp4 = os.path.join(out, "_video_tmp.mp4")
    n = _download_to(url, mp4, referer=f"https://www.bilibili.com/video/{bvid}", timeout=300)
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    frames_dir = os.path.join(out, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    saved = []
    for t in [float(x) for x in args.at.split(",") if x.strip()]:
        p = os.path.join(frames_dir, f"frame_{int(t):06d}s.png")
        subprocess.run(
            [ff, "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", mp4,
             "-frames:v", "1", "-y", p],
            check=True,
        )
        saved.append({"t": t, "path": p})
    if not args.keep_video:
        try:
            os.remove(mp4)
        except OSError:
            pass
    emit({"ok": True, "frames": saved, "video_bytes": n, "height": best.get("height")})


def _cookie() -> str:
    s = read_sessdata()
    return f"SESSDATA={s}" if s else ""


def cmd_comments(args) -> None:
    """Top comments (works anonymous; richer with cookie)."""
    bvid = bvid_of(args.target)
    v = get_view(bvid)
    aid = v.get("aid")
    d = http_json(
        f"{API}/x/v2/reply?type=1&oid={aid}&sort=2&ps={args.max}&pn={args.page}",
        referer=f"https://www.bilibili.com/video/{bvid}",
        cookie=_cookie(),
    )
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    replies = ((d.get("data") or {}).get("replies") or [])[: args.max]
    out = []
    for r in replies:
        out.append({
            "like": r.get("like"),
            "user": (r.get("member") or {}).get("uname"),
            "message": ((r.get("content") or {}).get("message") or "")[:500],
            "replies": r.get("rcount"),
        })
    emit({"ok": True, "total": (d.get("data") or {}).get("page", {}).get("count"), "comments": out})


def cmd_related(args) -> None:
    bvid = bvid_of(args.target)
    d = http_json(
        f"{API}/x/web-interface/archive/related?bvid={bvid}",
        referer=f"https://www.bilibili.com/video/{bvid}",
        cookie=_cookie(),
    )
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    items = (d.get("data") or [])[: args.max]
    out = [{"bvid": x.get("bvid"), "title": x.get("title"),
            "up": (x.get("owner") or {}).get("name"),
            "view": (x.get("stat") or {}).get("view")} for x in items]
    emit({"ok": True, "related": out})


def _strip_em(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s or "")


def cmd_search(args) -> None:
    import urllib.parse as up
    kw = up.quote(args.keyword)
    st = "video" if args.type == "video" else "bili_user"
    d = http_json(
        f"{API}/x/web-interface/search/type?search_type={st}&keyword={kw}&page={args.page}",
        referer="https://www.bilibili.com/",
        cookie=_cookie(),
    )
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    res = (d.get("data") or {}).get("result") or []
    out = []
    for r in res[: args.max]:
        if args.type == "video":
            out.append({"bvid": r.get("bvid"), "title": _strip_em(r.get("title")),
                        "up": r.get("author"), "view": r.get("play"),
                        "duration": r.get("duration"), "pubdate": r.get("pubdate")})
        else:
            out.append({"mid": r.get("mid"), "name": r.get("uname"),
                        "fans": r.get("fans"), "videos": r.get("videos"),
                        "sign": (r.get("usign") or "")[:80]})
    emit({"ok": True, "type": args.type, "results": out})


def cmd_hot(args) -> None:
    d = http_json(
        f"{API}/x/web-interface/popular?pn={args.page}&ps={args.max}",
        referer="https://www.bilibili.com/",
        cookie=_cookie(),
    )
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    lst = ((d.get("data") or {}).get("list") or [])[: args.max]
    out = [{"bvid": x.get("bvid"), "title": x.get("title"),
            "up": (x.get("owner") or {}).get("name"),
            "view": (x.get("stat") or {}).get("view"),
            "like": (x.get("stat") or {}).get("like")} for x in lst]
    emit({"ok": True, "hot": out})


def cmd_rank(args) -> None:
    d = http_json(
        f"{API}/x/web-interface/ranking/v2?rid=0&type=all",
        referer="https://www.bilibili.com/",
        cookie=_cookie(),
    )
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    lst = ((d.get("data") or {}).get("list") or [])[: args.max]
    out = [{"bvid": x.get("bvid"), "title": x.get("title"),
            "up": (x.get("owner") or {}).get("name"),
            "view": (x.get("stat") or {}).get("view"),
            "like": (x.get("stat") or {}).get("like")} for x in lst]
    emit({"ok": True, "rank": out})


def cmd_up(args) -> None:
    mid = args.mid
    out = {"ok": True, "mid": mid}
    try:
        d = http_json(f"{API}/x/web-interface/card?mid={mid}",
                      referer="https://www.bilibili.com/", cookie=_cookie())
        card = (d.get("data") or {}).get("card") or {}
        out["name"] = card.get("name")
        out["fans"] = card.get("fans")
        out["sign"] = (card.get("sign") or "")[:200]
    except Exception as e:
        out["card_error"] = f"{type(e).__name__}: {e}"
    try:
        d2 = http_json(f"{API}/x/relation/stat?vmid={mid}",
                       referer="https://www.bilibili.com/", cookie=_cookie())
        out["following"] = (d2.get("data") or {}).get("following")
    except Exception:
        pass
    emit(out)


def cmd_up_videos(args) -> None:
    params = _sign({"mid": str(args.mid), "pn": "1", "ps": str(args.max), "order": "pubdate"})
    qs = urllib.parse.urlencode(params)
    d = http_json(f"{API}/x/space/wbi/arc/search?{qs}",
                  referer=f"https://space.bilibili.com/{args.mid}",
                  cookie=_cookie())
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    vl = (((d.get("data") or {}).get("list") or {}).get("vlist") or [])[: args.max]
    out = [{"bvid": x.get("bvid"), "title": x.get("title"),
            "view": x.get("play"), "length": x.get("length"),
            "created": x.get("created")} for x in vl]
    emit({"ok": True, "videos": out})


def cmd_favorites(args) -> None:
    mid = args.mid or ""
    if not mid:
        sess = read_sessdata()
        d = http_json(f"{API}/x/web-interface/nav", referer="https://www.bilibili.com/",
                      cookie=_cookie())
        mid = str(((d.get("data") or {}).get("mid") or ""))
        if not mid:
            emit({"ok": False, "reason": "not logged in and no --mid"})
            return
    if args.folder:
        d = http_json(f"{API}/x/v3/fav/resource/list?media_id={args.folder}&pn=1&ps={args.max}",
                      referer=f"https://space.bilibili.com/{mid}/favlist",
                      cookie=_cookie())
        if d.get("code") != 0:
            emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
            return
        medias = ((d.get("data") or {}).get("medias") or [])[: args.max]
        emit({"ok": True, "folder": args.folder,
              "videos": [{"bvid": m.get("bvid"), "title": m.get("title"),
                          "up": (m.get("upper") or {}).get("name")} for m in medias]})
    else:
        d = http_json(f"{API}/x/v3/fav/folder/created/list-all?up_mid={mid}",
                      referer=f"https://space.bilibili.com/{mid}/favlist",
                      cookie=_cookie())
        if d.get("code") != 0:
            emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
            return
        folders = (d.get("data") or {}).get("list") or []
        emit({"ok": True, "folders": [{"id": f.get("id"), "title": f.get("title"),
                                       "count": f.get("media_count")} for f in folders]})


def cmd_history(args) -> None:
    d = http_json(f"{API}/x/web-interface/history/cursor?max=0&view_at=0&business=archive&ps={args.max}",
                  referer="https://www.bilibili.com/", cookie=_cookie())
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    lst = ((d.get("data") or {}).get("list") or [])[: args.max]
    emit({"ok": True, "history": [
        {"bvid": (x.get("history") or {}).get("bvid") or x.get("bvid"),
         "title": x.get("title"),
         "up": x.get("author_name"),
         "progress": x.get("progress"),
         "duration": x.get("duration")} for x in lst]})


def cmd_whoami(args) -> None:
    d = http_json(f"{API}/x/web-interface/nav", referer="https://www.bilibili.com/", cookie=_cookie())
    data = d.get("data") or {}
    emit({"ok": True, "logged_in": bool(data.get("isLogin")), "uname": data.get("uname"),
          "mid": data.get("mid"), "level": (data.get("level_info") or {}).get("current_level")})


def cmd_toview(args) -> None:
    # The endpoint returns the whole list regardless of ps in practice; always
    # ask for a large page, then slice locally to --max (0 = all).
    d = http_json(f"{API}/x/v2/history/toview?ps=200",
                  referer="https://www.bilibili.com/", cookie=_cookie())
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    data = d.get("data") or {}
    all_list = data.get("list") or []
    total = data.get("count")
    limit = args.max or len(all_list)
    lst = all_list[:limit]
    emit({"ok": True, "total": total if total is not None else len(all_list),
          "shown": len(lst),
          "toview": [{"bvid": x.get("bvid"), "title": x.get("title"),
                      "up": (x.get("owner") or {}).get("name"),
                      "duration": x.get("duration"),
                      "progress": x.get("progress")} for x in lst]})


def cmd_followings(args) -> None:
    sess = read_sessdata()
    if not sess:
        emit({"ok": False, "reason": "needs SESSDATA"})
        return
    nav = http_json(f"{API}/x/web-interface/nav", referer="https://www.bilibili.com/", cookie=_cookie())
    mid = str(((nav.get("data") or {}).get("mid") or ""))
    if not mid:
        emit({"ok": False, "reason": "not logged in"})
        return
    params = _sign({"vmid": mid, "pn": "1", "ps": str(args.max)})
    qs = urllib.parse.urlencode(params)
    d = http_json(f"{API}/x/relation/followings?{qs}",
                  referer="https://www.bilibili.com/", cookie=_cookie())
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    lst = ((d.get("data") or {}).get("list") or [])[: args.max]
    emit({"ok": True, "followings": [{"mid": x.get("mid"), "uname": x.get("uname"),
                                      "sign": (x.get("sign") or "")[:60]} for x in lst]})


def cmd_ai_summary(args) -> None:
    """Bilibili official AI summary (requires login + WBI)."""
    bvid = bvid_of(args.target)
    v = get_view(bvid)
    params = _sign({"bvid": bvid, "cid": v.get("cid"), "up_mid": (v.get("owner") or {}).get("mid")})
    qs = urllib.parse.urlencode(params)
    d = http_json(f"{API}/x/web-interface/view/conclusion/get?{qs}",
                  referer=f"https://www.bilibili.com/video/{bvid}", cookie=_cookie())
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    data = d.get("data") or {}
    mr = data.get("model_result") or {}
    emit({"ok": True, "status": data.get("status"), "summary": mr.get("summary"),
          "outline": mr.get("outline"), "result_type": mr.get("result_type")})


def cmd_dynamic(args) -> None:
    d = http_json(
        f"{API}/x/polymer/web-dynamic/v1/feed/all?timezone_offset=-480&type=all&offset=&page=1",
        referer="https://www.bilibili.com/", cookie=_cookie())
    if d.get("code") != 0:
        emit({"ok": False, "reason": f"code={d.get('code')} {d.get('message')}"})
        return
    items = ((d.get("data") or {}).get("items") or [])[: args.max]
    out = []
    for it in items:
        mod = it.get("modules") or {}
        au = (mod.get("module_author") or {})
        md = mod.get("module_dynamic") or {}
        maj = md.get("major") or {}
        text = (md.get("desc") or {}).get("text") or ""
        if not text:
            op = maj.get("opus") or {}
            if isinstance(op, dict):
                text = ((op.get("summary") or {}).get("text") or op.get("title") or "")
        if not text:
            arch = maj.get("archive") or {}
            if isinstance(arch, dict):
                text = f"[视频] {arch.get('title') or ''} {arch.get('bvid') or ''}".strip()
        out.append({"author": au.get("name"), "pub": au.get("pub_time"),
                    "type": it.get("type"), "text": text[:300]})
    emit({"ok": True, "items": out})


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("meta")
    m.add_argument("target")
    m.set_defaults(fn=cmd_meta)

    s = sub.add_parser("subtitle")
    s.add_argument("target")
    s.add_argument("--out", default=None)
    s.add_argument("--page", type=int, default=1)
    s.set_defaults(fn=cmd_subtitle)

    a = sub.add_parser("audio")
    a.add_argument("target")
    a.add_argument("--out", default=None)
    a.add_argument("--page", type=int, default=1)
    a.add_argument("--max-seconds", type=int, default=0)
    a.set_defaults(fn=cmd_audio)

    sh = sub.add_parser("shots")
    sh.add_argument("target")
    sh.add_argument("--out", default=None)
    sh.add_argument("--page", type=int, default=1)
    sh.add_argument("--every", type=float, default=0)
    sh.add_argument("--at", default="")
    sh.set_defaults(fn=cmd_shots)

    fr = sub.add_parser("frame")
    fr.add_argument("target")
    fr.add_argument("--out", default=None)
    fr.add_argument("--page", type=int, default=1)
    fr.add_argument("--at", required=True)
    fr.add_argument("--keep-video", action="store_true")
    fr.set_defaults(fn=cmd_frame)

    cm = sub.add_parser("comments")
    cm.add_argument("target")
    cm.add_argument("--max", type=int, default=20)
    cm.add_argument("--page", type=int, default=1)
    cm.set_defaults(fn=cmd_comments)

    rl = sub.add_parser("related")
    rl.add_argument("target")
    rl.add_argument("--max", type=int, default=20)
    rl.set_defaults(fn=cmd_related)

    sr = sub.add_parser("search")
    sr.add_argument("keyword")
    sr.add_argument("--type", choices=["video", "user"], default="video")
    sr.add_argument("--max", type=int, default=10)
    sr.add_argument("--page", type=int, default=1)
    sr.set_defaults(fn=cmd_search)

    hv = sub.add_parser("hot")
    hv.add_argument("--max", type=int, default=10)
    hv.add_argument("--page", type=int, default=1)
    hv.set_defaults(fn=cmd_hot)

    rk = sub.add_parser("rank")
    rk.add_argument("--max", type=int, default=10)
    rk.set_defaults(fn=cmd_rank)

    up = sub.add_parser("up")
    up.add_argument("mid")
    up.add_argument("--max", type=int, default=10)
    up.set_defaults(fn=cmd_up)

    uv = sub.add_parser("up-videos")
    uv.add_argument("mid")
    uv.add_argument("--max", type=int, default=10)
    uv.set_defaults(fn=cmd_up_videos)

    fv = sub.add_parser("favorites")
    fv.add_argument("--mid", default="")
    fv.add_argument("--folder", type=int, default=0)
    fv.add_argument("--max", type=int, default=20)
    fv.set_defaults(fn=cmd_favorites)

    hs = sub.add_parser("history")
    hs.add_argument("--max", type=int, default=20)
    hs.set_defaults(fn=cmd_history)

    wa = sub.add_parser("whoami")
    wa.set_defaults(fn=cmd_whoami)

    tv = sub.add_parser("toview")
    tv.add_argument("--max", type=int, default=0, help="0 = all")
    tv.set_defaults(fn=cmd_toview)

    fo = sub.add_parser("followings")
    fo.add_argument("--max", type=int, default=20)
    fo.set_defaults(fn=cmd_followings)

    ai = sub.add_parser("ai-summary")
    ai.add_argument("target")
    ai.set_defaults(fn=cmd_ai_summary)

    dy = sub.add_parser("dynamic")
    dy.add_argument("--max", type=int, default=20)
    dy.set_defaults(fn=cmd_dynamic)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
