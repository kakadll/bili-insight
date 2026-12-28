---
name: bili-insight
description: 把 B 站视频链接变成覆盖绝大部分内容的完整总结，并支持 B 站全站浏览。优先取官方/AI 字幕，无字幕时本地 SenseVoice 识别 + pyannote/CAM++ 说话人分离，输出带说话人标签的逐字稿与总结；还能看评论、相关推荐、搜索、热门、排行、UP 主主页、收藏夹、历史、动态和官方 AI 总结。全本地 0 元（只用模型 token），支持按需抽帧看画面。当用户发来 bilibili.com / b23.tv 链接并要求总结、转写、分人、评估，或要求搜 B 站、看评论/热门/UP 主/收藏夹时使用。
whenToUse: 用户给出 B 站视频链接（bilibili.com/video/BV... 或 b23.tv/...）并要求「总结这个视频」「讲什么」「谁说了什么」「转写」「看看内容」「评估」时；或明确提到「B 站视频总结」「分人」「逐字稿」「B 站搜索」「B 站热门」「B 站 UP 主」「B 站评论」。
metadata:
  version: "2.2.0"
  runtime: "skill/venv (Python 3.14, sherpa-onnx 2.0.4, av, imageio-ffmpeg, numpy, pillow, pypinyin)"
---

# bili-insight — B 站视频「看内容 + 分人 + 总结 + 全站浏览」

输入一个 B 站链接（或关键词），输出高信息密度总结 / 浏览结果。**全本地、0 元、只花模型 token。**

所有命令都用本技能的 venv 解释器（下称 `$VPY`）：

```
$VPY    = <skill-dir>/venv/Scripts/python.exe
$SCRIPT = <skill-dir>/scripts
```

（Windows 路径，PowerShell 调用。）

## 0. 三条铁律

1. **有字幕就别跑识别。** 取字幕一次 HTTP 请求；识别+分人要几分钟。顺序永远是：
   `meta` → `subtitle` → 有字幕直接用 → 无字幕才 `audio` + `transcribe`。
2. **`--speakers N` 必须传**（除非确定单人）。自动聚类会过分割（实测 4 人视频分出 10 人）。
3. **画面默认不抽。** 文字够用就别抽帧；用户问「画面里是什么」才走 `shots` / `frame`。
4. **无字幕视频：ASR 后必须做二次纠正（4.6）再写总结。** 用标题/简介/标签/评论/相关推荐 + 术语表找同音错词候选，`web_search` 或抽帧核实后 `apply`；不核实的不要改。

## 0.1 成稿原则（和铁律同等重要）

1. **用户要的是成稿，不是原始文件。** 给链接就自己跑完、自己写总结；不要把 ASR 原始文本、字幕 JSON、脚本输出当成品丢回去，中间步骤只在失败或需要决策时提一句。
2. **只整理，不加料。** 原文没说的信息、数据、观点一律不补。拿不准的标 `【?】`，集中写进文末「存疑处」并给出你的猜测。
3. **先骨架后填肉。** 长视频（>3 分钟）先列结构大纲，再逐段填写；一次生成长文容易偷懒跳过中段。大块内容分段写，不要压成几句。
4. **按类型组织。** 真人口播 / 知识分享 → 按时间轴分段的文章；剧情 / 多人对话 / 访谈 → 对白稿（标明说话人，分不清写「说话人 A/B」），不要硬凑成文章。
5. **保留作者本人**：删口头禅、重复、口误与频道推广，但保留第一人称、语气、立场、口头禅与反讽，不要改成公文腔。
6. **修 ASR 错字**：人名、术语、数字按标题 / 简介 / 画面字幕 / 通行译名回填，明显的同音错字不能留在成品里；无法确认的标 `【?】`。
7. **画面原生文字优先于 ASR**：有烧录字幕或 PPT 时，术语、数字、英文名以画面文字为准，ASR 只作底稿。需要核验时用 `shots`（先看整帧定位字幕区域，不要假设在底部）或 `frame`（疑点处取相邻时刻），不要自己开浏览器；抽帧图先落盘再用读图工具看，不打印 base64。
8. **已知失效的路线不重复试**：按实测有效的顺序走备选；失败时一句话说明原因。

## 1. 看视频：决策流程

