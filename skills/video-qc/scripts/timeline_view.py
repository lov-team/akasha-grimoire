#!/usr/bin/env python3
"""Render a composite filmstrip, 16kHz RMS waveform, Fish STT token-tick, and seam-marker diagnostic PNG."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont


FONT_CANDIDATES = [
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]

BG = (18, 18, 22)
PANEL_BG = (28, 28, 34)
FG = (235, 235, 235)
DIM = (120, 120, 132)
TICK_COLOR = (175, 195, 230)
SILENCE_FILL = (50, 88, 138, 120)
WAVE_STROKE = (140, 180, 255)
WAVE_FILL = (140, 180, 255, 64)
SEAM_COLOR = (245, 78, 78, 235)


def require_ffmpeg(explicit: str | Path | None = None) -> str:
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(str(explicit))
        if found:
            return found
        raise RuntimeError(f"ffmpeg executable not found: {explicit}")
    found = shutil.which("ffmpeg")
    if not found:
        raise RuntimeError("missing required tool: ffmpeg")
    return found


def load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _probe_video_duration(video: Path, ffmpeg_bin: str) -> float | None:
    ffprobe_candidate = Path(ffmpeg_bin).with_name("ffprobe")
    ffprobe_bin = str(ffprobe_candidate) if ffprobe_candidate.is_file() else shutil.which("ffprobe")
    if not ffprobe_bin:
        return None
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    try:
        val = float(proc.stdout.strip())
    except ValueError:
        return None
    return val if val > 0 else None


def extract_frames(
    video: Path,
    start: float,
    end: float,
    n_frames: int,
    dest_dir: Path,
    ffmpeg_bin: str,
) -> list[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    media_duration = _probe_video_duration(video, ffmpeg_bin)
    clamped_end = min(end, max(start, media_duration - 0.05)) if media_duration is not None else end
    count = max(1, n_frames)
    if count == 1:
        timestamps = [(start + clamped_end) / 2.0]
    else:
        span = max(0.0, clamped_end - start)
        # Keep the last thumbnail slightly inside `end` so exact-EOF seeks always yield a frame.
        safe_end = max(start, clamped_end - min(0.04, span * 0.02))
        step = (safe_end - start) / (count - 1)
        timestamps = [start + index * step for index in range(count)]

    paths: list[Path] = []
    for index, timestamp in enumerate(timestamps):
        out = dest_dir / f"frame_{index:03d}.png"
        cmd = [
            ffmpeg_bin,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            "scale=320:-2",
            str(out),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if not out.is_file() or out.stat().st_size == 0:
            raise RuntimeError(f"ffmpeg produced no thumbnail frame at {timestamp:.3f}s for {video}")
        paths.append(out)
    return paths


def decode_pcm_16k(video: Path, start: float, end: float, ffmpeg_bin: str) -> np.ndarray:
    duration = max(0.001, end - start)
    cmd = [
        ffmpeg_bin,
        "-nostdin",
        "-v",
        "error",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(video),
        "-t",
        f"{duration:.3f}",
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "s16le",
        "-",
    ]
    completed = subprocess.run(cmd, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if completed.returncode != 0 or not completed.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(completed.stdout, dtype="<i2").astype(np.float32) / 32768.0


def compute_rms_envelope(pcm: np.ndarray, bins: int) -> np.ndarray:
    target_bins = max(1, bins)
    if pcm.size == 0:
        return np.zeros(target_bins, dtype=np.float32)
    edges = np.linspace(0, pcm.size, target_bins + 1, dtype=np.int64)
    env = np.zeros(target_bins, dtype=np.float32)
    for idx in range(target_bins):
        lo, hi = int(edges[idx]), int(edges[idx + 1])
        if hi <= lo:
            lo = min(lo, pcm.size - 1)
            hi = lo + 1
        chunk = pcm[lo:hi]
        env[idx] = float(np.sqrt(np.mean(chunk * chunk)))
    peak = float(env.max())
    if peak > 0.0:
        env = env / peak
    return env


def _coerce_token(item: dict[str, Any], offset: float = 0.0, fps: float = 30.0) -> dict[str, Any] | None:
    if item.get("type") == "spacing":
        return None
    raw_text = item.get("text")
    if raw_text is None:
        raw_text = item.get("word")
    if raw_text is None:
        raw_text = item.get("caption")
    text = str(raw_text or "").strip()
    if not text:
        return None

    start_val = item.get("start")
    if start_val is None:
        start_val = item.get("startSec", item.get("sttStartSec", item.get("captionStartSec")))
    if start_val is None and item.get("startFrame") is not None:
        start_val = float(item["startFrame"]) / fps

    end_val = item.get("end")
    if end_val is None:
        end_val = item.get("endSec", item.get("sttEndSec", item.get("captionEndSec")))
    if end_val is None and item.get("endFrame") is not None:
        end_val = float(item["endFrame"]) / fps

    if start_val is None or end_val is None:
        return None
    start_sec = float(start_val) + offset
    end_sec = max(start_sec, float(end_val) + offset)
    return {"start": start_sec, "end": end_sec, "text": text, "type": "word"}


def _dedupe_tokens(tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(tokens, key=lambda item: (item["start"], item["end"]))
    deduped: list[dict[str, Any]] = []
    for item in ordered:
        key = item["text"].casefold()
        if any(
            prev["text"].casefold() == key
            and abs(item["start"] - prev["start"]) <= 0.12
            and abs(item["end"] - prev["end"]) <= 0.12
            for prev in deduped[-8:]
        ):
            continue
        deduped.append(item)
    return deduped


def parse_transcript_tokens(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        tokens = [_coerce_token(item) for item in data if isinstance(item, dict)]
        return [tok for tok in tokens if tok is not None]
    if not isinstance(data, dict):
        return []

    fps = float(data.get("fps") or 30.0)
    if fps <= 0:
        fps = 30.0

    for flat_key in ("words", "segments"):
        entries = data.get(flat_key)
        if isinstance(entries, list) and entries:
            tokens = [_coerce_token(item, fps=fps) for item in entries if isinstance(item, dict)]
            valid = [tok for tok in tokens if tok is not None]
            if valid:
                return sorted(valid, key=lambda item: (item["start"], item["end"]))

    raw_responses = data.get("raw_responses")
    if isinstance(raw_responses, list) and raw_responses:
        chunk_tokens: list[dict[str, Any]] = []
        for chunk in raw_responses:
            if not isinstance(chunk, dict):
                continue
            offset = float(chunk.get("start") or 0.0)
            resp = chunk.get("response") if isinstance(chunk.get("response"), dict) else chunk
            items = resp.get("words") if isinstance(resp.get("words"), list) and resp.get("words") else resp.get("segments")
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    tok = _coerce_token(item, offset=offset, fps=fps)
                    if tok is not None:
                        chunk_tokens.append(tok)
        if chunk_tokens:
            return _dedupe_tokens(chunk_tokens)

    cues = data.get("cues")
    if isinstance(cues, list) and cues:
        tokens = [_coerce_token(item, fps=fps) for item in cues if isinstance(item, dict)]
        return sorted([tok for tok in tokens if tok is not None], key=lambda item: (item["start"], item["end"]))

    scenes = data.get("scenes")
    if isinstance(scenes, list) and scenes:
        scene_tokens: list[dict[str, Any]] = []
        for scene in scenes:
            if not isinstance(scene, dict) or not isinstance(scene.get("lines"), list):
                continue
            for line in scene["lines"]:
                if isinstance(line, dict):
                    tok = _coerce_token(line, fps=fps)
                    if tok is not None:
                        scene_tokens.append(tok)
        if scene_tokens:
            return sorted(scene_tokens, key=lambda item: (item["start"], item["end"]))

    return []


def tokens_in_range(transcript_path: Path | None, start: float, end: float) -> list[dict[str, Any]]:
    if transcript_path is None or not transcript_path.is_file():
        return []
    data = json.loads(transcript_path.read_text(encoding="utf-8-sig"))
    all_tokens = parse_transcript_tokens(data)
    return [tok for tok in all_tokens if tok["end"] > start and tok["start"] < end]


def find_token_silences(
    tokens: list[dict[str, Any]],
    start: float,
    end: float,
    threshold: float = 0.4,
) -> list[tuple[float, float]]:
    gaps: list[tuple[float, float]] = []
    cursor = start
    for tok in sorted(tokens, key=lambda item: (item["start"], item["end"])):
        tok_start = max(start, float(tok["start"]))
        if tok_start - cursor >= threshold:
            gaps.append((cursor, tok_start))
        cursor = max(cursor, min(end, float(tok["end"])))
    if end - cursor >= threshold:
        gaps.append((cursor, end))
    return gaps


def find_acoustic_silences(
    pcm: np.ndarray,
    start: float,
    end: float,
    rate: int = 16000,
    threshold_sec: float = 0.4,
    rms_floor: float = 0.008,
) -> list[tuple[float, float]]:
    if pcm.size == 0:
        return []
    hop = max(1, int(0.02 * rate))
    gaps: list[tuple[float, float]] = []
    quiet_start: float | None = None
    for offset in range(0, pcm.size, hop):
        chunk = pcm[offset : offset + hop]
        rms = float(np.sqrt(np.mean(chunk * chunk))) if chunk.size else 0.0
        t0 = start + offset / rate
        t1 = min(end, start + (offset + chunk.size) / rate)
        if rms < rms_floor:
            if quiet_start is None:
                quiet_start = t0
        else:
            if quiet_start is not None and (t0 - quiet_start) >= threshold_sec:
                gaps.append((quiet_start, t0))
            quiet_start = None
    if quiet_start is not None and (end - quiet_start) >= threshold_sec:
        gaps.append((quiet_start, end))
    return gaps


def draw_dashed_vline(
    draw: ImageDraw.ImageDraw,
    x: int,
    y0: int,
    y1: int,
    color: tuple[int, int, int, int],
    dash: int = 7,
    gap: int = 5,
    width: int = 2,
) -> None:
    cursor = y0
    while cursor < y1:
        seg_end = min(y1, cursor + dash)
        draw.line((x, cursor, x, seg_end), fill=color, width=width)
        cursor += dash + gap


def render_timeline(
    video: Path,
    start: float,
    end: float,
    out_path: Path,
    n_frames: int = 10,
    transcript: Path | None = None,
    seams: list[float] | None = None,
    ffmpeg_bin: str | None = None,
) -> dict[str, Any]:
    if end <= start:
        raise ValueError("end_sec must be greater than start_sec")
    ffmpeg = require_ffmpeg(ffmpeg_bin)
    seam_points = sorted(s for s in (seams or []) if start <= s <= end)

    with tempfile.TemporaryDirectory(prefix="timeline-view-") as tmp:
        tmp_dir = Path(tmp)
        frame_paths = extract_frames(video, start, end, n_frames, tmp_dir, ffmpeg)

        frame_h = 180
        filmstrip_y = 52
        token_band_h = 44
        wave_y = filmstrip_y + frame_h + token_band_h
        wave_h = 220
        ruler_y = wave_y + wave_h + 4
        canvas_height = ruler_y + 58

        thumbs: list[Image.Image] = []
        for fp in frame_paths:
            with Image.open(fp) as raw_img:
                rgb = raw_img.convert("RGB")
            aspect = rgb.width / max(1, rgb.height)
            new_w = max(24, int(round(frame_h * aspect)))
            thumbs.append(rgb.resize((new_w, frame_h), Image.Resampling.LANCZOS))

        gap_px = 4
        total_thumb_w = sum(img.width for img in thumbs) + max(0, len(thumbs) - 1) * gap_px
        content_w = max(1400, min(2200, total_thumb_w))
        canvas_width = max(1600, content_w + 100)

        canvas = Image.new("RGB", (canvas_width, canvas_height), BG)
        draw = ImageDraw.Draw(canvas, "RGBA")

        header_font = load_font(20)
        label_font = load_font(13)
        token_font = load_font(12)

        strip_max_w = canvas_width - 100
        cursor_x = 50
        if total_thumb_w <= strip_max_w:
            for img in thumbs:
                canvas.paste(img, (cursor_x, filmstrip_y))
                cursor_x += img.width + gap_px
            draw_width = max(200, cursor_x - 50 - gap_px)
        else:
            scale = strip_max_w / total_thumb_w
            scaled_h = max(32, int(round(frame_h * scale)))
            scaled_gap = max(2, int(round(gap_px * scale)))
            for img in thumbs:
                scaled_w = max(16, int(round(img.width * scale)))
                resized = img.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
                canvas.paste(resized, (cursor_x, filmstrip_y + (frame_h - scaled_h) // 2))
                cursor_x += scaled_w + scaled_gap
            draw_width = max(200, cursor_x - 50 - scaled_gap)

        strip_x0 = 50
        strip_x1 = strip_x0 + draw_width
        strip_span = max(1, strip_x1 - strip_x0)

        def time_to_x(sec: float) -> int:
            frac = (sec - start) / max(1e-6, end - start)
            clamped = min(1.0, max(0.0, frac))
            return int(round(strip_x0 + clamped * strip_span))

        tokens = tokens_in_range(transcript, start, end)
        pcm = decode_pcm_16k(video, start, end, ffmpeg)
        silences = (
            find_token_silences(tokens, start, end, threshold=0.4)
            if tokens
            else find_acoustic_silences(pcm, start, end, threshold_sec=0.4)
        )

        seam_note = f", {len(seam_points)} seam(s)" if seam_points else ""
        header = (
            f"{video.name}   {start:.2f}s -> {end:.2f}s   "
            f"({(end - start):.2f}s, {len(thumbs)} frames, {len(tokens)} tokens{seam_note})"
        )
        draw.text((strip_x0, 14), header, fill=FG, font=header_font)

        draw.rectangle((strip_x0, wave_y, strip_x1, wave_y + wave_h), fill=PANEL_BG)

        for sil_start, sil_end in silences:
            xa = time_to_x(sil_start)
            xb = max(xa + 1, time_to_x(sil_end))
            draw.rectangle((xa, wave_y, xb, wave_y + wave_h), fill=SILENCE_FILL)

        env = compute_rms_envelope(pcm, bins=max(240, strip_span))
        mid_y = wave_y + wave_h // 2
        max_amp = wave_h // 2 - 8
        points_top: list[tuple[int, int]] = []
        points_bot: list[tuple[int, int]] = []
        denom = max(1, len(env) - 1)
        for idx, val in enumerate(env):
            xi = strip_x0 + int(round(idx * strip_span / denom))
            amp = int(round(float(val) * max_amp))
            points_top.append((xi, mid_y - amp))
            points_bot.append((xi, mid_y + amp))
        if points_top:
            poly = points_top + list(reversed(points_bot))
            draw.polygon(poly, fill=WAVE_FILL)
            draw.line(points_top, fill=WAVE_STROKE, width=1)
            draw.line(points_bot, fill=WAVE_STROKE, width=1)

        row_right = [-9999, -9999]
        for tok in tokens:
            ts = max(start, float(tok["start"]))
            te = min(end, float(tok["end"]))
            mid_sec = 0.5 * (ts + te)
            cx = time_to_x(mid_sec)
            draw.line((cx, wave_y - 6, cx, wave_y + 2), fill=TICK_COLOR, width=1)
            label = tok["text"]
            approx_w = max(14, len(label) * 11)
            for row_idx in (0, 1):
                if cx - row_right[row_idx] >= 6:
                    ty = wave_y - 21 - row_idx * 16
                    draw.text((cx + 2, ty), label, fill=FG, font=token_font)
                    row_right[row_idx] = cx + approx_w
                    break

        for seam_sec in seam_points:
            sx = time_to_x(seam_sec)
            draw_dashed_vline(draw, sx, filmstrip_y, wave_y + wave_h, SEAM_COLOR)
            draw.text((sx + 4, wave_y + 6), f"cut {seam_sec:.2f}s", fill=SEAM_COLOR, font=token_font)

        n_ticks = 6
        for idx in range(n_ticks + 1):
            frac = idx / n_ticks
            tick_sec = start + frac * (end - start)
            xi = strip_x0 + int(round(frac * strip_span))
            draw.line((xi, ruler_y, xi, ruler_y + 6), fill=DIM, width=1)
            draw.text((max(8, xi - 18), ruler_y + 8), f"{tick_sec:.2f}s", fill=DIM, font=label_font)

        legend_parts: list[str] = []
        if silences:
            legend_parts.append(f"blue shading = silence >= 400ms ({len(silences)} gap(s))")
        if seam_points:
            legend_parts.append(f"red dashed = seam ({len(seam_points)})")
        if legend_parts:
            draw.text((strip_x0, ruler_y + 28), "  |  ".join(legend_parts), fill=DIM, font=label_font)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_path, "PNG", optimize=True)
        return {
            "output": str(out_path.resolve()),
            "width": canvas_width,
            "height": canvas_height,
            "frames": len(thumbs),
            "tokens": len(tokens),
            "silences": len(silences),
            "seams": seam_points,
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path, help="Source or rendered video path")
    parser.add_argument("start_sec", type=float, help="Window start time in seconds")
    parser.add_argument("end_sec", type=float, help="Window end time in seconds")
    parser.add_argument("-o", "--output", type=Path, required=True, help="Output PNG path")
    parser.add_argument("--n-frames", type=int, default=10, help="Number of equidistant filmstrip frames")
    parser.add_argument(
        "--transcript",
        type=Path,
        default=None,
        help="Fish Audio STT JSON, captions.json, or word-timestamp JSON",
    )
    parser.add_argument(
        "--seam-sec",
        type=float,
        nargs="+",
        action="extend",
        default=[],
        help="Optional cut/seam timestamp(s) in seconds marked with red dashed lines",
    )
    parser.add_argument("--ffmpeg", type=str, default=None, help="Optional ffmpeg binary path")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    video = args.video.expanduser().resolve()
    if not video.is_file():
        print(f"error: video not found: {video}", file=sys.stderr)
        return 1
    if args.end_sec <= args.start_sec:
        print("error: end_sec must be greater than start_sec", file=sys.stderr)
        return 1
    transcript = args.transcript.expanduser().resolve() if args.transcript else None
    if transcript is not None and not transcript.is_file():
        print(f"error: transcript not found: {transcript}", file=sys.stderr)
        return 1
    out_path = args.output.expanduser().resolve()
    summary = render_timeline(
        video=video,
        start=args.start_sec,
        end=args.end_sec,
        out_path=out_path,
        n_frames=args.n_frames,
        transcript=transcript,
        seams=args.seam_sec,
        ffmpeg_bin=args.ffmpeg,
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
