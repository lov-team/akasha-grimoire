---
name: minimax-h3-lip-sync
description: 通过 LovBrowser new-api 的异步 OpenAI-compatible 视频任务端点调用 MiniMax H3 Max 对口型模型，把一张人物图片和一段音频合成嘴型对齐的说话视频，并提供长音频静音切分、短尾段补静音与分段视频无损回拼子命令。用户要求给图片对口型、让照片说话、把长短音频套到单张人物脸上、调用 minimax/h3-max/lip-sync/image-to-video 或 minimax-h3-lip-sync 时使用。
---

# MiniMax H3 Max 对口型

使用 `scripts/minimax_h3_lip_sync.py` 处理音频切分、异步对口型生成与分段成片回拼。`generate` 提交真实任务会计费。未获用户授权时，仅运行 `--help`、`chunk-audio`、`stitch-chunks`、单元测试或本地 mock。

## 契约

- 模型：`minimax/h3-max/lip-sync/image-to-video`，也接受 `fal-ai/minimax/h3-max/lip-sync/image-to-video`。
- 提交：`POST /v1/video/generations`，请求体为 `{model, images, audio_url, metadata}`。`audio_url` 同时写入 `metadata.reference_audio_urls` 供服务端解析真实音频时长做计费预估。请求不含 Prompt 和 `duration` 字段。
- 单段音频窗口：至少 `5` 秒，单次最多使用前 `14.8` 秒。输出时长等于输入片段的音频时长，并携带该音轨。
- 图片：单张人物图片，宽高比 `0.4` 到 `2.5`。输出采用与图片比例最接近的支持画幅，人物图片需按交付画幅提前裁好。
- 轮询：`GET /v1/video/generations/{task_id}`。
- 下载：`GET /v1/videos/{task_id}/content`。

## 环境与凭证

默认 API 为 `https://newapi.1234bot.com/v1`。脚本按 `--base-url`、`MINIMAX_H3_LIP_SYNC_BASE_URL`、`NEW_API_BASE_URL` 的顺序解析地址，不读取 `OPENAI_BASE_URL`。凭证通过 `shared/akasha_credentials.py` 统一读取 `LOVBROWSER_API_KEY` 或本地 `OPENAI_API_KEY`。请求头固定发送 `akasha-minimax-h3-lip-sync/1.0` 作为 User-Agent。

## 长音频切分与短音频补静音

遇到短于 `5` 秒或长于 `14.8` 秒的口播音频时，直接运行离线子命令 `chunk-audio`，不要手写 `silencedetect` 或 `-ss` 切片命令：

```bash
python3 skills/minimax-h3-lip-sync/scripts/minimax_h3_lip_sync.py \
  chunk-audio \
  --audio /ABSOLUTE/speech.wav \
  --output-dir /tmp/h3-chunks
```

`chunk-audio` 执行以下确定性处理：

1. 用 `ffprobe` 读取源音频总时长与采样参数，计算源文件 SHA-256。
2. 运行 `ffmpeg silencedetect` 提取句间停顿中点，在不超过 `--max-seconds` 默认 `14.8` 秒的前提下优先按停顿切分；若某段连续语流无停顿，则按 `14.8` 秒硬切。
3. 对有效时长短于 `--min-seconds` 默认 `5.0` 秒的片段自动在尾部补静音至 `5.0` 秒，同时在清单中分别记录真实有效时长 `usableDurationSec` 与补齐时长 `paddedDurationSec`。
4. 在 `--output-dir` 下导出 `chunk_000.wav`、`chunk_001.wav` 等文件与 `chunks.json` 清单。

如果目标是 `3` 到 `5` 分钟的真人视频底板连续口播，优先改用 `latentsync-video-lip-sync` 技能，避免多段单图首帧姿态重置。

## 提交单段生成任务

图片和每段音频都必须是任务期间可匿名读取的公开 HTTPS URL：

```bash
python3 skills/minimax-h3-lip-sync/scripts/minimax_h3_lip_sync.py \
  generate \
  --image https://media.example/portrait.png \
  --audio https://media.example/chunk_000.wav \
  --resolution 768P \
  --output /tmp/h3-chunks/chunk_000.mp4
```

`--resolution` 支持 `480P`、`768P`、`1080P`、`2K`，默认值为 `768P`。`--seed` 固定随机种子用于对比测试；`--no-transcription` 关闭音频转写引导；`--no-safety-checker` 关闭内容安全检查。输出文件已存在时，脚本在查找凭证和发起请求前直接退出，需替换时传入 `--overwrite`。

正式批量跑多段前，先用一段 `5` 到 `6` 秒音频完成 smoke 验证，确认 MP4 `ftyp` 签名、`MEDIA` 输出的音视频流与音频时长一致。

## 分段视频裁切与无缝回拼

各分段视频下载为 `chunk_000.mp4`、`chunk_001.mp4` 后，运行离线子命令 `stitch-chunks` 自动裁掉补齐静音并按原时长回拼：

```bash
python3 skills/minimax-h3-lip-sync/scripts/minimax_h3_lip_sync.py \
  stitch-chunks \
  --manifest /tmp/h3-chunks/chunks.json \
  --videos-dir /tmp/h3-chunks \
  --output /tmp/lip-sync-full.mp4
```

`stitch-chunks` 会逐段校验音视频流，按 `chunks.json` 中的 `usableDurationSec` 精确裁除 `< 5.0` 秒片段尾部的补齐静音，在段间施加默认 `20ms` 的微淡入淡出消除接缝爆音，重编码输出 `+faststart` H.264/AAC MP4，并校验总时长与源音频误差不超过 `0.15` 秒。

输出旁生成的 `<output>.json` 会记录 `seamTimestampsSec` 接缝秒数列表。由于每段均从同一张静态人像起始生成，剪辑时可在 `seamTimestampsSec` 对应位置覆盖近全屏资料卡或 B-roll，遮挡段间姿态跳变。

## 验收与留证

- `generate` 下载后打印 `MEDIA codec=... pixels=... fps=... duration=... audio_streams=...` 与 `SIDECAR <output>.json`。结果无音轨时输出警告。
- `<output>.json` 中的所有媒体 URL 均脱敏为 `<url omitted>`，不写入完整上游响应、临时签名 URL 或凭证。
- 实际抽检或播放成片，核对嘴型同步与段间音频过渡。

## 余额不足

用户明确要求充值时，直接在仓库根目录运行 `python3 shared/akasha_recharge.py --recharge-usd 金额`，不要先提交视频请求。仅当官方 `https://newapi.1234bot.com/v1` 返回 `insufficient_user_quota` 时，脚本才通过共享充值控制器创建一次充值会话，并在到账后重试失败请求一次。契约见 [`shared/recharge-contract.md`](../../shared/recharge-contract.md)。
