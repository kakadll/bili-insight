# bili-insight

把 B 站视频链接变成**覆盖绝大部分内容的完整总结**的 agent skill。优先取 B 站官方 / AI 字幕；没有字幕时用本地 SenseVoice 做语音识别 + pyannote / CAM++ 做说话人分离，输出带说话人标签的逐字稿与总结。还能看评论、相关推荐、搜索、热门、排行、UP 主主页、收藏夹、历史、动态和 B 站官方 AI 总结。

**全本地、0 元**：不注册、不开通付费服务、不用任何云端转写 API，只花你自己的模型 token。

## 给 Agent 的安装 prompt（复制下面这段发给你的 Agent）

> 请帮我安装这个 skill：https://github.com/kakadll/bili-insight
> 步骤：
> 1. 把仓库克隆到你的技能目录（例如 `.dsh/skills/bili-insight/` 或 `~/.dsh/skills/bili-insight/`）。也可以直接问我要放在哪里。
> 2. 进入该目录，运行 `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`（Windows）。它会创建 `venv`、安装依赖（sherpa-onnx、av、imageio-ffmpeg、numpy、pillow、pypinyin）并下载约 275 MB 的离线模型到 `models/`。非 Windows 时：`python -m venv venv` → `venv/bin/pip install sherpa-onnx av imageio-ffmpeg numpy pillow pypinyin` → `venv/bin/python scripts/download_models.py`。
> 3. 问我是否要配置 B 站 SESSDATA（可选）：如果要，我拿到后放进 `<skill-dir>/sessdata`；不要就跳过，没字幕的视频会走本地识别。
> 4. 装好后告诉我，并用一条视频链接试跑 `meta` + `subtitle` 验证。

如果 Agent 不支持自动克隆，就手动执行上面两步，再让它读 `SKILL.md` 即可。

## 特性

- **有字幕绝不跑识别**：取字幕只是一次 HTTP 请求，识别+分人要几分钟。
- **无字幕也能读**：SenseVoice（中文识别）+ pyannote 分段 + CAM++ 声纹做说话人分离。
- **ASR 二次纠正**：`correct_asr.py` 用视频自身的标题/简介/标签/评论/相关推荐 + 内置术语表（`references/glossary.md`）找「同音/近音错词」候选（如 李万猜想→黎曼猜想、迁徙难题→千禧难题），核实后 `apply` 回填逐字稿；只提示、不自动改。
- **按需看画面**：`shots` 走 B 站官方缩略图雪碧图（480×270，约 6 秒/帧，几 MB）；`frame` 用 ffmpeg 精确抽帧（按需，贵）。
- **输出覆盖率优先**：按视频时间轴分段复述，要求覆盖 85%+ 的实质内容，而不是压成一句判断。
- **Token 控制**：提供 `transcript.md`（按说话人合并）优先于逐段 json；画面默认不抽。

## 环境要求

- Python 3.10+（开发环境为 3.14）
- Windows（脚本按 PowerShell 调用写路径，Linux/macOS 把 `venv/Scripts/python.exe` 换成 `venv/bin/python` 即可）
- 可选：B 站 SESSDATA（用于取官方/AI 字幕；不提供时自动走本地识别）

Python 依赖：

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install sherpa-onnx av imageio-ffmpeg numpy pillow pypinyin
```

## 安装

最快的办法（Windows，一条命令）：克隆仓库后在该目录运行

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

它会一步完成下面 2–3 步，已经存在的步骤会跳过（可重复运行）。想分步做、或不用 Windows，按下面的 1–4 走。

1. 把本仓库放到技能的扫描目录，例如：

```
<project>/.dsh/skills/bili-insight/     # 或 ~/.dsh/skills/bili-insight/
```

2. 安装依赖（见上）。

3. 下载离线模型（约 275 MB，来自 hf-mirror，无需 API Key）：

```powershell
.\venv\Scripts\python.exe scripts\download_models.py
```

4. （可选）配置 SESSDATA。写进检测到的凭证文件，**不要**提交到 git：

```powershell
# 二选一
$env:BILI_SESSDATA = "<你的 SESSDATA>"
# 或
Set-Content -Path ".\sessdata" -Value "<你的 SESSDATA>" -NoNewline -Encoding utf8
```

> SESSDATA 只能发往 `api.bilibili.com` / `bilibili.com`；脚本不会打印它、不会写入日志。

## 快速上手

下面把 `$VPY` 记为技能 venv 的 python、`$SCRIPT` 记为 `scripts/` 目录。

```powershell
# 1) 视频元信息
$VPY $SCRIPT\bili_fetch.py meta "https://www.bilibili.com/video/BV1fUkCz2EZq/"

