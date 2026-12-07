# 视频号封面工作流与发布文案

## 核心门禁：单句锚点与净源抽帧

1. 动笔前先用一句话写清“本条内容只回答什么”。标题、封面与简介只围绕这句话展开，不夹带未兑现的延伸叙事。
2. **严禁从带字幕、资料卡或小窗的成片（`final.mp4`）截取封面人像或背景帧**。封面人物与场景候选帧必须从只读原始 A-roll（`source`）无损抽取：

```bash
python3 scripts/cover_workflow.py extract-candidates \
  --source-video /ABSOLUTE/SOURCE/raw-aroll.mp4 \
  --edited-video /ABSOLUTE/PROJECT/deliverables/final.mp4 \
  --work-dir /ABSOLUTE/PROJECT/cover-work
```

脚本会校验源片路径与 SHA-256 不同于成片且不含内封字幕流，按固定比例抽取 10 张无损 PNG（校验 `0x89504e47` 头并按 `sourceSha256` 幂等缓存到 `cover-assets/manifest.json`），并拼出带 `[0]..[9]` 编号的 `candidates-sheet.jpg` 供挑选 `portraitIndex` 与 `sceneIndex`。

## 封面简报与背景分流

在 `cover-brief.md` 锁定：单句核心回答、选定的原始人像帧与场景帧、参考母版、锁定主标题、安静留白区与背景体制（`--background-regime`）：

- `original_scene`（原场景整理）：保留本期 A-roll 真实环境与自然光线，只做局部压暗、柔化或杂物清理以留出标题与人脸安静区，不换摄影棚或拼贴素材库。
- `themed_window`（主题背景/视窗设计）：先给主标题与人脸留出干净底区，再在背景或模板窗口内组织单一明确的主题主体；避开密集窗格、刺眼高光和穿头线条，禁止凭空生成可读企业牌匾或无依据数据。
- `fixed_spotlight`（固定聚光底）：使用克制暗底与暖聚光图形背景，不混入原视频杂景或财经拼贴。

参考母版只提供构图、字重、描边阴影、层级与留白比例，绝不复制母版中的人物身份、示例文案、水印或品牌标识。

## 母版锚定生成与有界返修状态机

默认通过 `scripts/cover_workflow.py` 复用 `gpt-image-generation/scripts/generate_openai_image.py` 执行有界生成与返修：

1. **初始化状态与 3 次额度**：

```bash
python3 scripts/cover_workflow.py init \
  --work-dir /ABSOLUTE/PROJECT/cover-work \
  --title "数学·道德经|AI的底层联系" \
  --background-regime original_scene \
  --portrait-index 2 \
  --scene-index 5 \
  --reference-template /ABSOLUTE/PATH/reference-cover.png \
  --aspect 3:4
```

2. **生成角色分离提示词并调用 ImageGen**：
   - `build-prompt` 明确区分“固定母版结构”与“当期人物身份＋逐字锁定标题”。
   - `generate` 在调用付费接口前先将 `started_uncertain` 状态 `fsync` 落盘。若进程中断或网络超时，后续重试会被自动拦截，必须先运行 `resolve-uncertain --outcome recovered|failed` 核实结果，防止静默重复扣费。
   - 每次任务默认最多 `3` 次调用；耗尽后返回 `COVER_QUOTA_EXCEEDED`，只有用户明确同意追加后才运行 `grant-batch --authorize-additional` 增加 `3` 次额度。

3. **字节绑定复查与字典序自动回滚**：
   - 复查报告（`review --review-json report.json`）必须同时记录 `full`、`thumbnail`、`reference`、`centerSquareCrop` 四项实看观察与布尔 `checks`（`text, identity, template, composition, safeZone`）。
   - `reviewedImage` 按 `realpath + SHA-256` 绑定已登记候选图，拒绝缩略图、母版图或未经登记的本地改图。
   - 按 `[critical, major, minor]` 字典序比较问题数：仅当严格改善时更新 `bestId`；若新图退步（例如新增人脸或标题 `critical` 问题），自动回滚保留原 `bestId` 并累加 `stagnant`。连续两轮未改善（`stagnant >= 2`）自动进入 `paused_no_progress`，须先通过 `revise-strategy --strategy "..."` 更换修复策略才能继续生成。

若已有干净无字底图、只需确定性本地排字，可继续调用 `scripts/render_cover.py` 渲染 3:4 封面。

## 多画幅与 1:1 中心裁切预检

交付前运行 `preflight` 校验 PNG 头与 IHDR 尺寸，一次导出 `3:4`（`1080×1440`）、`9:16`（`1080×1920`）、`16:9`（`1920×1080`）、`16:10`（`1920×1200`）适配画布、`1:1` 中心方裁切（`1080×1080`）、手机信息流缩略图（`270×360`），并拼接 `cover-preflight-board.jpg` 与 `preflight.json`：

```bash
python3 scripts/cover_workflow.py preflight \
  --image /ABSOLUTE/PROJECT/cover-work/cover-final.png \
  --output-dir /ABSOLUTE/PROJECT/qa/cover-preflight
```

必须实际打开 `cover-preflight-board.jpg` 确认主标题与人脸在 `1:1` 中心裁切和平台顶部/底部/右侧 UI 遮挡区外完整可读，缩略图一秒内读完。

## 标题结构与简介模板

先写 5 个差异化候选（关系型、反差型、收益型、问题型、判断型），选 1 个 8—16 字封面主标题，可用 `|` 指定不拆词换行位置。标题、简介与封面先组成完整发布预览供确认；确认前只保存草稿或执行 dry-run。

```markdown
# 发布文案

## 本条内容只回答什么


## 采用标题


## 简介

用 60—120 个汉字完成：提出问题 → 说明连接了哪些概念 → 给出观看收益。不直接复述封面标题。

## 话题

#人工智能 #认知 #哲学

## 备选标题

1.
2.
3.
4.
```
