# 渲染脚本

运行：

```bash
python3 scripts/render_poster.py spec.json output.jpg
```

需要 Pillow 和 NumPy。可用 `python3 -m pip install -r requirements.txt` 安装。可通过 JSON 的 `font` 指定字体文件绝对路径。字体搜索顺序和许可证见 [字体说明](fonts.md)。

## 氛围摄影批注图

```json
{
  "mode": "annotated",
  "background": "/absolute/path/to/photo.png",
  "title": "KEEP CLIMBING",
  "notes": ["Slow is still forward.", "Breathe with the climb.", "A pause is part of it."],
  "question": "What are you climbing toward?",
  "subject_side": "right"
}
```

`notes` 支持 2–4 条。`subject_side` 可为 `left`、`center` 或 `right`，脚本据此避让人物。背景会居中裁成 1080×1350。复杂场景可复制脚本的图形逻辑后手动调整坐标。

## 中文笔记图

```json
{
  "mode": "note",
  "title": "亲爱的大学生",
  "sections": [
    ["我认为，", "我们更应该多去思考", "自己想要的是什么。"],
    ["竞争本身没有错，", "错的是一直沿用旧的思维。"],
    ["忙碌不应该成为", "不进步的借口。"]
  ],
  "highlights": ["自己想要的是什么。", "不进步的借口。"]
}
```

每个数组是一段。长文应先人工按语义断行。脚本会缩小字号以容纳内容，但不会改写文字。
