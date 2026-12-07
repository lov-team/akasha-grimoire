---
name: latentsync-video-lip-sync
description: 通过 LovBrowser new-api 的异步视频任务端点调用 LatentSync 真人视频对口型模型 fal-ai/latentsync 与 latentsync，把真实人物口播底片与完整语音合成为嘴型同步的长视频。用户需要制作蝉镜级 3 到 5 分钟真人口播长视频、用真实出镜底片替代 2D 模板数字人、将 Fish Audio 配音套到真人视频上，或调用 fal-ai/latentsync、latentsync、latentsync-video-lip-sync 时使用。
---

# LatentSync 真人视频对口型

运行 `scripts/latentsync_lip_sync.py` 预处理本地静音口播底片并提交异步对口型任务。`generate` 子命令提交真实任务会计费。未获用户授权时，仅运行 `--help`、`prepare-backdrop`、单元测试或本地 mock。

## 蝉镜级长口播工作流

使用真实人物底片配合全长语音合成 3 到 5 分钟口播视频，替代蝉镜 2D 模板数字人：

1. 调用 `fish-audio-speech` 的 `fish-s2.1-pro` 模型合成完整口播音频，一次生成 3 到 5 分钟全长语音文件。
2. 调用本技能的 `prepare-backdrop` 子命令，从真人实拍 A-roll 中截取 10 到 30 秒片段，剥离原始音轨并转为恒定帧率 H.264 MP4 静音底片。
3. 将静音底片和全长语音上传至任务期间可匿名访问的公开 HTTPS 地址。
4. 调用 `generate --loop-mode pingpong` 提交异步任务。`pingpong` 模式会让 10 到 30 秒真人底片在整段音频时长内正反往返无缝衔接，避免硬切跳帧，输出与全长语音等长的真人口播成片。

## 底片人脸可见性要求

截取的 10 到 30 秒底片必须全程保持讲话者面部清晰无遮挡。LatentSync 逐帧检测人脸关键点并重建口部区域。底片中不得出现手部挡嘴、麦克风遮挡下巴、大幅度侧脸转头、低头离开画面、切镜或 B-roll 插片。挑选姿态自然、眼神朝向镜头、光线稳定的连续单镜头片段作为底片。

## 接口契约与计费档位

服务接口与计费规则如下：

- 模型标识默认使用 `fal-ai/latentsync`，同时支持 `latentsync` 以及别名 `latentsync-video-lip-sync`。别名会自动解析为 `fal-ai/latentsync`。
- 提交端点为 `POST /v1/video/generations`，请求体包含 `model`、`video_url`、`audio_url`、`guidance_scale`、`metadata`，并在启用对应选项时携带 `loop_mode`、`seed`、`enable_safety_checker`。`metadata` 同时写入 `reference_audio_urls` 供服务端解析驱动音频时长与计费预估。
- 轮询端点为 `GET /v1/video/generations/{task_id}`，下载端点为 `GET /v1/videos/{task_id}/content`。
- 输出视频总时长跟随输入驱动音频的完整时长。
- fal 按输出视频时长分两档计费：`<= 40s` 按固定档计费，`> 40s` 按每秒单价计费。正式跑 3 到 5 分钟长口播前，先用 5 到 10 秒短音频完成一次固定档以内的 smoke 验证。

## 环境与凭证

默认 API 地址为 `https://newapi.1234bot.com/v1`。脚本按 `--base-url`、`LATENTSYNC_LIP_SYNC_BASE_URL`、`NEW_API_BASE_URL` 的顺序解析地址，不读取 `OPENAI_BASE_URL`。凭证通过 `shared/akasha_credentials.py` 统一读取 `LOVBROWSER_API_KEY` 或本地 `OPENAI_API_KEY`。请求头固定发送 `akasha-latentsync-lip-sync/1.0` 作为 User-Agent。

## 本地制作静音底片

`prepare-backdrop` 纯本地离线运行，不需要 API Key，也不会发起网络请求：

```bash
python3 skills/latentsync-video-lip-sync/scripts/latentsync_lip_sync.py \
  prepare-backdrop \
  --input /ABSOLUTE/a-roll-raw.mp4 \
  --output /tmp/backdrop-20s.mp4 \
  --start 3.5 \
  --duration 20 \
  --fps 25
```

命令先通过 `ffprobe` 校验输入包含有效视频流，随后剥离全部音轨，转码为 `yuv420p` 与 `+faststart` 的恒定帧率 `libx264` MP4，并再次用 `ffprobe` 验证输出 `audio_streams` 为 `0` 且宽高与时长有效。完成后打印 `OK output=... duration=... pixels=...x... fps=...`，并在输出旁写入记录源文件 SHA-256 与输出媒体摘要的 `<output>.json`。目标文件已存在时默认拒绝覆盖，需替换时显式传入 `--overwrite`。

## 提交对口型生成任务

提供公开 HTTPS 底片视频地址与公开 HTTPS 驱动音频地址：

```bash
python3 skills/latentsync-video-lip-sync/scripts/latentsync_lip_sync.py \
  generate \
  --video https://media.example/backdrop-20s.mp4 \
  --audio https://media.example/full-speech.wav \
  --loop-mode pingpong \
  --guidance-scale 1.0 \
  --output /tmp/latentsync-talk.mp4
```

参数说明如下：

- `--loop-mode` 支持 `pingpong`、`loop`、`none`，默认值为 `pingpong`。设为 `none` 时请求不发送 `loop_mode` 字段。
- `--guidance-scale` 取值范围为 `1.0` 到 `2.0`，默认值为 `1.0`。超出范围会在读取凭证前直接报错退出。
- `--seed` 固定随机种子用于对比测试。
- `--no-safety-checker` 传入后向服务端发送 `enable_safety_checker=false`。
- `--metadata-json` 接收 JSON 对象字符串用于附加模型原生扩展字段，核心校验字段会覆盖同名键。
- `--poll-timeout` 默认 `3600` 秒，`--poll-interval` 默认 `5` 秒，`--download-timeout` 默认 `180` 秒。
- `--output` 已存在且未传 `--overwrite` 时，脚本在查找凭证和发起请求前立即退出，避免误触发计费任务。

## 验收与留证

每次运行完 `generate` 后核对以下输出：

- 标准输出依次打印 `OK task_id=... output=... bytes=...`、`MEDIA codec=... pixels=... fps=... duration=... audio_streams=...` 与 `SIDECAR <output>.json`。若输出缺少音轨，标准错误会打印警告。
- 下载阶段强制校验 MP4 `ftyp` 签名并通过临时文件原子落盘。
- `<output>.json` 记录 `task_id`、`model`、`seed`、`media` 以及经过脱敏的请求参数。所有媒体 URL 均替换为 `<url omitted>`，禁止将临时签名 URL、完整上游响应或凭证写入日志。
- 核对输出 `duration` 与驱动音频时长一致，抽检片头、中段与片尾的嘴型同步以及 `pingpong` 折返点过渡。

## 余额不足与自动充值

用户明确要求充值时，直接在仓库根目录运行 `python3 shared/akasha_recharge.py --recharge-usd 金额`，不要先提交视频任务。仅当官方 `https://newapi.1234bot.com/v1` 返回可充值的 `insufficient_user_quota` 时，脚本才通过共享 `RechargeController` 创建一次充值会话，并在到账后重试失败请求一次。详细约定见 [`shared/recharge-contract.md`](../../shared/recharge-contract.md)。