```
用户发链接
  │
  ├─ meta  → 标题 / UP / 时长 / 简介 / 分P / 播放·点赞·投币
  │
  ├─ subtitle（带 SESSDATA）
  │    ├─ ok:true  → 用字幕文本（items 带 from/to/content）
  │    └─ ok:false → 走 audio + transcribe
  │
  ├─ audio --out <dir>            # 匿名可下，下完自动转 16k mono wav
  │    └─ transcribe <wav> --speakers N
  │         └─ correct_asr suggest → 逐条核实（web_search/抽帧）→ apply   # 见 4.6
  │
  ├─ 旁证：comments / related / ai-summary
  │
  └─ 需要画面？
       ├─ 先 shots --every 600    # 每 10 分钟一帧，480×270，几 MB
       └─ 要看清单张 → frame --at 123,456   # 下完整视频 + ffmpeg seek
```

## 2. 看视频相关命令

### meta — 元信息
```
$VPY $SCRIPT\bili_fetch.py meta "<url或BV号>"
```
输出 JSON：`bvid / title / duration / owner{mid,name} / desc / tname / tags[] / stats / pages[]`。
**必读**：`desc` 里的嘉宾名、简介、分P列表，是后面还原人名和选分P的依据。

### subtitle — 官方/AI 字幕（需 SESSDATA）
```
$VPY $SCRIPT\bili_fetch.py subtitle "<url>" --out <dir> [--page N]
```
- 成功：`{"ok":true,"language":"ai-zh","items":1706,"file":".../subtitle.json"}`
- 失败：`{"ok":false,"reason":"no subtitles","need_login":false}`
- 字幕 JSON：`items: [{from, to, content}]`（秒）
- **结构坑**：接口返回是 `data.subtitle.subtitles`（嵌套），不是 `data.subtitles`——脚本已处理。
- SESSDATA 从 `$BILI_SESSDATA` 或 `<skill-dir>/sessdata` 读，**不要打印、不要写日志、不要提交 git**。
- **没有 SESSDATA 时**：`need_login:true`，说明登录了就有。让用户提供，不要绕路。

### audio — 下载音频并转 wav（匿名可用）
```
$VPY $SCRIPT\bili_fetch.py audio "<url>" --out <dir> [--page N] [--max-seconds N]
```
- 输出：`audio.wav`（16k mono s16）、`seconds`、`download_seconds`
- 下载 61 分钟音频约 6–18 秒；**匿名也能下，不需要 cookie**
- `--max-seconds` 用于试听/预览；下载完自动删 `.m4s`，只留 wav

### transcribe — 识别 + 分人
```
$VPY $SCRIPT\transcribe.py <audio.wav> --out <dir> [--speakers N] [--threshold 0.7]
```
- 输出 `transcript.json`（每段 `start/end/speaker/text`）和 `transcript.md`（按说话人合并的压缩版，**优先读这个**）
- **`--speakers` 必须给**（除非确定单人）：自动聚类会过分割
  - 实测 4 人视频：`threshold=0.5` → 10 人（错）；`0.6` → 6；`0.7` → 5；**`--speakers 4` → 4 人（对）**
  - 人数从哪来：标题/简介/评论区/视频里自我介绍
- 速度：60 秒音频约 9 秒（6.8x 实时）；1 小时视频约 12 分钟
- 模型路径默认 `<skill>/models/...`，可用 `BILI_INSIGHT_MODELS` 覆盖

### shots — 官方缩略图（便宜，匿名）
```
$VPY $SCRIPT\bili_fetch.py shots "<url>" --out <dir> --every 600
$VPY $SCRIPT\bili_fetch.py shots "<url>" --out <dir> --at 30,120,300
```
- 10×10 雪碧图，单格 480×270，约每 6 秒一帧，**硬字幕清晰可读**
- 7 张图约 5.5 MB，秒级完成；只覆盖 B 站已生成快照的视频
- 输出 `frames/shot_XXXXXXs.png`

### frame — 精确抽帧（贵，按需）
```
$VPY $SCRIPT\bili_fetch.py frame "<url>" --out <dir> --at 123,456 [--keep-video]
```
- 要下完整视频流（61 分钟 480p ≈ 111 MB，18 秒），再用 ffmpeg `-ss` 快速 seek（0.25 秒/帧）
- 默认删掉视频，只留帧；匿名最高 852×480；1080p 需要登录
- **只在 shots 看不清时才用**（PPT、图表、屏幕文字）

