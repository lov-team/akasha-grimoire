# 口播人物与近全屏解释卡规范

## 默认构图与手机可读性基准

- 把 A-roll 真人设为全片底层主画面。冷开场、核心个人判断、情绪转折和结尾收束完整保留人物镜头。
- 知识口播的资料卡首先保证手机端一眼可读，不得为持续避让人物而把图表、论据或结构卡缩成右上角小角标（宽度 `< 700px`）。
- `1080×1920` 竖屏默认采用近全屏解释卡基准：画布尺寸 `1000×1640`，放置坐标 `x=40, y=100`，淡入 `0.25` 秒，淡出 `0.30` 秒，字幕重新叠在卡片上方（`captionsOnTop: true`）。
- 近全屏解释卡只在直接解释当下口播句子的时段短暂进入，说完立即退回人物主画面；不得长时间挂卡替代讲话者，也不得无故全屏铺满 B-roll。
- 仅当画面必须同时展示讲话者关键手势与极简视觉提示时，才允许使用小尺寸画中画，且必须在 `visual-overlay-plan.json` 填写非空的 `allowSmallPipReason` 说明理由。

## 阅读速度预算与防拖尾规则

每张卡片的停留帧数必须满足确定性阅读预算（默认 `30fps`）：

1. **阅读单位计数**：中文及全角字符计 `1.0` 单位，ASCII 字母、数字与符号计 `0.6` 单位，空白与普通标点计 `0`。
2. **有效不透明帧数**：`opaque_frames = total_frames - fade_in_frames - fade_out_frames`。
3. **最低可读帧门槛**：按每秒 `6.0` 个阅读单位计算，`opaque_frames >= max(24 if kind == "title" else 48, ceil(units * fps / 6.0))`。普通资料卡保底 `48` 帧（`30fps` 下 `1.6` 秒），标题卡保底 `24` 帧；任何总长 `< 24` 帧的闪切碎卡直接判定不合格。
4. **禁止跨句拖尾凑时长**：卡片结束时间不得越过下一句无关口播的起点（`nextUnrelatedCueStartSec`，或 `--captions` 中 `cueIds` 之后的下一条字幕起点）。若当前语义段时长不足以读完卡片文字，必须在原句范围内精简字数或拆成两张卡，不得拉长原声或侵入下一句。

## 编排与校验流程

1. 复制 `assets/visual-overlay-plan.json`，填写每张卡的 `id`、`kind`（`data` 或 `title`）、`start`、`end`、`layout`（默认 `x=40, y=100, width=1000, height=1640`）、`fade_in: 0.25`、`fade_out: 0.30`、`captionsOnTop: true`、`text`（或 `regions`）及 `cueIds` / `nextUnrelatedCueStartSec`。
2. 渲染成片前运行确定性校验脚本：

```bash
python3 scripts/validate_card_plan.py \
  --plan /ABSOLUTE/PROJECT/editorial/visual-overlay-plan.json \
  --fps 30 \
  --captions /ABSOLUTE/PROJECT/editorial/captions.srt \
  --output /ABSOLUTE/PROJECT/qa/card-plan-validation.json
```

3. 输出带顶层字幕的卡片代表帧，缩小到手机列表尺寸抽检：缩略图读不清字号或对比度不足时直接返工卡片版式。
4. 在片头 `0.5` 秒、每个卡片进出点、全片 `25%/50%/75%` 和结尾抽帧，确认人物出场连续、字幕叠在卡片上方且未撞平台安全区。

## 验收清单

- 开头、中段、结尾都有清楚的人物主画面，最后一段留给人物完整收束结论。
- `validate_card_plan.py` 退出码为 `0`，无角标缩水、无阅读帧不足、无 `< 24` 帧闪切、无越界拖尾。
- 每张近全屏卡都能指明对应的口播原句，字幕始终位于卡片上层且不遮挡卡片核心数字。
