# B 站接口与实测坑（bili-insight 参考）

## 端点

| 用途 | 端点 | 匿名 | 备注 |
|---|---|---|---|
| 元信息 | `GET api.bilibili.com/x/web-interface/view?bvid=<bv>` | ✅ | 返回 cid / pages[] / desc / stat |
| 字幕轨 | `GET api.bilibili.com/x/player/wbi/v2?bvid=&cid=` | ❌ | 需 SESSDATA + WBI 签名；返回 `data.subtitle.subtitles[]`（**嵌套**） |
| 音频流 | `GET api.bilibili.com/x/player/playurl?bvid=&cid=&fnval=16&fourk=0` | ✅ | DASH `audio[]`，取 `bandwidth` 最大 |
| 视频流 | 同上 | ✅ | `video[]` 匿名最高 852×480（qn 32） |
| 视频快照 | `GET api.bilibili.com/x/player/videoshot?bvid=&cid=&index=1` | ✅ | 10×10 雪碧图，单格 480×270，~6s/帧 |
| 登录态 | `GET api.bilibili.com/x/web-interface/nav` | ✅ | 带 cookie 时返回 `data.isLogin` / `uname` / `mid` |
| 评论 | `GET api.bilibili.com/x/v2/reply?type=1&oid=<aid>&sort=2&ps=&pn=` | ✅ | `data.replies[]`（`like`/`member.uname`/`content.message`/`rcount`） |
| 相关推荐 | `GET api.bilibili.com/x/web-interface/archive/related?bvid=` | ✅ | `data[]`（bvid/title/owner.name/stat.view） |
| 搜索 | `GET api.bilibili.com/x/web-interface/search/type?search_type=video\|bili_user&keyword=` | ✅ | `data.result[]`；标题带 `<em class="keyword">` 标签，需 strip |
| 热门 | `GET api.bilibili.com/x/web-interface/popular?pn=&ps=` | ✅ | `data.list[]` |
| 排行 | `GET api.bilibili.com/x/web-interface/ranking/v2?rid=0&type=all` | ✅ | `data.list[]` |
| UP 资料 | `GET api.bilibili.com/x/web-interface/card?mid=` | ✅ | `data.card`（name/fans/sign）；`acc/info` 会 -352 风控，别用 |
| UP 投稿 | `GET api.bilibili.com/x/space/wbi/arc/search?mid=&pn=&ps=&order=pubdate` | ✅（wbi） | `data.list.vlist[]` |
| 粉丝关系 | `GET api.bilibili.com/x/relation/stat?vmid=` | ✅ | `data.follower/following` |
| 关注列表 | `GET api.bilibili.com/x/relation/followings?vmid=&pn=&ps=` | ✅（wbi，本人） | 别人隐私返回 22115 |
| 收藏夹列表 | `GET api.bilibili.com/x/v3/fav/folder/created/list-all?up_mid=` | ✅ | `data.list[]` |
| 收藏夹内容 | `GET api.bilibili.com/x/v3/fav/resource/list?media_id=&pn=&ps=` | ✅ | `data.medias[]` |
| 历史 | `GET api.bilibili.com/x/web-interface/history/cursor?max=0&view_at=0&business=archive&ps=` | ✅（本人） | bvid 在 `item.history.bvid`（**不在顶层**） |
| 稍后再看 | `GET api.bilibili.com/x/v2/history/toview?ps=` | ✅（本人） | `data.list[]` |
| 官方 AI 总结 | `GET api.bilibili.com/x/web-interface/view/conclusion/get?bvid=&cid=&up_mid=` | ✅（wbi+登录） | `data.model_result.{summary,outline}` |
| 动态时间线 | `GET api.bilibili.com/x/polymer/web-dynamic/v1/feed/all?timezone_offset=-480&type=all&offset=&page=1` | ✅（本人） | 文本在 `module_dynamic.desc.text`，视频类在 `major.archive.title` |

## 字幕结构（坑）

```
data.subtitle.subtitles[]   ← 正确路径
  [{ lan: "ai-zh", lan_doc: "中文", subtitle_url: "//aisubtitle.hdslb.com/..." }]
```
不是 `data.subtitles`。`need_login_subtitle: true` 表示未登录或登录失效。

字幕 JSON（`subtitle_url`）：
```
{ "body": [ { "from": 0.1, "to": 1.3, "content": "我就喜欢名校" }, ... ] }
```

## WBI 签名

1. `GET /x/web-interface/nav` 取 `wbi_img.img_url` / `sub_url`，取文件名（去扩展名）
2. `img + sub` 按固定 64 位 mixin 表重排取前 32 位
3. 参数按 key 排序、urlencode，拼 mixin，md5 → `w_rid`；加 `wts` 时间戳
4. 已实现于 `scripts/bili_fetch.py` 的 `_sign()`

## 实测坑

- **api.bilibili.com TLS 握手间歇性超时**：实测 8 次仅 1 次成功。脚本已加 6 次重试（间隔 1.5s）。不是脚本坏了。
- **curl / Invoke-WebRequest 不可用**（沙箱）：curl 返回 HTTP 000，IWR 报错。全用 Python urllib。
- **DASH 分片不能 Range 截断**：只截前几 MB 会 `InvalidDataError`。要下完整流。
- **videoshot 覆盖**：约 5.9 秒/格；61 分钟视频 7 张雪碧图、627 个时间点；最后 index 与 duration 可能差几秒。
- **`index` 长度可能短于格子总数**（627 vs 700），超出部分没有时间戳。
- **pyannote 段落边界比句子松**：约 1/3 段尾会带出下一句开头。合并要按标点/轮次。
- **自动聚类过分割**：4 人视频 `threshold=0.5` → 10 人。必须传 `num_clusters`。
- **CAM++ 社区 ONNX 有坑**：`Alkd/campplus-zh-cn-common-200k-onnx` 和 `welcomyou/campplus-3dspeaker-200k-onnx` 缺 `model_type` metadata，sherpa-onnx 2.0.4 加载失败。用 `bitsydarel/campplus-onnx` 的 `3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx`（192 维）。
- **sherpa-onnx pip wheel 是 CPU-only**：`provider="cuda"` 静默回退 CPU。
- **hf-mirror 可用，GitHub 不可达**；ghproxy.net 已 502。
- **SESSDATA 只存** `<skill-dir>/sessdata`（或环境变量 `BILI_SESSDATA`），绝不进日志/代码/对话。

## 模型

| 用途 | 文件 | 大小 |
|---|---|---|
| ASR | `models/sensevoice/model.int8.onnx` + `tokens.txt` | 240 MB |
| 说话人分段 | `models/pyannote/model.onnx` | 6 MB |
| 声纹 | `models/campplus/bitsy_adv.onnx` | 27 MB |