### ai-summary — B 站官方 AI 总结（需登录）
```
$VPY $SCRIPT\bili_fetch.py ai-summary "<url>"
```
- 输出 `summary`（一段话）和 `outline`（大纲，可能为空）
- **只能当旁证**，不能代替逐字稿；官方总结可能很笼统

## 3. 浏览类命令（原 bilibili-cli 的能力）

```
# 评论（匿名可用；高赞优先）
$VPY $SCRIPT\bili_fetch.py comments "<url>" --max 20 [--page N]
# 相关推荐
$VPY $SCRIPT\bili_fetch.py related "<url>" --max 20
# 搜索（video / user）
$VPY $SCRIPT\bili_fetch.py search "关键词" --type video --max 10 [--page N]
# 热门 / 全站排行
$VPY $SCRIPT\bili_fetch.py hot --max 10 [--page N]
$VPY $SCRIPT\bili_fetch.py rank --max 10
# UP 主资料 / 投稿列表
$VPY $SCRIPT\bili_fetch.py up <mid>
$VPY $SCRIPT\bili_fetch.py up-videos <mid> --max 10
# 收藏夹（本人或指定 mid）
$VPY $SCRIPT\bili_fetch.py favorites [--mid <mid>] [--folder <id>] --max 20
# 观看历史 / 稍后再看 / 关注列表 / 我的信息
$VPY $SCRIPT\bili_fetch.py history --max 20
$VPY $SCRIPT\bili_fetch.py toview            # 默认全部；--max N 可截断
$VPY $SCRIPT\bili_fetch.py followings --max 20
$VPY $SCRIPT\bili_fetch.py whoami
# 动态时间线
$VPY $SCRIPT\bili_fetch.py dynamic --max 20
```

要点：
- **`comments`** 是最有用的旁证：高赞评论往往直接点破视频质量（标题党 / 干货 / 争议）
- **`favorites` 不带 `--folder`** 会列出收藏夹；带 `--folder <id>` 才列里面的视频
- **`favorites` 不传 `--mid`** 默认用当前登录用户
- **`history`** 的 bvid 在 `history.bvid` 里（脚本已修）
- **`toview`（稍后再看）** 接口一次返回全部（实测 56/56），输出带 `total` 与 `shown`；默认全量，`--max N` 才截断。**不要用小 `--max` 去估总量**（曾误报"只有 30 条"）
- **`up`** 用 `card` 接口（`acc/info` 会 -352 风控）；`followings` 需要 WBI 签名
- 点赞/投币/三连等**写操作没有实现**（原 bilibili-cli 有，但写操作需要用户明确确认，暂不纳入）

## 4. 输出：完整内容覆盖 + 判断

### 4.0 覆盖率优先（最高优先级，不要违反）

**用户要的是"通过结果文本了解视频的绝大部分内容"，不是一句判断。**

- **硬指标：覆盖视频 85%+ 的实质内容。** 1 万字字幕 → 输出 3000–4000 字是正常的，不要嫌长。
- **不要为了简洁牺牲覆盖率。** 曾把 5539 字字幕压成 900 字（覆盖率 1/6），用户明确表示这不算完成。
- **判断（值不值得看）是开头摘要，不是正文的替代品。** 两者都要有。

什么可以压缩：
- 口头禅、重复强调、语气词（"兄弟们""是吧""就是说"）
- 频道自我推广、片头片尾客套
- 完全无信息的背景音 / 识别乱码片段（一句话带过即可）

什么**必须保留**：
- 每个主题/分论点，及其展开逻辑
- 所有具体数字、人名、机构名、事件、时间、地点
- 因果链、条件、让步、转折（"名义理由 vs 真实理由""A 没达成、B 也没达成"）
- 说话人的观点、立场、评价、反讽
- 视频的**结构**（先讲什么、再讲什么、最后总结什么）

组织方式：**按视频自身的时间轴/叙事顺序分段**，每段一个小标题，段内用完整句子复述。不要打散成"要点列表"——要点列表容易丢因果。

### 4.1 读什么

