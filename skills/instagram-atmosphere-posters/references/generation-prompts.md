# 生图模型与提示词

## 模型

默认使用 Akasha 的 `gpt-image-2.5-sunburst`。从仓库根目录调用 [GPT Image 生成脚本](../../gpt-image-generation/SKILL.md)，由该 Skill 处理认证、写盘与校验。

```bash
python3 skills/gpt-image-generation/scripts/generate_openai_image.py \
  --base-url https://llmapi.lovbrowser.com/v1 \
  --model gpt-image-2.5-sunburst --size 1024x1536 --timeout 180 \
  --prompt "$POSTER_SCENE_PROMPT" --output /absolute/path/to/background.png
```

`POSTER_SCENE_PROMPT` 使用下面的结构。读取脚本返回的实际文件路径和尺寸，再裁成 4:5。续图用 `--image` 指向前一张无字底图。

## 底图提示词结构

```text
Use case: photorealistic-natural
Asset type: vertical 4:5 Instagram lifestyle campaign photograph
Scene: [地点、时间、天气、前中后景]
Subject: [人物外形、服装、产品]
Action: [正在发生的具体动作和身体姿势]
Camera: [景别、机位、方向、镜头运动]
Lighting: [主光方向、冷暖关系、轮廓光]
Composition: [主体所在区域、路径动线、文字留白]
Mood: [2–3 个具体情绪词]
Texture: natural skin, real material texture, restrained grade, subtle film grain
Constraints: realistic anatomy; unbranded clothing; no final typography, letters, logo, watermark or extra people
```

提示词必须同时说明动作和留白。只写“有氛围感”会得到不可控的风景照。

## 连续组图

把第一张作为第二张参考图。在编辑提示词中逐项冻结人物身份、发型、服装、背包和色彩，并明确更改镜头、动作与景别。示例：第一张低机位侧拍跨越岩石，第二张背后远景走向山脊。

## 产品界面

产品界面不交给模型重画。可生成与截图匹配的背景或人物场景，再将真实截图后期合成。界面文字、数据、状态栏和 Logo 必须来自真实素材。

## 禁止项

最终文字、随机品牌、服装 Logo、路牌文字、重复人物、额外肢体、失真的运动姿势、过度 HDR、无来源的产品指标。
