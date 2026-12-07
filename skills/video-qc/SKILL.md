---
name: video-qc
description: 对视频成片、预览和生成片段执行联合质量验收，覆盖 ffprobe/FFmpeg 解码、时长、分辨率、帧率、音视频流、黑帧、冻结、静音、响度、字幕，口播剪辑语音波形对齐与切点跳变审计，macOS Apple Vision 编码帧 OCR、安全边距、人脸遮挡与资料卡提前泄底检查，以及时间线胶片条+波形诊断图与代表帧叙事连续性审阅。用户要求检查视频质量、验收成片、审计口播切点、检查字幕遮脸或资料卡泄底、诊断导出或生成 QA 报告时使用。
---

# 视频成片验收

把机器可测指标、视觉抽查和完整播放分开记录。退出码或模型任务成功只证明处理完成。

## 运行技术检查

执行脚本前将本 Skill 目录解析为绝对路径并记作 `qc_skill_dir`：

```bash
python3 "$qc_skill_dir/scripts/check_video.py" /ABSOLUTE/PATH/final.mp4 \
  --report /ABSOLUTE/PROJECT/qa/technical.json \
  --frames-dir /ABSOLUTE/PROJECT/qa/frames
```

按项目合同传入 `--width`、`--height`、`--fps`、时长或响度阈值。脚本执行完整解码、媒体探测、黑帧/冻结/静音检测、响度分析和代表帧提取；有 SRT 时传 `--srt`。无声片必须显式传 `--allow-no-audio`。

## 口播剪辑波形与切点审计

对基于源片剪辑的口播成片，核对保留片段在 `250-3800Hz` 语音频段的滑窗互相关偏移、漂移与切点跳变：

```bash
/opt/homebrew/bin/python3.14 "$qc_skill_dir/scripts/audit_speech_cuts.py" \
  --source /ABSOLUTE/PATH/source.mp4 \
  --actual /ABSOLUTE/PATH/final.mp4 \
  --mapping /ABSOLUTE/PROJECT/edl.json \
  --output /ABSOLUTE/PROJECT/qa/speech_cuts.json
```

`--mapping` 支持 `{"retained": [{"sourceStart", "sourceEnd", "targetStart", "targetEnd"}]}`，也兼容 `edl.json` 的 `keeps` 或 `clips`。脚本校验 `rho >= 0.75`、`|offsetMs| <= 33.34`、`driftSpreadMs <= 33.34`、`|durationDiffSec| <= 0.05`，并扫描每个切点 `±20ms` 内的 `large_sample_jump`（相邻采样差 `> 0.25`）和 `possible_clipping`（`|x| >= 0.999` 达 3 个采样）。退出码 `0` 为 `pass`，`2` 为 `fail` 或切点告警（传 `--allow-seam-warnings` 时仅记录不阻断），`3` 为 `pending`。该报告固定记录 `listened: false`，不能替代真耳试听。

## 编码画面 Vision OCR 与几何门禁（macOS）

在 macOS 上调用原生 Apple Vision（`vision_ocr_faces.swift`，自动编译缓存），对实际编码像素做字幕与资料卡几何核验：

```bash
/opt/homebrew/bin/python3.14 "$qc_skill_dir/scripts/check_encoded_vision.py" \
  --video /ABSOLUTE/PATH/final.mp4 \
  --captions /ABSOLUTE/PROJECT/captions.json \
  --cards /ABSOLUTE/PROJECT/cards.json \
  --output /ABSOLUTE/PROJECT/qa/encoded_vision.json
```

`--captions` 支持 `captions.json`、`timeline.json` 或 `.srt`。脚本在字幕可读中点、资料卡 `[startFrame+1, endFrame-1]` 与延迟区域 `showStartFrame - 1` 抽取无损 PNG 帧并检查：

- 符号敏感文本归一：保留 `% . + - ≠ = ≤ ≥` 并统一负号字形，漏负号、小数点或百分号不会误判匹配。
- 安全区：匹配文本框必须落在水平安全区内（默认 `5%`，1080p 为 `[54, 1026]`），越界记 `text_outside_safe_margin`。
- 人脸零遮挡：当该帧无近全屏资料卡遮盖人物（`coversSpeaker: true`，卡片面积 `>= 50%` 画幅如 `1000×1640` 时默认为 `true`）时，文本框与人脸重叠记 `caption_overlaps_face`。
- 资料卡延迟防泄底：若 `regions[]` 声明 `showStartFrame > card.startFrame`，在 `showStartFrame - 1` 提前检出归属该区域的文字记 `premature_card_text_reveal`。
- 未被 OCR 独立确认的文本一律记入 `pending`（退出码 `3`），绝不静默算作 `pass`。

## 切点与停顿局部可视化诊断

需要对疑似吞字、气口误切或长停顿做局部下钻时，按需生成胶片条 + `16kHz` RMS 波形 + Fish Audio 词级刻度与切点虚线合成图（不要对全片逐句循环调用）：

```bash
/opt/homebrew/bin/python3.14 "$qc_skill_dir/scripts/timeline_view.py" \
  /ABSOLUTE/PATH/final.mp4 10.0 16.0 \
  -o /ABSOLUTE/PROJECT/qa/timeline_10_16.png \
  --transcript /ABSOLUTE/PROJECT/subtitles/fish_stt_raw.json \
  --seam-sec 12.40 14.85
```

`--transcript` 原生支持 Fish Audio 分块 `raw_responses`、扁平 `segments`、`captions.json` 的 `cues` 和通用 `words`；`>= 400ms` 静音区以半透明蓝底标出，`--seam-sec` 以红色竖向虚线标出切点。

## 视觉与叙事检查

读取 `technical.json` 和全部代表帧，再按 [references/review-rubric.md](references/review-rubric.md) 检查：

- 主体、商品、服装、道具、场景和光线连续性。
- 轴线、视线、运动方向、动作衔接和转场意义。
- 开场观看理由、信息推进、情绪曲线、镜头可读时间和结尾兑现。
- 字幕逐字准确性、安全区、断句和与说话者/画面的冲突。
- 对白、环境、音效和音乐的层级与空间连续性。

代表帧通过后仍必须完整播放一次；抽帧发现不了短闪、爆音、音画不同步和节奏问题。

## 追溯与裁决

将每个问题记录为：严重级别、时间码、`clip_id`/`shot_id`、观察事实、责任阶段和最小重跑范围。

- `blocker`：文件损坏、缺轨、错误画幅、关键事实/主体错误、严重连续性或来源缺失。
- `major`：明显黑帧、冻结、不同步、字幕错误、节奏或声音问题影响观看。
- `minor`：不阻断发布但应在下一版修复的问题。

仅当技术报告 `ok=true`、blocker/major 清零、来源清单覆盖所有采用素材且完整播放通过时，写入最终 PASS。不要用平均分抵消关键失败。

交付技术 JSON、代表帧目录、人工审阅 Markdown 和最终裁决。
