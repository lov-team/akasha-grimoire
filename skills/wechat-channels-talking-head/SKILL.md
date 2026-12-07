---
name: wechat-channels-talking-head
description: 将已有中文口播、采访或知识讲解素材剪成语义完整、节奏自然、适合微信视频号发布的成片，支持真人主画面上的资料画中画、按最终音轨精确对齐字幕，并生成参考风格封面、吸睛标题、简介和发布包。用户要求剪口播、保留讲话者镜头、加画中画或资料卡、修复字幕不同步、删停顿和口误但保留原意、修复“剪掉太多意思”的版本、制作视频号竖屏成片、生成封面标题或整理发布文案时使用。
---

# 视频号口播精剪与封面

把论证完整度放在节奏之前。先锁定讲话者真正表达的命题和推理链，再剪停顿、口误和重复；不按“短就是好”压缩观点。

## 绑定项目

1. 读取用户明确给出的源视频绝对路径、用户反馈、参考封面、已有转写、字幕、EDL、预览和 QA 记录；不得按最近工程、文件名相似或声线 ID 猜源片。
2. 以最新确认版本为起点，只修复第一个未完成环节；用户指出“意思被剪没”时，恢复受影响语义段，不重新粗暴压缩全片。
3. 用绝对路径、SHA-256、时长、显示方向和代表帧共同绑定源片并只读保存；编辑副本、代理和大体积媒体放在仓库外 staging。读取旋转元数据，不能只凭编码宽高判断横竖屏。
4. 默认使用 Akasha 的本地脚本、FFmpeg 和下列 REQUIRED SUB-SKILL，不使用 gigglecut。
5. 按 [references/production-contract.md](references/production-contract.md) 建立项目目录和验收合同。

## 先锁定语义，再决定剪点

1. 探测音视频流并生成带时间码的逐字转写；专有名词、数字和引用必须人工回听。
2. 复制 [assets/semantic-map.md](assets/semantic-map.md)，写出核心命题、论证链、必要定义、例证、转折、限定和结论。
3. 复制 [assets/cut-plan.csv](assets/cut-plan.csv)，逐段标记：
   - `safe_cut`：纯静音、无意义语气词、完整重复、明确口误后的废弃版本；
   - `review`：看似重复但承担递进、转折、情绪或解释作用；
   - `must_keep`：命题、因果桥、定义、例证、反方回应、限定和结论。
4. 第一版保留 90%—100% 的有效语义句，只做保守净化。不得剪掉抽象概念之间的连接句；“数学—经典思想—AI”这类跨域主题尤其要保留定义、类比边界和推导桥梁。
5. 每个删除决定记录原始时间码、逐字内容、删除理由和对语义链的影响。无法证明“删除后命题不变”的片段先保留。

详细判定规则见 [references/semantic-editing.md](references/semantic-editing.md)。

## 完成口播剪辑

**REQUIRED SUB-SKILL:** 使用 `$video-editing` 建立可追溯 `edl.json` 并确定性渲染。

1. 先按转写完成 A-roll 粗剪，再处理画面节奏；不要先凭波形批量删静音。
2. 删除停顿时保留自然呼吸和句间余量，避免切掉辅音、尾音、笑声或思考感。硬跳切前后保留小 handle。
3. 默认把 A-roll 真人作为始终存在的主画面；用轻微 punch-in、字幕层级、关键词卡片和少量资料画中画缓解视觉疲劳，不把“加 B-roll”理解成长时间全屏遮住讲话者。
4. 资料画面只解释当下口播句。`1080×1920` 竖屏默认采用 `1000×1640` 近全屏解释卡（放置于 `x=40, y=100`，淡入 `0.25s`，淡出 `0.30s`，字幕重新叠在卡片上方 `captionsOnTop: true`），说完立即退回人物主画面；不得为避让人物把资料缩成 `< 700px` 宽的右上角小角标（仅在必须同时展示手势与极简提示时填写 `allowSmallPipReason` 例外）。烧录前运行 `scripts/validate_card_plan.py` 校验几何尺寸、阅读速度预算（6 阅读单位/秒，资料卡保底 48 帧）与字幕边界不拖尾，详细规则见 [references/picture-in-picture.md](references/picture-in-picture.md)。
5. 锁定 A-roll 和最终声音后，从成片最终音轨重新 STT，再生成字幕；不得按剪辑段字数比例推算时间。复制 `assets/caption-terms.json` 校正并保护专名/术语，使用 `scripts/align_final_captions.py` 生成可回溯 SRT 和同步报告，详细规则见 [references/caption-sync.md](references/caption-sync.md)。
6. 默认输出 1080×1920、30fps、H.264/AAC；源画幅或用户合同不同则以合同为准。最终 AAC 编码后重新测响度与真峰值。