- **先完整读一遍字幕/逐字稿**，不要只读前 N 段就开始写。
- 字幕 `subtitle.json`：先看 `items` 条数和总字数，按 25–45 秒合并成段通读全文。
- 转写优先读 `transcript.md`（按说话人合并的块），别直接读 `transcript.json`（逐段，token 多 3–5 倍）。
- 需要核对某个时间点再读 json 对应段。
- **旁证优先级**：字幕/逐字稿 > comments > ai-summary。

### 4.2 输出格式（固定）

```markdown
## 视频信息
- 标题 / UP 主 / 时长 / 播放·点赞·投币（来自 meta.stats）/ 内容来源（字幕 or 转写）

## 一句话结论
（20–40 字，直接说这视频值不值得看、核心是什么）

## 完整内容（按时间轴/叙事顺序）
### 1. <小标题>（起止时间）
按视频原顺序，用完整句子复述这一段讲了什么。
保留所有数字、人名、机构、事件、因果、转折、观点。
不是要点列表，是连贯的复述。

### 2. <小标题>（起止时间）
...

（分段数量按内容密度决定，宁多勿少；一段太长就再切）

## 谁说了什么（多人视频才写）
- **说话人 A（推断：XXX）**：主要观点…
- **说话人 B**：…

## 信息密度评估
- 有效信息占比、有无标题党、有无硬广、数据是否可信
- 值不值得看 / 值得看哪几分钟
- 若做了删减，说明删了什么（口头禅 / 推广 / 乱码）

## 存疑处
- 标了 `【?】` 的位置（时间点 + 原文）+ 你的猜测
- 没有就写「无」
```

