#!/usr/bin/env python3
import argparse
import json
import math
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps


SIZE = (1080, 1350)
SCALE = 2
ROOT = Path(__file__).resolve().parent.parent
FONT_ASSETS = ROOT / "assets/fonts"
LOCAL_FONTS = Path.home() / "Library/Fonts"
CREAM = (255, 246, 228, 255)
APRICOT = (255, 204, 139, 255)
ORANGE = (220, 113, 55, 255)
INK = (60, 57, 53, 255)
MUTED = (101, 93, 81, 255)
GREEN = (104, 138, 107, 255)


def scaled(value):
    return round(value * SCALE)


def load_font(path, size):
    return ImageFont.truetype(path, scaled(size))


def bezier(a, b, c, d, count=30):
    points = []
    for t in np.linspace(0, 1, count):
        points.append(tuple(
            (1-t)**3*a[index] + 3*(1-t)**2*t*b[index] +
            3*(1-t)*t*t*c[index] + t**3*d[index]
            for index in (0, 1)
        ))
    return points


def draw_stroke(draw, points, color=CREAM, width=5):
    coordinates = [(scaled(x), scaled(y)) for x, y in points]
    brush = scaled(width)
    draw.line(coordinates, fill=color, width=brush, joint="curve")
    radius = brush / 2
    for x, y in (coordinates[0], coordinates[-1]):
        draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color)


def draw_arrow(draw, a, b, c, d, color=APRICOT, width=5):
    draw_stroke(draw, bezier(a, b, c, d), color, width)
    angle = math.atan2(d[1]-c[1], d[0]-c[0])
    wings = [
        (d[0]-21*math.cos(angle+offset), d[1]-21*math.sin(angle+offset))
        for offset in (-0.64, 0.64)
    ]
    draw_stroke(draw, [wings[0], d, wings[1]], color, width)


def resolve_font(spec, filenames, fallback):
    if spec.get("font"):
        return Path(spec["font"]).expanduser()
    for name in filenames:
        for directory in (FONT_ASSETS, LOCAL_FONTS):
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return FONT_ASSETS / fallback


def text_label(value, size, font_path, color=CREAM, angle=0, max_width=None, stroke=0):
    font = load_font(font_path, size)
    words = value.split()
    lines = []
    current = ""
    target = scaled(max_width) if max_width else None
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and target and font.getlength(candidate) > target:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    width = round(max(font.getlength(line) for line in lines)) + scaled(46)
    line_step = scaled(size * 0.88)
    height = line_step * len(lines) + scaled(38)
    label = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(label)
    for index, line in enumerate(lines):
        draw.text(
            (width/2, scaled(18)+index*line_step),
            line,
            font=font,
            fill=color,
            anchor="mt",
            stroke_width=scaled(stroke),
            stroke_fill=color,
        )
    label = label.crop(label.getbbox())
    if angle:
        label = label.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)
    return label


def place_center(layer, label, center_x, top):
    x = round(scaled(center_x) - label.width/2)
    y = scaled(top)
    if x < scaled(20) or x + label.width > layer.width - scaled(20):
        raise ValueError("Text exceeds the horizontal safe area")
    layer.alpha_composite(label, (x, y))


def add_logo(frame, spec):
    logo_path = spec.get("logo")
    if not logo_path:
        return frame
    logo_file = Path(logo_path).expanduser()
    if not logo_file.is_file():
        raise FileNotFoundError(f"Logo not found: {logo_file}")
    with Image.open(logo_file) as source:
        logo = source.convert("RGBA")
    logo.thumbnail((88, 88), Image.Resampling.LANCZOS)
    frame.alpha_composite(logo, (SIZE[0]-logo.width-72, SIZE[1]-logo.height-72))
    return frame