需要修补单个口误或补录短句时，**REQUIRED SUB-SKILL:** 使用 `$fish-audio-speech` 的已绑定私人声线和 S2.1 `--style`；生成后用 STT 回验并与原声响度、房间感和节奏匹配。原声可用时不整段替换。

## 生成封面与发布文案

1. **严禁从带字幕、资料卡或小窗的成片（`final.mp4`）截取封面帧**。必须从只读原始 A-roll（`source`）调用 `scripts/cover_workflow.py extract-candidates` 抽取 10 张无损 PNG 候选帧与 `candidates-sheet.jpg`，从中挑选表情清楚、眼神自然的人物帧与场景帧。用户提供参考封面时，只提取构图、色彩、字重、层级和留白，不复制母版人物身份、原文案或品牌元素。
2. 先用一句话锁定“本条内容只回答什么”，写 5 个标题候选后选定 1 个 8—16 字封面标题（`|` 指定语义换行），按 [references/cover-and-copy.md](references/cover-and-copy.md) 完成 `cover-brief.md` 与 `publish-copy.md`。
3. 需要参考母版与当期人像合成整图或生成视觉底图时，**REQUIRED SUB-SKILL:** 使用 `$gpt-image-generation`，通过 `scripts/cover_workflow.py` 执行有界状态机（`init` 锁定标题与 `original_scene | themed_window | fixed_spotlight` 背景体制 → `build-prompt` 角色分离提示词 → `generate` 落盘 `started_uncertain` 后调用 `generate_openai_image.py` 并严守 3 次额度 → `review` 校验候选图 `realpath + SHA-256` 并按 `[critical, major, minor]` 字典序自动回滚退步稿，连续两轮无改善暂停要求 `revise-strategy`）：

```bash
python3 scripts/cover_workflow.py extract-candidates --source-video /ABSOLUTE/SOURCE/raw.mp4 --edited-video /ABSOLUTE/PROJECT/deliverables/final.mp4 --work-dir /ABSOLUTE/PROJECT/cover-work
python3 scripts/cover_workflow.py init --work-dir /ABSOLUTE/PROJECT/cover-work --title "数学·道德经|AI的底层联系" --background-regime original_scene --portrait-index 2 --scene-index 5 --reference-template /ABSOLUTE/PATH/ref.png
python3 scripts/cover_workflow.py generate --work-dir /ABSOLUTE/PROJECT/cover-work --size 1024x1536
python3 scripts/cover_workflow.py review --work-dir /ABSOLUTE/PROJECT/cover-work --review-json /ABSOLUTE/PROJECT/cover-work/review-01.json
```

4. 若已有干净无字底图、只需确定性排字，继续使用 `scripts/render_cover.py` 渲染 3:4 视频号封面母版：

```bash
python3 scripts/render_cover.py \
  --image /ABSOLUTE/PATH/cover-background.png \
  --title "数学·道德经|AI的底层联系" \
  --subtitle "它们都在寻找世界背后的结构" \
  --label "认知与技术" \
  --output /ABSOLUTE/PROJECT/deliverables/cover-3x4.png
```

5. 运行多画幅与安全区预检，并实际查看 `cover-preflight-board.jpg`：

```bash
python3 scripts/cover_workflow.py preflight \
  --image /ABSOLUTE/PROJECT/deliverables/cover-3x4.png \
  --output-dir /ABSOLUTE/PROJECT/qa/cover-preflight
```

逐项确认 `3:4`、`9:16`、`16:9`、`16:10` 适配画布、`1:1` 中心裁切与 `270×360` 手机缩略图：脸、主标题和核心视觉不被 `1:1` 裁断或平台 UI 遮挡，确认前只保存草稿或 dry-run。

## 验收与交付

**REQUIRED SUB-SKILL:** 使用 `$video-qc` 完成完整解码、黑帧/冻结/静音/响度、代表帧、字幕和完整播放验收。

另外逐项审查：

- `semantic-map.md` 的每个 `must_keep` 是否都能在成片定位；
- 前 3 秒是否给出观看理由，但没有为了钩子改变原意；
- 跳切是否自然，口型、手势和环境声是否连续；
- 片头、中段、结尾是否都能看见讲话者，画中画是否遮挡脸、手势、字幕或平台安全区；
- 字幕是否来自最终音轨，长停顿前后是否同步，专名和术语是否跨屏或跨行断裂；
- 封面承诺、标题、简介是否由成片内容兑现；
- 成片、封面和文案是否重新打开并实际查看；最终编码文件是否重新完整解码并复测响度、真峰值、黑帧、冻结和长静音。

交付 `final.mp4`、`captions.srt`、`caption-sync-report.json`、`visual-overlay-plan.json`、`semantic-map.md`、`cut-plan.csv`、`edl.json`、来源与许可清单、渲染记录、`cover-3x4.png`、`publish-copy.md` 和 QA 报告。任何 blocker/major 未清零时继续修订，不把预览当成最终成片。