**长稿落盘**：成稿写到 `<标题>-<作者>.md`（或用户指定的 `out\` 目录），在回复里引用路径。用户要公开发布时提醒一句：整篇搬运别人的口播稿有版权风险，建议加自己的观点再发。

**写完自检**：把输出字数与原文字幕字数对比。若输出 < 原文的 50%，说明压过头了，回去补。

### 4.3 人名还原（重要）

逐字稿里只有 `SPEAKER_0/1/...`，**不认人名**。用这几个来源还原：

1. **meta.desc** 里的嘉宾介绍
2. **字幕/逐字稿里的自我介绍**（如「我是考研政治徐涛老师」）
3. **评论区**（`comments`）
4. 视频标题里的名字

还原后在输出里写「SPEAKER_1（推断：徐涛）」，**不确定就写「说话人 1」**，不要编。

### 4.4 已知识别错字（示例，供修正参考）

- 麦浪 → 卖浪；月亮茶 → 月亮查；宋浩 → 宋浩孙老师；考研考公 → 考研考功绩
- 靠 desc/标题里的正确写法回填

### 4.5 画面（按需）

- 默认**不看画面**。文字信息够了就别抽帧。
- 用户问「画面里是什么」「这张图/PPT 讲了啥」时才走 shots / frame。
- 抽帧后读图，图会进上下文（约 1000–1600 token/帧）。

### 4.6 ASR 二次纠正（无字幕视频必做）

SenseVoice 会把专名/术语/同音词写错（实测：黎曼猜想→李万猜想、千禧难题→迁徙难题）。**跑完 `transcribe` 不要直接写总结**，按下面四步走：

1. **建词库**：`meta` 现在会返回 `tags`（B 站标签）与 `tname`；再取 `comments --max 20`（高赞常出现正确写法）、`related --max 10`（相关视频标题）。这些与标题/简介/UP 名一起构成「视频自身词库」；内置 `references/glossary.md` 另有一份常用术语表与常见同音误识对。
2. **找候选**（只提示，不自动改）：
   ```
   $VPY $SCRIPT\correct_asr.py suggest <dir>\transcript.json --meta <dir>\meta.json --comments <dir>\comments_all.txt --related <dir>\related.json --out <dir>
   ```
   输出 `asr_candidates.md` / `asr_candidates.json`：疑似错词、拼音、候选更正、来源（title/tag/glossary/comments…）、上下文。脚本按拼音（含近音：同声母或同韵母）+ 视频词库匹配，**是否改由你核实**。
3. **逐条核实**（每条都要有依据；改错比不改更糟）：
   - 优先看**同音/近音专名**：人名、机构、书名/作品名、术语、地名、数字、英文缩写；
   - `web_search`：query 用「视频主题 + 候选词」或「候选词 + 正确写法」，短查询（<90 字符），例如 `黎曼猜想 千禧难题`、`迁徙难题 千禧难题`；
   - 画面原生文字优先：`frame --at <时间>` 抽一帧看字幕/PPT（疑点处取相邻时刻）；
   - 评论/弹幕/简介/标签里常有正确写法；仍不能确认的**保留原文**，正文标 `【?】`、写入「存疑处」。
4. **应用**：把确认的写成 `<dir>\corrections.json`：
   ```json
   [{"wrong": "李万猜想", "right": "黎曼猜想", "evidence": "标题/标签+web_search: ..."},
    {"wrong": "迁徙难题", "right": "千禧难题", "evidence": "标签+评论+web_search: ..."}]
   ```
   ```
   $VPY $SCRIPT\correct_asr.py apply <dir>\transcript.json --corrections <dir>\corrections.json --out <dir>
   ```
   生成 `corrected.json` / `corrected.txt` 与 `corrections_report.md`；**后续总结用 corrected 版本**，成稿里注明改了哪些词（如「转写误识已更正：李万猜想→黎曼猜想」）。

**成稿前再查一遍**：对 `corrected` 再跑一次 `suggest` 看是否还有高分候选；把正文里所有 `【?】` 逐条过一遍（能核实的改掉，不能核实的保留在「存疑处」）。

`pypinyin` 未安装时脚本退回字符相似度，能力变弱——装一下：`$VPY -m pip install pypinyin`。

## 5. Token 控制

| 做法 | 省多少 |
|---|---|
| 有字幕就不跑 ASR | 省掉几分钟 + 不产生 ASR 错字 |
| 读 `transcript.md` 不读 json | ~3–5x |
| 按时间合并字幕成段 | ~2x |
| 画面默认不抽 | 省图片 token |
| comments 只取 `--max 10~20` | 评论很长，别拉全量 |

**注意**：token 控制只用于**减少读取量**和**避免无谓的下载/抽帧**，绝不用于削减输出覆盖率。
输出必须完整，宁可多花 token 写全，也不许为了省 token 漏内容。

## 6. 环境与坑（实测）

- **网络**：api.bilibili.com 的 TLS 握手**间歇性超时**（实测 8 次只有 1 次成功），脚本已加 6 次重试（每次间隔 1.5 秒）。**这不是脚本坏了**，多等一会。
- **curl / Invoke-WebRequest 不可用**（沙箱里 curl 返回 000、IWR 失败）→ 全部用 Python urllib。
- **GitHub 不可达**；hf-mirror.com 可达。
- **SESSDATA 存在 `<skill-dir>/sessdata`**，只在 `bili_fetch.py` 里用，只发往 api.bilibili.com。
- **字幕接口是 wbi 签名**，脚本已实现（w_rid + wts）。
- 依赖：sherpa-onnx 2.0.4（**CPU-only wheel**，GPU 用不上）、av、imageio-ffmpeg、numpy、pillow、pypinyin（ASR 二次纠正用，可选）。
- 模型：SenseVoice int8（240MB）+ pyannote segmentation（6MB）+ CAM++ 声纹（27MB，`bitsy_adv.onnx`）。
- **CAM++ 必须用 `bitsydarel/campplus-onnx` 的那个**，Alkd/welcomyou 版缺 metadata 加载失败。
- **venv 的 `sitecustomize.py`** 修补了沙箱内 `tempfile.mkdtemp` 不可写的问题——别删。
- **venv 移动过目录**（曾用名 bili-digest → bili-insight），实测仍可用；`pyvenv.cfg` 的 `command` 行保留创建时的旧路径，仅记录用，不影响运行。
- **pip 装 `bilibili-api-python` 会失败**（qrcode_terminal 构建时 tempdir 权限），所以所有接口都用纯 urllib 自己实现，不依赖该库。

## 7. 运行前检查

```powershell
# 有没有 SESSDATA
Test-Path "<skill-dir>\sessdata"

# venv 和模型在不在
Test-Path "<skill-dir>\venv\Scripts\python.exe"
Test-Path "<skill-dir>\models\sensevoice\model.int8.onnx"
```