# 2) 取字幕（有 SESSDATA 时）
$VPY $SCRIPT\bili_fetch.py subtitle "https://www.bilibili.com/video/BV1fUkCz2EZq/" --out out/

# 3) 没字幕：下音频 → 识别+分人（--speakers 必须给，人数从标题/简介/自我介绍推断）
$VPY $SCRIPT\bili_fetch.py audio "https://www.bilibili.com/video/BV1fUkCz2EZq/" --out out/
$VPY $SCRIPT\transcribe.py out\audio.wav --out out\transcript --speakers 4

# 3.5) 无字幕视频：ASR 二次纠正（找同音错词候选 → 用标题/简介/标签/评论/web_search/抽帧核实 → apply）
$VPY $SCRIPT\correct_asr.py suggest out\transcript\transcript.json --meta out\meta.json --comments out\comments_all.txt --out out\
#   ... 逐条核实后写 out\corrections.json: [{"wrong":"李万猜想","right":"黎曼猜想","evidence":"..."}]
$VPY $SCRIPT\correct_asr.py apply out\transcript\transcript.json --corrections out\corrections.json --out out\

# 4) 旁证
$VPY $SCRIPT\bili_fetch.py comments "https://www.bilibili.com/video/BV1fUkCz2EZq/" --max 20
$VPY $SCRIPT\bili_fetch.py ai-summary "https://www.bilibili.com/video/BV1fUkCz2EZq/"

# 5) 画面（按需）
$VPY $SCRIPT\bili_fetch.py shots "https://www.bilibili.com/video/BV1fUkCz2EZq/" --out out/ --every 600
$VPY $SCRIPT\bili_fetch.py frame "https://www.bilibili.com/video/BV1fUkCz2EZq/" --out out/ --at 123,456
```

完整的决策流程、输出格式与 token 规则见 [SKILL.md](./SKILL.md)；接口与实测坑见 [references/bilibili-api.md](./references/bilibili-api.md)。

## 命令一览

**看视频**

| 命令 | 作用 |
|---|---|
| `meta <url\|bv>` | 标题 / UP / 时长 / 简介 / 分P / 播放·点赞·投币 |
| `subtitle <url> [--out DIR] [--page N]` | 官方/AI 字幕（需 SESSDATA） |
| `audio <url> [--out DIR] [--max-seconds N]` | 下载音频并转 16k mono wav（匿名可用） |
| `transcribe <wav> --speakers N` | SenseVoice 识别 + pyannote/CAM++ 说话人分离 |
| `correct_asr suggest <transcript> --meta ...` | 找疑似同音/近音错词候选（只提示，不自动改） |
| `correct_asr apply <transcript> --corrections ...` | 应用核实后的更正，输出 corrected + 报告 |
| `shots <url> --every SEC \| --at t1,t2` | 官方缩略图（480×270，约 6s/帧） |
| `frame <url> --at t1,t2` | 精确抽帧（下载完整视频流 + ffmpeg seek） |
| `ai-summary <url>` | B 站官方 AI 总结（需登录） |

**浏览**

`comments` · `related` · `search` · `hot` · `rank` · `up` · `up-videos` · `favorites` · `history` · `toview` · `followings` · `whoami` · `dynamic`

## 模型

| 用途 | 文件 | 大小 |
|---|---|---|
| 识别 (SenseVoice int8) | `models/sensevoice/model.int8.onnx` + `tokens.txt` | 240 MB |
| 说话人分段 (pyannote) | `models/pyannote/model.onnx` | 6 MB |
| 声纹 (CAM++) | `models/campplus/bitsy_adv.onnx` | 27 MB |

模型由 `scripts/download_models.py` 从 hf-mirror.com 下载，不进本仓库。

## 已知限制

- **说话人分离**：自动聚类会过分割，必须给 `--speakers N`。
- **识别错字**：专有名词（人名、术语）可能同音写错；跑完 `transcribe` 用 `correct_asr.py` 走二次纠正（标题/简介/标签/评论/web_search/抽帧核实后再 `apply`），拿不准的保留原文并标 `【?】`。
- **网络**：`api.bilibili.com` 偶发 TLS 握手超时，脚本内置重试。
- **画面默认不抽**：PPT、图表、屏幕文字需要显式 `shots` / `frame`。

## 许可证

[MIT](./LICENSE)