def render_annotated(spec):
    font_path = resolve_font(spec, ("DaysGone-Regular.ttf",), "Caveat.ttf")
    background = Path(spec["background"]).expanduser()
    with Image.open(background) as source:
        frame = ImageOps.fit(
            ImageOps.exif_transpose(source).convert("RGB"),
            SIZE,
            method=Image.Resampling.LANCZOS,
            centering=tuple(spec.get("centering", [0.5, 0.5])),
        ).convert("RGBA")

    x, y = np.meshgrid(np.linspace(0, 1, SIZE[0]), np.linspace(0, 1, SIZE[1]))
    shade_amount = (
        82*np.clip((0.25-y)/0.25, 0, 1)**1.3 +
        54*np.clip((y-0.84)/0.16, 0, 1) +
        20*np.clip((0.25-x)/0.25, 0, 1) +
        20*np.clip((x-0.75)/0.25, 0, 1)
    )
    shade = Image.new("RGBA", SIZE, (5, 9, 14))
    shade.putalpha(Image.fromarray(shade_amount.astype(np.uint8)))
    frame = Image.alpha_composite(frame, shade)

    layer = Image.new("RGBA", (SIZE[0]*SCALE, SIZE[1]*SCALE))
    draw = ImageDraw.Draw(layer)
    title = text_label(spec["title"].upper(), spec.get("title_size", 132), font_path, CREAM, 1, 920, 1)
    place_center(layer, title, 540, 68)
    title_bottom = 68 + title.height/SCALE
    draw_stroke(draw, bezier((260, title_bottom+7), (395, title_bottom), (530, title_bottom+10), (655, title_bottom+2)), APRICOT, 6)
    draw_stroke(draw, bezier((674, title_bottom+2), (715, title_bottom+6), (760, title_bottom), (810, title_bottom+3)), APRICOT, 6)

    notes = spec.get("notes", [])
    if not 2 <= len(notes) <= 4:
        raise ValueError("Annotated mode requires 2 to 4 notes")
    subject_side = spec.get("subject_side", "center")
    positions = {
        "right": [(220, 350, 5), (218, 770, 4), (875, 520, -5), (875, 990, -4)],
        "left": [(860, 350, -5), (860, 770, -4), (210, 520, 5), (210, 990, 4)],
        "center": [(220, 350, 5), (860, 520, -5), (220, 815, 4), (860, 990, -4)],
    }[subject_side]
    target_points = {
        "right": [(405, 470), (420, 900), (760, 610), (755, 970)],
        "left": [(675, 470), (660, 900), (320, 610), (325, 970)],
        "center": [(405, 470), (675, 610), (420, 910), (660, 970)],
    }[subject_side]
    for index, note in enumerate(notes):
        center, top, angle = positions[index]
        label = text_label(note, spec.get("note_size", 49), font_path, CREAM, angle, 350)
        place_center(layer, label, center, top)
        tx, ty = target_points[index]
        if center < 540:
            draw_arrow(draw, (center+130, top+105), (center+175, top+128), (tx-55, ty+10), (tx, ty))
        else:
            draw_arrow(draw, (center-130, top+105), (center-175, top+128), (tx+55, ty+10), (tx, ty))

    question = text_label(spec["question"], spec.get("question_size", 55), font_path, CREAM, 1, 930, 1)
    place_center(layer, question, 540, 1205)
    wave_start, wave_end = 400, 680
    wave = [(value, 1292+4*math.sin((value-wave_start)/9)) for value in range(wave_start, wave_end, 4)]
    draw_stroke(draw, wave, APRICOT, 5)

    layer = layer.resize(SIZE, Image.Resampling.LANCZOS)
    shadow = Image.new("RGBA", SIZE, (5, 9, 15))
    shadow.putalpha(layer.getchannel("A").filter(ImageFilter.GaussianBlur(5)).point(lambda alpha: alpha*85//100))
    frame = Image.alpha_composite(Image.alpha_composite(frame, shadow), layer)
    return add_logo(frame, spec).convert("RGB")


def paper_texture(seed=28):
    random.seed(seed)
    rng = np.random.default_rng(seed)
    y, x = np.meshgrid(np.linspace(0, 1, SIZE[1]*SCALE), np.linspace(0, 1, SIZE[0]*SCALE), indexing="ij")
    base = np.array([246, 239, 224], dtype=np.float32)
    grain = rng.normal(0, 2.2, (SIZE[1]*SCALE, SIZE[0]*SCALE, 1))
    edge = 8*((x-0.5)**2+(y-0.5)**2)[..., None]
    paper = Image.fromarray(np.clip(base-edge+grain, 0, 255).astype(np.uint8)).convert("RGBA")
    texture = Image.new("RGBA", paper.size)
    draw = ImageDraw.Draw(texture)
    for _ in range(110):
        px, py = random.randrange(paper.width), random.randrange(paper.height)
        draw.line((px, py, px+random.randrange(7, 30), py+random.choice([-1, 0, 1])), fill=(111, 89, 62, random.randrange(7, 18)))
    return Image.alpha_composite(paper, texture)


def render_note(spec):
    font_path = resolve_font(spec, ("YanShi-YouRanXiaoKai.ttf", "演示悠然小楷.ttf"), "MaShanZheng-Regular.ttf")
    sections = spec.get("sections", [])
    if not sections or any(not section for section in sections):
        raise ValueError("Note mode requires non-empty sections")
    frame = paper_texture(spec.get("seed", 28))
    layer = Image.new("RGBA", frame.size)
    draw = ImageDraw.Draw(layer)
    title = spec["title"]
    title_font = load_font(font_path, spec.get("title_size", 70))
    draw.text((scaled(84), scaled(82)), title, font=title_font, fill=INK, anchor="la")
    draw_stroke(draw, [(84, 173), (205, 168), (330, 175), (465, 168)], ORANGE, 5)

    total_lines = sum(len(section) for section in sections)
    body_size = min(44, max(31, int((880-(len(sections)-1)*46)/max(total_lines, 1)/1.35)))
    line_step = max(48, round(body_size*1.32))
    block_gap = 42
    top = 232
    highlights = set(spec.get("highlights", []))
    for section_index, section in enumerate(sections, 1):
        number_color = ORANGE if section_index % 2 else GREEN
        number_font = load_font(font_path, 24)
        draw.text((scaled(90), scaled(top+8)), f"{section_index:02d}", font=number_font, fill=number_color, anchor="la")
        body_font = load_font(font_path, body_size)
        for line_index, line in enumerate(section):
            y = top + line_index*line_step
            if line in highlights:
                bounds = draw.textbbox((scaled(152), scaled(y)), line, font=body_font, anchor="la")
                marker = Image.new("RGBA", layer.size)
                marker_draw = ImageDraw.Draw(marker)
                marker_draw.rounded_rectangle(
                    (bounds[0]-scaled(7), bounds[1]+scaled(5), bounds[2]+scaled(7), bounds[3]+scaled(4)),
                    radius=scaled(8),
                    fill=(238, 184, 92, 145),
                )
                layer.alpha_composite(marker.filter(ImageFilter.GaussianBlur(scaled(2))))
            color = ORANGE if line in highlights and section_index == len(sections) else INK
            draw.text((scaled(152), scaled(y)), line, font=body_font, fill=color, anchor="la")
        top += len(section)*line_step + block_gap
        if section_index < len(sections):
            draw_stroke(draw, [(86, top-15), (280, top-15), (310, top-21), (338, top-13), (540, top-15)], MUTED, 2)

    if top > 1255:
        raise ValueError("Note content exceeds the canvas; split the text into multiple images or shorten lines")
    draw_stroke(draw, [(840, 1212), (874, 1183), (908, 1212), (942, 1183)], GREEN, 4)
    draw.ellipse((scaled(942), scaled(1192), scaled(1000), scaled(1250)), outline=ORANGE, width=scaled(4))
    draw_stroke(draw, [(956, 1220), (968, 1231), (987, 1208)], ORANGE, 4)

    shadow = Image.new("RGBA", frame.size, (46, 38, 30, 0))
    shadow.putalpha(layer.getchannel("A").filter(ImageFilter.GaussianBlur(scaled(2))).point(lambda alpha: alpha*30//255))
    return Image.alpha_composite(Image.alpha_composite(frame, shadow), layer).resize(SIZE, Image.Resampling.LANCZOS).convert("RGB")


def main():
    parser = argparse.ArgumentParser(description="Render an Instagram atmosphere poster")
    parser.add_argument("spec", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    if args.output.exists() and not args.overwrite:
        raise FileExistsError(f"Output already exists: {args.output}")
    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    mode = spec.get("mode")
    if mode == "annotated":
        image = render_annotated(spec)
    elif mode == "note":
        image = render_note(spec)
    else:
        raise ValueError("mode must be annotated or note")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    image.save(args.output, "JPEG", quality=95, optimize=True, progressive=True, subsampling=0)
    with Image.open(args.output) as check:
        if check.size != SIZE or check.format != "JPEG":
            raise RuntimeError("Output validation failed")
        check.verify()
    print(f"saved={args.output.resolve()} pixels={SIZE[0]}x{SIZE[1]}")


if __name__ == "__main__":
    main()
