#!/usr/bin/env python3
"""Reference-anchored talking-head cover workflow, bounded repair state machine, and multi-aspect preflight."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps


STATE_VERSION = 1
MANIFEST_VERSION = 1
DEFAULT_AUTHORIZED_BATCH = 3
CANDIDATE_FRACTIONS = (0.035, 0.10, 0.18, 0.27, 0.37, 0.48, 0.59, 0.70, 0.82, 0.93)
PNG_MAGIC_U32 = 0x89504E47
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

BACKGROUND_REGIMES = ("original_scene", "themed_window", "fixed_spotlight")
VALID_SIZES = ("auto", "1024x1024", "1536x1024", "1024x1536")
REVIEW_STATUSES = ("completed", "repair", "needs_input", "paused")
REQUIRED_CHECK_KEYS = ("text", "identity", "template", "composition", "safeZone")
REQUIRED_OBSERVATION_KEYS = ("full", "thumbnail", "reference", "centerSquareCrop")
ISSUE_SEVERITIES = ("critical", "major", "minor")
ISSUE_CATEGORIES = (
    "text",
    "identity",
    "layout",
    "composition",
    "safeZone",
    "safe_zone",
    "background",
    "quality",
    "technical",
    "template",
)

ASPECT_TARGET_SIZES: dict[str, tuple[int, int]] = {
    "3:4": (1080, 1440),
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "16:10": (1920, 1200),
    "1:1": (1080, 1080),
}

DEFAULT_FONTS = (
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
)

GENERATE_OPENAI_IMAGE_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "gpt-image-generation"
    / "scripts"
    / "generate_openai_image.py"
)


class CoverWorkflowError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class NonBillingValidationError(RuntimeError):
    """Raised by a generator runner when a request failed before any billable upstream call."""


RunnerCallable = Callable[[list[str], Path, dict[str, Any]], int]


def _now_ms() -> int:
    return int(time.time() * 1000)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _inside_root(root_real: Path, target_real: Path) -> bool:
    return target_real != root_real and target_real.is_relative_to(root_real)


def _atomic_write_json_fsync(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(str(temp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        view = memoryview(encoded)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        if temp_path.exists():
            temp_path.unlink()
        raise
    os.close(fd)
    os.replace(temp_path, path)
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def parse_png_ihdr(data: bytes) -> tuple[int, int, int, int]:
    """Verify PNG magic 0x89504e47 and IHDR chunk, returning (width, height, bit_depth, color_type)."""
    if len(data) < 26:
        raise CoverWorkflowError("COVER_INVALID_PNG", "file is shorter than a PNG IHDR header")
    magic = int.from_bytes(data[:4], "big")
    if magic != PNG_MAGIC_U32 or data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        raise CoverWorkflowError("COVER_INVALID_PNG", "missing PNG binary signature or IHDR chunk")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    bit_depth = data[24]
    color_type = data[25]
    if width <= 0 or height <= 0:
        raise CoverWorkflowError("COVER_INVALID_PNG", f"invalid PNG IHDR dimensions: {width}x{height}")
    return width, height, bit_depth, color_type


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in DEFAULT_FONTS:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _verify_png_file(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise CoverWorkflowError("COVER_INPUT_MISSING", f"{label} file does not exist: {path}")
    resolved = path.resolve(strict=True)
    raw = resolved.read_bytes()
    try:
        width, height, _, _ = parse_png_ihdr(raw)
    except CoverWorkflowError as exc:
        raise CoverWorkflowError(exc.code, f"{label} ({resolved}): {exc}") from exc
    return {
        "path": str(resolved),
        "sha256": _sha256_bytes(raw),
        "width": width,
        "height": height,
    }


def _build_contact_sheet(frames: list[dict[str, Any]], sheet_path: Path) -> None:
    cols = 5
    rows = math.ceil(len(frames) / cols)
    cell_w, cell_h = 320, 460
    pad = 24
    header_h = 68
    board_w = cols * cell_w + (cols + 1) * pad
    board_h = header_h + rows * cell_h + (rows + 1) * pad
    board = Image.new("RGB", (board_w, board_h), (20, 22, 28))
    draw = ImageDraw.Draw(board)
    title_font = _load_font(28)
    label_font = _load_font(22)

    draw.text(
        (pad, 20),
        "Clean Source A-Roll Candidates (Pick portraitIndex / sceneIndex)",
        font=title_font,
        fill=(240, 242, 246),
    )

    for idx, frame in enumerate(frames):
        col = idx % cols
        row = idx // cols
        x0 = pad + col * (cell_w + pad)
        y0 = header_h + pad + row * (cell_h + pad)
        draw.rounded_rectangle((x0, y0, x0 + cell_w, y0 + cell_h), radius=12, fill=(34, 38, 48))
        with Image.open(frame["path"]) as opened:
            thumb = ImageOps.contain(
                ImageOps.exif_transpose(opened).convert("RGB"),
                (cell_w - 16, cell_h - 62),
                method=Image.Resampling.LANCZOS,
            )
        tx = x0 + (cell_w - thumb.width) // 2
        ty = y0 + 8 + (cell_h - 62 - thumb.height) // 2
        board.paste(thumb, (tx, ty))
        caption = f"[{frame['index']}] {frame['seconds']:.2f}s ({int(round(frame['fraction'] * 100))}%)"
        draw.text((x0 + 12, y0 + cell_h - 42), caption, font=label_font, fill=(255, 218, 102))

    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    temp_sheet = sheet_path.with_name(f".{sheet_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        board.save(temp_sheet, format="JPEG", quality=90)
        os.replace(temp_sheet, sheet_path)
    finally:
        if temp_sheet.exists():
            temp_sheet.unlink()


def extract_candidates(
    *,
    source_video: Path,
    work_dir: Path,
    edited_video: Path | None = None,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> dict[str, Any]:
    source_expanded = source_video.expanduser()
    if not source_expanded.is_file():
        raise CoverWorkflowError("COVER_SOURCE_INVALID", f"source video does not exist: {source_expanded}")
    source_real = source_expanded.resolve(strict=True)
    source_sha256 = _sha256_file(source_real)

    if edited_video is not None:
        edited_expanded = edited_video.expanduser()
        if edited_expanded.resolve(strict=False) == source_real:
            raise CoverWorkflowError(
                "COVER_SOURCE_IS_EDITED",
                "source video path matches edited video; extract cover frames only from clean A-roll",
            )
        if edited_expanded.is_file():
            edited_real = edited_expanded.resolve(strict=True)
            if edited_real == source_real or _sha256_file(edited_real) == source_sha256:
                raise CoverWorkflowError(
                    "COVER_SOURCE_IS_EDITED",
                    "source video SHA-256 matches edited output; never extract cover frames from captioned output",
                )

    probe_proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(source_real),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if probe_proc.returncode != 0:
        raise CoverWorkflowError(
            "COVER_SOURCE_PROBE_FAILED",
            f"ffprobe failed on {source_real}: {probe_proc.stderr.strip()}",
        )
    try:
        probe_info = json.loads(probe_proc.stdout)
    except json.JSONDecodeError as exc:
        raise CoverWorkflowError("COVER_SOURCE_PROBE_FAILED", f"invalid ffprobe JSON: {exc}") from exc

    streams = probe_info.get("streams") if isinstance(probe_info.get("streams"), list) else []
    if any(stream.get("codec_type") == "subtitle" for stream in streams if isinstance(stream, dict)):
        raise CoverWorkflowError(
            "COVER_SOURCE_HAS_SUBTITLES",
            "source video contains a subtitle stream; cover frames must come from clean A-roll",
        )
    video_streams = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"]
    if not video_streams:
        raise CoverWorkflowError("COVER_SOURCE_INVALID", f"no video stream found in {source_real}")

    raw_duration = (
        probe_info.get("format", {}).get("duration")
        if isinstance(probe_info.get("format"), dict)
        else None
    ) or video_streams[0].get("duration")
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError) as exc:
        raise CoverWorkflowError("COVER_SOURCE_INVALID", "unable to determine source video duration") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise CoverWorkflowError("COVER_SOURCE_INVALID", f"non-positive source video duration: {duration}")

    work_root = work_dir.expanduser().resolve()
    assets_dir = work_root / "cover-assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    assets_real = assets_dir.resolve(strict=True)
    manifest_path = assets_real / "manifest.json"
    sheet_path = assets_real / "candidates-sheet.jpg"

    if manifest_path.is_file():
        try:
            cached = json.loads(manifest_path.read_text(encoding="utf-8"))
            cached_frames = cached.get("frames")
            if (
                cached.get("version") == MANIFEST_VERSION
                and cached.get("sourceSha256") == source_sha256
                and isinstance(cached_frames, list)
                and len(cached_frames) == len(CANDIDATE_FRACTIONS)
            ):
                all_intact = True
                for item in cached_frames:
                    fpath = Path(item["path"]).resolve(strict=True)
                    if not _inside_root(assets_real, fpath):
                        all_intact = False
                        break
                    fbytes = fpath.read_bytes()
                    parse_png_ihdr(fbytes)
                    if _sha256_bytes(fbytes) != item.get("sha256"):
                        all_intact = False
                        break
                if all_intact:
                    if not sheet_path.is_file():
                        _build_contact_sheet(cached_frames, sheet_path)
                    return {**cached, "cached": True, "manifestPath": str(manifest_path)}
        except (OSError, KeyError, ValueError, json.JSONDecodeError, CoverWorkflowError):
            pass

    frames: list[dict[str, Any]] = []
    for idx, fraction in enumerate(CANDIDATE_FRACTIONS):
        seconds = round(min(max(0.0, duration * fraction), max(0.0, duration - 0.001)), 3)
        frame_path = assets_real / f"frame-{idx + 1:02d}.png"
        ff_proc = subprocess.run(
            [
                ffmpeg_bin,
                "-v",
                "error",
                "-y",
                "-ss",
                f"{seconds:.3f}",
                "-i",
                str(source_real),
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-update",
                "1",
                str(frame_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if ff_proc.returncode != 0 or not frame_path.is_file():
            raise CoverWorkflowError(
                "COVER_FRAME_EXTRACT_FAILED",
                f"ffmpeg failed extracting candidate frame {idx} at {seconds:.3f}s: {ff_proc.stderr.strip()}",
            )
        raw_bytes = frame_path.read_bytes()
        width, height, _, _ = parse_png_ihdr(raw_bytes)
        frames.append(
            {
                "index": idx,
                "file": frame_path.name,
                "path": str(frame_path),
                "fraction": fraction,
                "seconds": seconds,
                "width": width,
                "height": height,
                "sha256": _sha256_bytes(raw_bytes),
            }
        )

    _build_contact_sheet(frames, sheet_path)
    manifest = {
        "version": MANIFEST_VERSION,
        "provenance": "clean_source_aroll",
        "sourcePath": str(source_real),
        "sourceSha256": source_sha256,
        "duration": duration,
        "contactSheet": str(sheet_path),
        "frames": frames,
        "createdAt": _now_ms(),
    }
    _atomic_write_json_fsync(manifest_path, manifest)
    return {**manifest, "cached": False, "manifestPath": str(manifest_path)}


def _state_path(work_dir: Path) -> Path:
    return work_dir.expanduser().resolve() / "cover-state.json"


def _verify_registered_candidate(work_root: Path, candidate: dict[str, Any]) -> Path:
    rel_file = candidate.get("file")
    if not isinstance(rel_file, str) or not rel_file:
        raise CoverWorkflowError("COVER_STATE_INVALID", "candidate entry missing canonical file path")
    candidate_path = (work_root / rel_file).resolve(strict=False)
    if not candidate_path.is_file():
        raise CoverWorkflowError(
            "COVER_CANDIDATE_MISSING",
            f"registered candidate file missing: {candidate_path}",
        )
    canonical = candidate_path.resolve(strict=True)
    if not _inside_root(work_root, canonical):
        raise CoverWorkflowError("COVER_CANDIDATE_OUTSIDE_WORKDIR", f"candidate escaped work-dir: {canonical}")
    raw = canonical.read_bytes()
    parse_png_ihdr(raw)
    if _sha256_bytes(raw) != candidate.get("sha256"):
        raise CoverWorkflowError(
            "COVER_REVIEW_BINDING",
            f"registered candidate {candidate.get('id')} was modified on disk; keep candidates immutable",
        )
    return canonical


def load_state(work_dir: Path) -> dict[str, Any]:
    state_file = _state_path(work_dir)
    if not state_file.is_file():
        raise CoverWorkflowError(
            "COVER_STATE_MISSING",
            f"cover-state.json not found in {work_dir}; run init first",
        )
    work_root = state_file.parent.resolve(strict=True)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    if (
        not isinstance(state, dict)
        or state.get("version") != STATE_VERSION
        or not isinstance(state.get("attempts"), list)
        or not isinstance(state.get("candidates"), list)
        or not isinstance(state.get("authorized"), int)
    ):
        raise CoverWorkflowError("COVER_STATE_INVALID", f"corrupted or incompatible state file: {state_file}")
    for candidate in state["candidates"]:
        _verify_registered_candidate(work_root, candidate)
    return state


def save_state(work_dir: Path, state: dict[str, Any]) -> None:
    state["updatedAt"] = _now_ms()
    _atomic_write_json_fsync(_state_path(work_dir), state)


def init_workflow(
    *,
    work_dir: Path,
    title: str,
    background_regime: str,
    portrait: Path | None = None,
    scene: Path | None = None,
    reference_template: Path | None = None,
    portrait_index: int | None = None,
    scene_index: int | None = None,
    aspect: str = "3:4",
    overwrite: bool = False,
) -> dict[str, Any]:
    clean_title = title.strip()
    if not clean_title:
        raise CoverWorkflowError("COVER_INIT_INVALID", "--title must not be empty")
    if background_regime not in BACKGROUND_REGIMES:
        raise CoverWorkflowError(
            "COVER_INIT_INVALID",
            f"--background-regime must be one of {BACKGROUND_REGIMES}, got {background_regime!r}",
        )
    if aspect not in ASPECT_TARGET_SIZES:
        raise CoverWorkflowError(
            "COVER_INIT_INVALID",
            f"--aspect must be one of {tuple(ASPECT_TARGET_SIZES)}, got {aspect!r}",
        )

    work_root = work_dir.expanduser().resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    state_file = _state_path(work_root)
    if state_file.is_file() and not overwrite:
        existing = json.loads(state_file.read_text(encoding="utf-8"))
        if existing.get("attempts"):
            raise CoverWorkflowError(
                "COVER_STATE_EXISTS",
                "cover-state.json already has recorded generation attempts; pass --overwrite only to reset intentionally",
            )

    manifest_path = work_root / "cover-assets" / "manifest.json"
    manifest_frames: list[dict[str, Any]] = []
    if manifest_path.is_file():
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(manifest_data.get("frames"), list):
            manifest_frames = manifest_data["frames"]

    if portrait is None and portrait_index is not None:
        if not (0 <= portrait_index < len(manifest_frames)):
            raise CoverWorkflowError("COVER_INIT_INVALID", f"portraitIndex {portrait_index} out of range")
        portrait = Path(manifest_frames[portrait_index]["path"])
    if scene is None and scene_index is not None:
        if not (0 <= scene_index < len(manifest_frames)):
            raise CoverWorkflowError("COVER_INIT_INVALID", f"sceneIndex {scene_index} out of range")
        scene = Path(manifest_frames[scene_index]["path"])

    inputs = {
        "portrait": _verify_png_file(portrait.expanduser(), "portrait") if portrait else None,
        "scene": _verify_png_file(scene.expanduser(), "scene") if scene else None,
        "referenceTemplate": (
            _verify_png_file(reference_template.expanduser(), "referenceTemplate")
            if reference_template
            else None
        ),
    }

    now = _now_ms()
    state: dict[str, Any] = {
        "version": STATE_VERSION,
        "workDir": str(work_root),
        "title": clean_title,
        "backgroundRegime": background_regime,
        "aspect": aspect,
        "inputs": inputs,
        "strategy": "",
        "authorized": DEFAULT_AUTHORIZED_BATCH,
        "attempts": [],
        "candidates": [],
        "history": [{"kind": "initialized", "at": now}],
        "bestId": None,
        "stagnant": 0,
        "stopReason": None,
        "status": "ready",
        "createdAt": now,
        "updatedAt": now,
    }
    save_state(work_root, state)
    return state


def _ordered_edit_images(state: dict[str, Any], work_root: Path) -> list[tuple[str, str]]:
    ordered: list[tuple[str, str]] = []
    inputs = state.get("inputs") or {}
    for role in ("portrait", "scene", "referenceTemplate"):
        entry = inputs.get(role)
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            ordered.append((role, entry["path"]))

    best_id = state.get("bestId")
    if best_id:
        best_cand = next((c for c in state["candidates"] if c["id"] == best_id), None)
        if best_cand and best_cand.get("review") and len(ordered) < 5:
            best_path = str((work_root / best_cand["file"]).resolve())
            ordered.append(("bestCandidateToRepair", best_path))
    return ordered


def build_prompt(state: dict[str, Any], *, extra_notes: str = "") -> str:
    work_root = Path(state["workDir"]).resolve()
    role_images = _ordered_edit_images(state, work_root)
    regime = state["backgroundRegime"]
    aspect = state.get("aspect", "3:4")
    locked_title = state["title"]

    regime_rules = {
        "original_scene": (
            "ORIGINAL SCENE CONSOLIDATION (Templates 1-2 regime): Preserve the real A-roll environment and natural "
            "speaker setting from the source frame. Do NOT swap locations, invent a studio, or add stock collages. "
            "Only clean competing clutter, locally darken, or gently soften behind the title and speaker face."
        ),
        "themed_window": (
            "THEMED BACKGROUND / WINDOW DESIGN (Templates 3-9, 11-12 regime): Reserve quiet zones for the main title "
            "and speaker face first, then place one clear thematic focal subject in the background/window zone. "
            "Avoid dense window grids, signage, glare, lines cutting through the head, or fabricated company plaques/data."
        ),
        "fixed_spotlight": (
            "FIXED SPOTLIGHT DESIGN (Template 10 regime): Use a clean dark backdrop with soft warm spotlight / fixed "
            "graphic backdrop only. Do NOT insert source video backgrounds, cityscapes, or stock photo collages."
        ),
    }[regime]

    lines: list[str] = [
        f"Create a {aspect} talking-head video cover via reference-anchored ImageGen.",
        "",
        "[REFERENCE INPUT BINDING]",
    ]
    if role_images:
        for idx, (role, path_str) in enumerate(role_images, start=1):
            lines.append(f"- Image {idx} ({role}): {Path(path_str).name}")
    else:
        lines.append("- No reference images supplied; synthesize clean composition directly.")

    lines.extend(
        [
            "",
            "[FIXED TEMPLATE STRUCTURE]",
            "- Follow the reference template's layout grid, typography weight/slant/stroke/shadow, color contrast, and margin proportions.",
            "- NEVER copy the reference template's person identity, original sample title text, logos, or watermarks.",
            "",
            "[VARIABLE CONTENT: SPEAKER IDENTITY & VERBATIM LOCKED TITLE]",
            "- Speaker Identity: Match the exact face, gaze, expression, hairstyle, glasses, and clothing from the clean A-roll portrait frame.",
            f'- Verbatim Locked Title: Render the exact Chinese title "{locked_title}" character-for-character (`|` marks line break if present, do not draw literal `|`). Do not paraphrase, abbreviate, or invent extra slogans/numbers.',
            "",
            f"[BACKGROUND REGIME: {regime}]",
            f"- {regime_rules}",
            "",
            "[SAFE-ZONE & MULTI-ASPECT COMPOSITION]",
            f"- Primary canvas aspect: {aspect}. Keep both the speaker's face and the entire locked title inside the central 1:1 square crop safe zone (middle 75% vertical band on 3:4) and clear of top/bottom platform UI bars so mobile feed thumbnails read in under 1 second.",
        ]
    )

    best_id = state.get("bestId")
    best_cand = next((c for c in state["candidates"] if c["id"] == best_id), None) if best_id else None
    best_review = best_cand.get("review") if best_cand else None
    strategy = str(state.get("strategy") or "").strip()
    notes = extra_notes.strip()

    if best_review or strategy or notes:
        lines.extend(["", "[BOUNDED REPAIR DIRECTIVES]"])
        if best_review:
            preserve = best_review.get("preserve") or []
            if preserve:
                lines.append("- Preserve unchanged: " + "; ".join(str(x) for x in preserve))
            for issue in best_review.get("issues") or []:
                lines.append(
                    f"- Fix [{issue['severity']}/{issue['category']}] {issue['key']} @ {issue['target']}: "
                    f"{issue['fix']} (reason: {issue['reason']})"
                )
        if strategy:
            lines.append(f"- Active repair strategy: {strategy}")
        if notes:
            lines.append(f"- Additional notes: {notes}")

    return "\n".join(lines) + "\n"


def _parse_size_dims(size: str) -> tuple[int, int]:
    if size == "auto":
        return (1080, 1440)
    w_str, h_str = size.split("x", 1)
    return int(w_str), int(h_str)


def _render_dry_run_png(state: dict[str, Any], output_path: Path, size: str) -> None:
    width, height = _parse_size_dims(size)
    canvas = Image.new("RGB", (width, height), (28, 34, 46))
    portrait_info = (state.get("inputs") or {}).get("portrait")
    if isinstance(portrait_info, dict) and Path(portrait_info["path"]).is_file():
        with Image.open(portrait_info["path"]) as opened:
            fitted = ImageOps.fit(
                ImageOps.exif_transpose(opened).convert("RGB"),
                (width, height),
                method=Image.Resampling.LANCZOS,
            )
            canvas = Image.blend(canvas, fitted, 0.72)

    draw = ImageDraw.Draw(canvas)
    font = _load_font(max(36, width // 14))
    title_lines = [part.strip() for part in state["title"].split("|") if part.strip()]
    y = int(height * 0.34)
    for line in title_lines:
        draw.text((int(width * 0.08), y), line, font=font, fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0))
        y += int(font.size * 1.25) if hasattr(font, "size") else 48
    tag_font = _load_font(22)
    draw.text((24, 24), f"DRY-RUN #{len(state['attempts'])}", font=tag_font, fill=(255, 215, 90))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG")


def _register_candidate_bytes(
    work_root: Path,
    state: dict[str, Any],
    *,
    attempt_id: str,
    native_path: Path,
) -> dict[str, Any]:
    raw_bytes = native_path.read_bytes()
    width, height, _, _ = parse_png_ihdr(raw_bytes)
    sha256 = _sha256_bytes(raw_bytes)

    existing = next((c for c in state["candidates"] if c["sha256"] == sha256), None)
    if existing is not None:
        return existing

    cand_id = f"cand-{len(state['candidates']) + 1:02d}-{uuid.uuid4().hex[:8]}"
    rel_file = f"candidates/{cand_id}.png"
    canonical_path = work_root / rel_file
    canonical_path.parent.mkdir(parents=True, exist_ok=True)
    with canonical_path.open("xb") as handle:
        handle.write(raw_bytes)
        handle.flush()
        os.fsync(handle.fileno())

    candidate = {
        "id": cand_id,
        "file": rel_file,
        "sha256": sha256,
        "width": width,
        "height": height,
        "attemptId": attempt_id,
        "nativePath": str(native_path.resolve()),
        "createdAt": _now_ms(),
        "review": None,
    }
    state["candidates"].append(candidate)
    if state.get("bestId") is None:
        state["bestId"] = cand_id
    return candidate


def _uncertain_attempts(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [a for a in state["attempts"] if a.get("status") == "started_uncertain"]


def generate_cover(
    *,
    work_dir: Path,
    prompt: str | None = None,
    size: str = "1024x1536",
    model: str = "gpt-image-2",
    dry_run: bool = False,
    timeout: float = 300.0,
    runner: RunnerCallable | None = None,
) -> dict[str, Any]:
    if size not in VALID_SIZES:
        raise CoverWorkflowError("COVER_INVALID_SIZE", f"--size must be one of {VALID_SIZES}, got {size!r}")

    work_root = work_dir.expanduser().resolve()
    state = load_state(work_root)

    if _uncertain_attempts(state):
        raise CoverWorkflowError(
            "COVER_UNCERTAIN_ATTEMPT",
            "a prior ImageGen attempt is started_uncertain; run resolve-uncertain before retrying",
        )
    if state.get("status") == "paused_no_progress" or state.get("stopReason") == "no_progress":
        raise CoverWorkflowError(
            "COVER_NO_PROGRESS_PAUSED",
            "cover repair is paused after 2 non-improving turns (no_progress); run revise-strategy --strategy ... first",
        )
    if len(state["attempts"]) >= state["authorized"]:
        state["status"] = "awaiting_authorization"
        state["stopReason"] = "quota_exceeded"
        save_state(work_root, state)
        raise CoverWorkflowError(
            "COVER_QUOTA_EXCEEDED",
            f"used {len(state['attempts'])}/{state['authorized']} authorized ImageGen calls; run grant-batch --authorize-additional",
        )

    role_images = _ordered_edit_images(state, work_root)
    image_paths: list[str] = []
    for role, img_path_str in role_images:
        img_path = Path(img_path_str)
        if not img_path.is_file():
            raise CoverWorkflowError("COVER_INPUT_MISSING", f"input image for {role} missing: {img_path}")
        image_paths.append(str(img_path.resolve(strict=True)))

    if not dry_run and runner is None and not GENERATE_OPENAI_IMAGE_SCRIPT.is_file():
        raise CoverWorkflowError(
            "COVER_GENERATOR_MISSING",
            f"generate_openai_image.py not found at {GENERATE_OPENAI_IMAGE_SCRIPT}",
        )

    final_prompt = prompt if (prompt is not None and prompt.strip()) else build_prompt(state)
    attempt_id = f"attempt-{len(state['attempts']) + 1:02d}-{uuid.uuid4().hex[:8]}"
    native_dir = work_root / "native-generations"
    native_dir.mkdir(parents=True, exist_ok=True)
    native_output = native_dir / f"{attempt_id}.png"

    cmd = [
        sys.executable,
        str(GENERATE_OPENAI_IMAGE_SCRIPT),
        "--model",
        model,
        "--size",
        size,
        "--prompt",
        final_prompt,
        "--output",
        str(native_output),
        "--overwrite",
    ]
    for img_path in image_paths:
        cmd.extend(["--image", img_path])

    attempt: dict[str, Any] = {
        "id": attempt_id,
        "status": "started_uncertain",
        "model": model,
        "size": size,
        "dryRun": bool(dry_run),
        "images": image_paths,
        "prompt": final_prompt,
        "outputPath": str(native_output),
        "startedAt": _now_ms(),
    }
    state["attempts"].append(attempt)
    state["status"] = "generating"
    save_state(work_root, state)

    try:
        if runner is not None:
            rc = runner(cmd, native_output, attempt)
            stdout_text = ""
            stderr_text = ""
        elif dry_run:
            _render_dry_run_png(state, native_output, size)
            rc = 0
            stdout_text = "DRY_RUN OK"
            stderr_text = ""
        else:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            rc = proc.returncode
            stdout_text = proc.stdout or ""
            stderr_text = proc.stderr or ""
    except NonBillingValidationError as exc:
        attempt["status"] = "failed"
        attempt["error"] = str(exc)
        attempt["endedAt"] = _now_ms()
        state["status"] = "ready"
        save_state(work_root, state)
        raise CoverWorkflowError("COVER_GENERATION_FAILED", str(exc)) from exc
    except Exception as exc:
        attempt["status"] = "started_uncertain"
        attempt["error"] = f"{type(exc).__name__}: {exc}"
        state["status"] = "uncertain"
        state["stopReason"] = "uncertain_attempt"
        save_state(work_root, state)
        raise CoverWorkflowError(
            "COVER_UNCERTAIN_ATTEMPT",
            f"generator interrupted while attempt {attempt_id} was in flight ({type(exc).__name__}: {exc}); "
            "run resolve-uncertain before retrying",
        ) from exc

    if rc != 0:
        combined = f"{stdout_text}\n{stderr_text}".strip()
        post_sent = "POST " in stdout_text
        explicit_non_billing = (not post_sent) or ("status=400" in stdout_text) or ("status=401" in stdout_text) or ("status=403" in stdout_text)
        if explicit_non_billing and runner is None:
            attempt["status"] = "failed"
            attempt["error"] = combined[:500]
            attempt["endedAt"] = _now_ms()
            state["status"] = "ready"
            save_state(work_root, state)
            raise CoverWorkflowError("COVER_GENERATION_FAILED", f"ImageGen validation failed: {combined[:300]}")
        attempt["status"] = "started_uncertain"
        attempt["error"] = f"returncode={rc} {combined[:300]}".strip()
        state["status"] = "uncertain"
        state["stopReason"] = "uncertain_attempt"
        save_state(work_root, state)
        raise CoverWorkflowError(
            "COVER_UNCERTAIN_ATTEMPT",
            f"ImageGen exited with code {rc}; outcome uncertain until resolve-uncertain runs",
        )

    if not native_output.is_file():
        attempt["status"] = "failed"
        attempt["error"] = "generator exited 0 without writing output PNG"
        attempt["endedAt"] = _now_ms()
        state["status"] = "ready"
        save_state(work_root, state)
        raise CoverWorkflowError("COVER_GENERATION_FAILED", "generator did not write output image")

    try:
        candidate = _register_candidate_bytes(
            work_root,
            state,
            attempt_id=attempt_id,
            native_path=native_output,
        )
    except CoverWorkflowError as exc:
        attempt["status"] = "failed"
        attempt["error"] = str(exc)
        attempt["endedAt"] = _now_ms()
        state["status"] = "ready"
        save_state(work_root, state)
        raise

    attempt["status"] = "completed"
    attempt["candidateId"] = candidate["id"]
    attempt["endedAt"] = _now_ms()
    state["status"] = "awaiting_review"
    state["stopReason"] = None
    save_state(work_root, state)
    return {
        "attempt": attempt,
        "candidate": candidate,
        "usedAttempts": len(state["attempts"]),
        "authorized": state["authorized"],
        "bestId": state["bestId"],
    }


def resolve_uncertain(
    *,
    work_dir: Path,
    outcome: str,
    attempt_id: str | None = None,
    recovered_image: Path | None = None,
    reason: str = "",
) -> dict[str, Any]:
    if outcome not in ("recovered", "failed"):
        raise CoverWorkflowError("COVER_RESOLVE_INVALID", "--outcome must be 'recovered' or 'failed'")
    work_root = work_dir.expanduser().resolve()
    state = load_state(work_root)
    uncertain = _uncertain_attempts(state)
    if not uncertain:
        raise CoverWorkflowError("COVER_RESOLVE_INVALID", "no started_uncertain attempts to resolve")

    if attempt_id:
        target = next((a for a in uncertain if a["id"] == attempt_id), None)
        if target is None:
            raise CoverWorkflowError("COVER_RESOLVE_INVALID", f"attempt {attempt_id!r} is not started_uncertain")
    elif len(uncertain) == 1:
        target = uncertain[0]
    else:
        raise CoverWorkflowError("COVER_RESOLVE_INVALID", "multiple uncertain attempts exist; specify --attempt-id")

    candidate = None
    if outcome == "recovered":
        source_img = (
            recovered_image.expanduser().resolve()
            if recovered_image is not None
            else Path(target["outputPath"]).resolve()
        )
        if not source_img.is_file():
            raise CoverWorkflowError("COVER_RESOLVE_INVALID", f"recovered image does not exist: {source_img}")
        candidate = _register_candidate_bytes(
            work_root,
            state,
            attempt_id=target["id"],
            native_path=source_img,
        )
        target["status"] = "completed"
        target["candidateId"] = candidate["id"]
    else:
        target["status"] = "failed"

    target["resolvedOutcome"] = outcome
    target["resolvedReason"] = reason.strip()
    target["endedAt"] = _now_ms()
    state["history"].append(
        {
            "kind": "uncertain_resolved",
            "attemptId": target["id"],
            "outcome": outcome,
            "reason": reason.strip(),
            "at": _now_ms(),
        }
    )
    if not _uncertain_attempts(state):
        state["stopReason"] = None
        state["status"] = "awaiting_review" if outcome == "recovered" else "ready"
    save_state(work_root, state)
    return {"attempt": target, "candidate": candidate, "status": state["status"]}


def grant_batch(*, work_dir: Path, authorize_additional: bool) -> dict[str, Any]:
    if not authorize_additional:
        raise CoverWorkflowError(
            "COVER_AUTH_REQUIRED",
            "grant-batch requires explicit --authorize-additional flag",
        )
    work_root = work_dir.expanduser().resolve()
    state = load_state(work_root)
    if _uncertain_attempts(state):
        raise CoverWorkflowError(
            "COVER_UNCERTAIN_ATTEMPT",
            "cannot grant additional batch while an attempt is started_uncertain; run resolve-uncertain first",
        )
    state["authorized"] += DEFAULT_AUTHORIZED_BATCH
    state["stagnant"] = 0
    if state.get("stopReason") == "quota_exceeded":
        state["stopReason"] = None
    if state.get("status") == "awaiting_authorization":
        state["status"] = "ready"
    state["history"].append(
        {
            "kind": "grant_batch",
            "added": DEFAULT_AUTHORIZED_BATCH,
            "authorized": state["authorized"],
            "at": _now_ms(),
        }
    )
    save_state(work_root, state)
    return {
        "authorized": state["authorized"],
        "used": len(state["attempts"]),
        "remaining": max(0, state["authorized"] - len(state["attempts"])),
        "stagnant": state["stagnant"],
        "status": state["status"],
    }


def revise_strategy(*, work_dir: Path, strategy: str) -> dict[str, Any]:
    clean = strategy.strip()
    if not clean:
        raise CoverWorkflowError("COVER_STRATEGY_EMPTY", "--strategy must be a non-empty string")
    work_root = work_dir.expanduser().resolve()
    state = load_state(work_root)
    if _uncertain_attempts(state):
        raise CoverWorkflowError(
            "COVER_UNCERTAIN_ATTEMPT",
            "cannot revise strategy while an attempt is started_uncertain; run resolve-uncertain first",
        )
    state["strategy"] = clean
    state["stagnant"] = 0
    if state.get("stopReason") == "no_progress":
        state["stopReason"] = None
    if state.get("status") == "paused_no_progress":
        state["status"] = "ready"
    state["history"].append({"kind": "strategy_revised", "strategy": clean, "at": _now_ms()})
    save_state(work_root, state)
    return {"strategy": clean, "stagnant": state["stagnant"], "status": state["status"]}


def severity_vector(issues: list[dict[str, Any]]) -> tuple[int, int, int]:
    return (
        sum(1 for item in issues if item["severity"] == "critical"),
        sum(1 for item in issues if item["severity"] == "major"),
        sum(1 for item in issues if item["severity"] == "minor"),
    )


def validate_review_report(report: Any) -> None:
    if not isinstance(report, dict):
        raise CoverWorkflowError("COVER_REVIEW_SCHEMA", "review report must be a JSON object")
    status = report.get("status")
    if status not in REVIEW_STATUSES:
        raise CoverWorkflowError(
            "COVER_REVIEW_SCHEMA",
            f"review status must be one of {REVIEW_STATUSES}, got {status!r}",
        )
    reviewed_image = report.get("reviewedImage")
    if not isinstance(reviewed_image, str) or not reviewed_image.strip():
        raise CoverWorkflowError("COVER_REVIEW_SCHEMA", "reviewedImage must be a non-empty file path string")

    checks = report.get("checks")
    if not isinstance(checks, dict) or any(not isinstance(checks.get(k), bool) for k in REQUIRED_CHECK_KEYS):
        raise CoverWorkflowError(
            "COVER_REVIEW_SCHEMA",
            f"checks must provide boolean values for {REQUIRED_CHECK_KEYS}",
        )

    observations = report.get("observations")
    if not isinstance(observations, dict) or any(
        not isinstance(observations.get(k), str) or not observations[k].strip()
        for k in REQUIRED_OBSERVATION_KEYS
    ):
        raise CoverWorkflowError(
            "COVER_REVIEW_SCHEMA",
            f"observations must provide non-empty strings for {REQUIRED_OBSERVATION_KEYS}",
        )

    issues = report.get("issues")
    if not isinstance(issues, list):
        raise CoverWorkflowError("COVER_REVIEW_SCHEMA", "issues must be a list")

    for idx, issue in enumerate(issues):
        if not isinstance(issue, dict):
            raise CoverWorkflowError("COVER_REVIEW_SCHEMA", f"issues[{idx}] must be an object")
        for req_str in ("key", "category", "severity", "target", "reason", "fix"):
            if not isinstance(issue.get(req_str), str) or not issue[req_str].strip():
                raise CoverWorkflowError(
                    "COVER_REVIEW_SCHEMA",
                    f"issues[{idx}].{req_str} must be a non-empty string",
                )
        if issue["severity"] not in ISSUE_SEVERITIES:
            raise CoverWorkflowError(
                "COVER_REVIEW_SCHEMA",
                f"issues[{idx}].severity must be one of {ISSUE_SEVERITIES}",
            )
        if issue["category"] not in ISSUE_CATEGORIES:
            raise CoverWorkflowError(
                "COVER_REVIEW_SCHEMA",
                f"issues[{idx}].category must be one of {ISSUE_CATEGORIES}",
            )

    if status == "completed":
        if issues or any(checks[k] is not True for k in REQUIRED_CHECK_KEYS):
            raise CoverWorkflowError(
                "COVER_REVIEW_SCHEMA",
                "completed review requires zero issues and all checks == true",
            )
    if status == "repair" and not issues:
        raise CoverWorkflowError("COVER_REVIEW_SCHEMA", "repair status requires at least one issue")


def _resolve_reviewed_candidate(
    work_root: Path,
    state: dict[str, Any],
    report: dict[str, Any],
) -> tuple[dict[str, Any], Path, Path, str]:
    raw_ref = report["reviewedImage"].strip()
    submitted_candidate = Path(raw_ref).expanduser()
    if not submitted_candidate.is_absolute():
        submitted_candidate = work_root / submitted_candidate
    if not submitted_candidate.is_file():
        raise CoverWorkflowError(
            "COVER_REVIEW_BINDING",
            f"reviewedImage does not exist: {submitted_candidate}",
        )
    submitted_real = submitted_candidate.resolve(strict=True)

    inputs = state.get("inputs") or {}
    for role, info in inputs.items():
        if isinstance(info, dict) and isinstance(info.get("path"), str):
            try:
                if Path(info["path"]).resolve(strict=True) == submitted_real:
                    raise CoverWorkflowError(
                        "COVER_REVIEW_BINDING",
                        f"reviewedImage points to input {role}, not a generated candidate",
                    )
            except OSError:
                pass

    native_matches: list[dict[str, Any]] = []
    for cand in state["candidates"]:
        native_str = cand.get("nativePath")
        if isinstance(native_str, str):
            try:
                if Path(native_str).resolve(strict=True) == submitted_real:
                    native_matches.append(cand)
            except OSError:
                pass

    if not _inside_root(work_root, submitted_real) and not native_matches:
        raise CoverWorkflowError(
            "COVER_REVIEW_BINDING",
            "reviewedImage is outside work-dir and is not a registered native output",
        )

    submitted_bytes = submitted_real.read_bytes()
    parse_png_ihdr(submitted_bytes)
    actual_sha256 = _sha256_bytes(submitted_bytes)

    matching = [
        cand
        for cand in state["candidates"]
        if cand["sha256"] == actual_sha256
        and (not report.get("candidateId") or report["candidateId"] == cand["id"])
    ]
    if not matching:
        raise CoverWorkflowError(
            "COVER_REVIEW_BINDING",
            "reviewedImage SHA-256 does not match any registered candidate; "
            "thumbnails, reference templates, and PIL-modified copies cannot bind",
        )
    if report.get("candidateSha256") and str(report["candidateSha256"]).lower() != actual_sha256:
        raise CoverWorkflowError(
            "COVER_REVIEW_BINDING",
            "report candidateSha256 does not match reviewedImage file bytes",
        )

    chosen = next((c for c in matching if c in native_matches), matching[0])
    canonical = _verify_registered_candidate(work_root, chosen)
    return chosen, canonical, submitted_real, actual_sha256


def review_candidate(*, work_dir: Path, review_report: dict[str, Any]) -> dict[str, Any]:
    validate_review_report(review_report)
    work_root = work_dir.expanduser().resolve()
    state = load_state(work_root)
    candidate, canonical_path, submitted_path, sha256 = _resolve_reviewed_candidate(
        work_root, state, review_report
    )

    new_vec = severity_vector(review_report["issues"])
    review_record = {
        "status": review_report["status"],
        "candidateId": candidate["id"],
        "candidateSha256": sha256,
        "reviewedImage": str(canonical_path),
        "submittedImage": str(submitted_path),
        "checks": {k: bool(review_report["checks"][k]) for k in REQUIRED_CHECK_KEYS},
        "observations": {k: review_report["observations"][k].strip() for k in REQUIRED_OBSERVATION_KEYS},
        "issues": review_report["issues"],
        "severityVector": list(new_vec),
        "preserve": list(review_report.get("preserve") or []),
        "nextAction": str(review_report.get("nextAction") or "").strip(),
        "at": _now_ms(),
    }

    previous_best_id = state.get("bestId")
    best_cand = (
        next((c for c in state["candidates"] if c["id"] == previous_best_id), None)
        if previous_best_id
        else None
    )
    old_best_review = best_cand.get("review") if best_cand else None
    old_best_vec = (
        tuple(old_best_review["severityVector"])
        if isinstance(old_best_review, dict) and "severityVector" in old_best_review
        else None
    )

    candidate["review"] = review_record
    rolled_back = False

    if old_best_vec is None:
        state["bestId"] = candidate["id"]
        state["stagnant"] = 0
    elif new_vec < old_best_vec:
        state["bestId"] = candidate["id"]
        state["stagnant"] = 0
    else:
        if candidate["id"] != previous_best_id:
            state["bestId"] = previous_best_id
            rolled_back = new_vec > old_best_vec
        else:
            reviewed_others = [
                c for c in state["candidates"] if c["id"] != candidate["id"] and isinstance(c.get("review"), dict)
            ]
            if reviewed_others:
                best_other = min(reviewed_others, key=lambda c: tuple(c["review"]["severityVector"]))
                if tuple(best_other["review"]["severityVector"]) < new_vec:
                    state["bestId"] = best_other["id"]
                    rolled_back = True
        state["stagnant"] = int(state.get("stagnant", 0)) + 1

    if review_report["status"] == "completed":
        state["bestId"] = candidate["id"]
        state["stagnant"] = 0
        state["stopReason"] = None
        state["status"] = "completed"
        final_copy = work_root / "cover-final.png"
        temp_final = final_copy.with_name(f".{final_copy.name}.{uuid.uuid4().hex}.tmp")
        temp_final.write_bytes(canonical_path.read_bytes())
        os.replace(temp_final, final_copy)
        state["finalPath"] = str(final_copy)
    elif state["stagnant"] >= 2:
        state["status"] = "paused_no_progress"
        state["stopReason"] = "no_progress"
    elif review_report["status"] in ("needs_input", "paused"):
        state["status"] = review_report["status"]
        state["stopReason"] = review_report["status"]
    else:
        state["status"] = "ready"

    state["history"].append(
        {
            "kind": "review",
            "candidateId": candidate["id"],
            "severityVector": list(new_vec),
            "previousBestId": previous_best_id,
            "bestId": state["bestId"],
            "rolledBack": rolled_back,
            "stagnant": state["stagnant"],
            "status": state["status"],
            "at": _now_ms(),
        }
    )
    save_state(work_root, state)
    return {
        "candidateId": candidate["id"],
        "severityVector": list(new_vec),
        "bestId": state["bestId"],
        "rolledBack": rolled_back,
        "stagnant": state["stagnant"],
        "status": state["status"],
        "stopReason": state.get("stopReason"),
    }


MAX_TITLE_LINE_GAP_PX = 32
SQUARE_BLEED_PX = 24


def _detect_title_box_on_3x4(master_rgb: Image.Image) -> tuple[tuple[int, int, int, int], str]:
    arr = np.asarray(master_rgb, dtype=np.float32)
    lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    gx = np.abs(lum[:, 1:] - lum[:, :-1])
    gy = np.abs(lum[1:, :] - lum[:-1, :])
    grad = gx[:-1, :] + gy[:, :-1]

    h, w = grad.shape
    x_pad = int(w * 0.05)
    core = grad[:, x_pad : w - x_pad]
    p998 = float(np.percentile(core, 99.8))
    median = float(np.median(core))
    if p998 - median < 35.0:
        return (84, 360, 912, 360), "default_safe_zone"

    p99 = float(np.percentile(core, 99.0))
    threshold = max(75.0, p99 * 0.65, p998 * 0.45)
    strong = core > threshold
    row_hits = strong.sum(axis=1)
    active_rows = np.flatnonzero(row_hits >= max(12, int(core.shape[1] * 0.018)))
    if active_rows.size < 8:
        return (84, 360, 912, 360), "default_safe_zone"

    splits = np.where(np.diff(active_rows) > MAX_TITLE_LINE_GAP_PX)[0] + 1
    clusters = np.split(active_rows, splits)
    best_cluster = max(
        clusters,
        key=lambda r: float(strong[r[0] : r[-1] + 1].sum()),
    )
    y0 = max(0, int(best_cluster[0]) - 8)
    y1 = min(h, int(best_cluster[-1]) + 8)
    col_hits = strong[y0:y1, :].sum(axis=0)
    active_cols = np.flatnonzero(col_hits >= 2)
    if active_cols.size < 12:
        return (84, 360, 912, 360), "default_safe_zone"
    x0 = max(0, x_pad + int(active_cols[0]) - 8)
    x1 = min(w, x_pad + int(active_cols[-1]) + 8)
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0)), "detected"


def _parse_box_arg(raw_box: str, src_w: int, src_h: int) -> tuple[float, float, float, float]:
    parts = [float(p.strip()) for p in raw_box.split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise CoverWorkflowError("COVER_PREFLIGHT_INVALID", "--title-box requires x,y,w,h with positive w,h")
    x, y, w, h = parts
    if max(parts) <= 1.0:
        return (x * src_w, y * src_h, w * src_w, h * src_h)
    return (x, y, w, h)


def _map_box_after_fit(
    box: tuple[float, float, float, float],
    src_size: tuple[int, int],
    dst_size: tuple[int, int],
) -> tuple[int, int, int, int]:
    src_w, src_h = src_size
    dst_w, dst_h = dst_size
    scale = max(dst_w / src_w, dst_h / src_h)
    scaled_w = src_w * scale
    scaled_h = src_h * scale
    crop_x = (scaled_w - dst_w) / 2.0
    crop_y = (scaled_h - dst_h) / 2.0
    x = int(round(box[0] * scale - crop_x))
    y = int(round(box[1] * scale - crop_y))
    w = max(1, int(round(box[2] * scale)))
    h = max(1, int(round(box[3] * scale)))
    return (x, y, w, h)


def _render_adapted_canvas(source_rgb: Image.Image, target_size: tuple[int, int]) -> Image.Image:
    dst_w, dst_h = target_size
    src_ratio = source_rgb.width / source_rgb.height
    dst_ratio = dst_w / dst_h
    if abs(src_ratio - dst_ratio) <= 0.14:
        return ImageOps.fit(source_rgb, target_size, method=Image.Resampling.LANCZOS)

    backdrop = ImageOps.fit(source_rgb, target_size, method=Image.Resampling.BILINEAR)
    backdrop = backdrop.filter(ImageFilter.GaussianBlur(radius=28))
    arr = (np.asarray(backdrop, dtype=np.float32) * 0.42).clip(0, 255).astype(np.uint8)
    canvas = Image.fromarray(arr, mode="RGB")
    foreground = ImageOps.contain(source_rgb, target_size, method=Image.Resampling.LANCZOS)
    ox = (dst_w - foreground.width) // 2
    oy = (dst_h - foreground.height) // 2
    canvas.paste(foreground, (ox, oy))
    return canvas


def preflight_cover(
    *,
    image_path: Path,
    output_dir: Path,
    aspect_targets: list[str] | None = None,
    title_box: str | None = None,
) -> dict[str, Any]:
    src_expanded = image_path.expanduser()
    if not src_expanded.is_file():
        raise CoverWorkflowError("COVER_PREFLIGHT_INVALID", f"cover image does not exist: {src_expanded}")
    src_real = src_expanded.resolve(strict=True)
    raw_bytes = src_real.read_bytes()
    ihdr_w, ihdr_h, bit_depth, color_type = parse_png_ihdr(raw_bytes)
    sha256 = _sha256_bytes(raw_bytes)

    try:
        with Image.open(src_real) as opened:
            opened.load()
            if opened.format != "PNG" or opened.size != (ihdr_w, ihdr_h):
                raise CoverWorkflowError("COVER_PREFLIGHT_INVALID", "PNG stream dimensions do not match IHDR")
            source_rgb = ImageOps.exif_transpose(opened).convert("RGB")
    except CoverWorkflowError:
        raise
    except Exception as exc:
        raise CoverWorkflowError("COVER_PREFLIGHT_INVALID", f"failed decoding PNG {src_real}: {exc}") from exc

    targets = aspect_targets or ["3:4", "9:16", "16:9", "16:10"]
    resolved_targets: list[tuple[str, tuple[int, int]]] = []
    for label in targets:
        clean_label = label.strip()
        if not clean_label:
            continue
        if clean_label in ASPECT_TARGET_SIZES:
            resolved_targets.append((clean_label, ASPECT_TARGET_SIZES[clean_label]))
        elif "x" in clean_label:
            w_s, h_s = clean_label.lower().split("x", 1)
            resolved_targets.append((clean_label, (int(w_s), int(h_s))))
        else:
            raise CoverWorkflowError("COVER_PREFLIGHT_INVALID", f"unsupported aspect target: {clean_label!r}")

    out_root = output_dir.expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    master_3x4 = ImageOps.fit(source_rgb, (1080, 1440), method=Image.Resampling.LANCZOS)
    if title_box:
        src_box = _parse_box_arg(title_box, source_rgb.width, source_rgb.height)
        mapped_box = _map_box_after_fit(src_box, source_rgb.size, (1080, 1440))
        box_source = "declared"
    else:
        mapped_box, box_source = _detect_title_box_on_3x4(master_3x4)

    bx, by, bw, bh = mapped_box
    bx2, by2 = bx + bw, by + bh

    square_top = (1440 - 1080) // 2
    square_bottom = square_top + 1080
    survives_center_square = (
        bx >= SQUARE_BLEED_PX
        and bx2 <= 1080 - SQUARE_BLEED_PX
        and by >= square_top
        and by2 <= square_bottom
    )

    # WeChat Channels feed UI danger zones on 1080x1440:
    # top status bar y < 96, bottom caption/account bar y > 1296, lower-right action rail x > 972 & y > 720.
    hits_top_ui = by < 96
    hits_bottom_ui = by2 > 1296
    hits_right_rail = bx2 > 972 and by2 > 720
    hits_side_bleed = bx < 36 or bx2 > 1044
    survives_platform_ui = not (hits_top_ui or hits_bottom_ui or hits_right_rail or hits_side_bleed)

    adapted_outputs: dict[str, dict[str, Any]] = {}
    adapted_images: list[tuple[str, Image.Image]] = []
    for label, target_dims in resolved_targets:
        slug = label.replace(":", "x")
        adapted_img = master_3x4 if label == "3:4" else _render_adapted_canvas(source_rgb, target_dims)
        out_file = out_root / f"aspect-{slug}.png"
        adapted_img.save(out_file, format="PNG")
        adapted_outputs[label] = {
            "path": str(out_file),
            "width": target_dims[0],
            "height": target_dims[1],
        }
        adapted_images.append((f"{label} ({target_dims[0]}x{target_dims[1]})", adapted_img))

    crop_1x1 = master_3x4.crop((0, square_top, 1080, square_bottom))
    crop_1x1_path = out_root / "crop-1x1.png"
    crop_1x1.save(crop_1x1_path, format="PNG")

    thumb_mobile = master_3x4.resize((270, 360), resample=Image.Resampling.LANCZOS)
    thumb_path = out_root / "thumb-mobile-270x360.png"
    thumb_mobile.save(thumb_path, format="PNG")

    annotated_3x4 = master_3x4.copy()
    ann_draw = ImageDraw.Draw(annotated_3x4)
    ann_draw.rectangle((0, 0, 1080, 96), outline=(255, 110, 90), width=4)
    ann_draw.rectangle((0, 1296, 1080, 1440), outline=(255, 110, 90), width=4)
    ann_draw.rectangle((972, 720, 1080, 1440), outline=(255, 110, 90), width=4)
    ann_draw.rectangle((0, square_top, 1080, square_bottom), outline=(90, 200, 255), width=5)
    box_color = (80, 235, 130) if (survives_center_square and survives_platform_ui) else (255, 70, 70)
    ann_draw.rectangle((bx, by, bx2, by2), outline=box_color, width=6)

    panels: list[tuple[str, Image.Image]] = [
        ("3:4 Safe-Zone Overlay", annotated_3x4),
        ("1:1 Center Crop (1080x1080)", crop_1x1),
        ("Mobile Feed Thumb (270x360)", thumb_mobile),
        *[(f"Adapted {lbl}", img) for lbl, img in adapted_images if not lbl.startswith("3:4 ")],
    ]

    cols = 3
    rows = math.ceil(len(panels) / cols)
    cell_w, cell_h = 460, 520
    pad = 24
    header_h = 88
    board_w = cols * cell_w + (cols + 1) * pad
    board_h = header_h + rows * cell_h + (rows + 1) * pad
    board = Image.new("RGB", (board_w, board_h), (18, 20, 26))
    bdraw = ImageDraw.Draw(board)
    h_font = _load_font(28)
    s_font = _load_font(20)

    verdict = "PASS" if (survives_center_square and survives_platform_ui) else "WARN: SAFE-ZONE CLIP"
    verdict_color = (90, 235, 140) if verdict == "PASS" else (255, 105, 95)
    bdraw.text((pad, 18), f"Cover Preflight Board [{verdict}]", font=h_font, fill=verdict_color)
    bdraw.text(
        (pad, 54),
        f"Source: {ihdr_w}x{ihdr_h} PNG | TitleBox ({box_source}): ({bx},{by},{bw}x{bh}) | "
        f"1:1={survives_center_square} UI={survives_platform_ui}",
        font=s_font,
        fill=(210, 215, 225),
    )

    for idx, (label, panel_img) in enumerate(panels):
        col = idx % cols
        row = idx // cols
        x0 = pad + col * (cell_w + pad)
        y0 = header_h + pad + row * (cell_h + pad)
        bdraw.rounded_rectangle((x0, y0, x0 + cell_w, y0 + cell_h), radius=12, fill=(32, 36, 46))
        fitted_panel = ImageOps.contain(panel_img, (cell_w - 24, cell_h - 60), method=Image.Resampling.LANCZOS)
        px = x0 + (cell_w - fitted_panel.width) // 2
        py = y0 + 12 + (cell_h - 60 - fitted_panel.height) // 2
        board.paste(fitted_panel, (px, py))
        bdraw.text((x0 + 14, y0 + cell_h - 38), label, font=s_font, fill=(245, 222, 120))

    board_path = out_root / "cover-preflight-board.jpg"
    board.save(board_path, format="JPEG", quality=92)

    report = {
        "passed": bool(survives_center_square and survives_platform_ui),
        "imagePath": str(src_real),
        "sha256": sha256,
        "pngHeader": {
            "valid": True,
            "width": ihdr_w,
            "height": ihdr_h,
            "bitDepth": bit_depth,
            "colorType": color_type,
        },
        "titleSafeBox": {
            "x": bx,
            "y": by,
            "width": bw,
            "height": bh,
            "source": box_source,
        },
        "checks": {
            "pngHeaderValid": True,
            "survivesCenterSquareCrop": survives_center_square,
            "survivesPlatformUiOverlays": survives_platform_ui,
            "uiCollisions": {
                "topStatusBar": hits_top_ui,
                "bottomCaptionBar": hits_bottom_ui,
                "rightActionRail": hits_right_rail,
                "sideBleed": hits_side_bleed,
            },
        },
        "aspectOutputs": adapted_outputs,
        "centerSquareCropPath": str(crop_1x1_path),
        "mobileThumbnailPath": str(thumb_path),
        "boardPath": str(board_path),
    }
    preflight_json_path = out_root / "preflight.json"
    _atomic_write_json_fsync(preflight_json_path, report)
    return {**report, "preflightJsonPath": str(preflight_json_path)}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_extract = sub.add_parser("extract-candidates", help="Extract 10 clean A-roll candidate PNGs + contact sheet")
    p_extract.add_argument("--source-video", required=True, help="Clean read-only A-roll video path")
    p_extract.add_argument("--work-dir", required=True, help="Cover workflow working directory")
    p_extract.add_argument("--edited-video", help="Optional edited output video path to guard against accidental reuse")
    p_extract.add_argument("--ffmpeg", default="ffmpeg")
    p_extract.add_argument("--ffprobe", default="ffprobe")

    p_init = sub.add_parser("init", help="Initialize cover-state.json with 3-shot quota")
    p_init.add_argument("--work-dir", required=True)
    p_init.add_argument("--title", required=True, help="Locked cover title")
    p_init.add_argument("--background-regime", required=True, choices=BACKGROUND_REGIMES)
    p_init.add_argument("--portrait", help="Clean portrait PNG path")
    p_init.add_argument("--scene", help="Clean scene PNG path")
    p_init.add_argument("--reference-template", help="Approved reference template PNG path")
    p_init.add_argument("--portrait-index", type=int, help="0-based index from cover-assets/manifest.json")
    p_init.add_argument("--scene-index", type=int, help="0-based index from cover-assets/manifest.json")
    p_init.add_argument("--aspect", default="3:4", choices=tuple(ASPECT_TARGET_SIZES))
    p_init.add_argument("--overwrite", action="store_true")

    p_prompt = sub.add_parser("build-prompt", help="Emit role-separated ImageGen prompt")
    p_prompt.add_argument("--work-dir", required=True)
    p_prompt.add_argument("--extra-notes", default="")
    p_prompt.add_argument("--output", help="Optional prompt output file")

    p_gen = sub.add_parser("generate", help="Run crash-safe quota-bounded ImageGen attempt")
    p_gen.add_argument("--work-dir", required=True)
    p_gen.add_argument("--prompt", help="Optional explicit prompt override")
    p_gen.add_argument("--size", default="1024x1536", choices=VALID_SIZES)
    p_gen.add_argument("--model", default="gpt-image-2")
    p_gen.add_argument("--timeout", type=float, default=300.0)
    p_gen.add_argument("--dry-run", action="store_true")

    p_resolve = sub.add_parser("resolve-uncertain", help="Reconcile a started_uncertain attempt before retrying")
    p_resolve.add_argument("--work-dir", required=True)
    p_resolve.add_argument("--attempt-id")
    p_resolve.add_argument("--outcome", required=True, choices=("recovered", "failed"))
    p_resolve.add_argument("--recovered-image", help="Recovered PNG path when --outcome recovered")
    p_resolve.add_argument("--reason", default="")

    p_strategy = sub.add_parser("revise-strategy", help="Provide a new repair strategy to unpause no_progress")
    p_strategy.add_argument("--work-dir", required=True)
    p_strategy.add_argument("--strategy", required=True)

    p_grant = sub.add_parser("grant-batch", help="Authorize +3 additional ImageGen calls")
    p_grant.add_argument("--work-dir", required=True)
    p_grant.add_argument("--authorize-additional", action="store_true")

    p_review = sub.add_parser("review", help="Record structured candidate review with lexicographic rollback")
    p_review.add_argument("--work-dir", required=True)
    p_review.add_argument("--review-json", required=True)

    p_pre = sub.add_parser("preflight", help="Build multi-aspect previews, 1:1 center crop, and inspection board")
    p_pre.add_argument("--image", required=True)
    p_pre.add_argument("--output-dir", required=True)
    p_pre.add_argument("--aspect-targets", default="3:4,9:16,16:9,16:10")
    p_pre.add_argument("--title-box", help="Optional declared title safe box x,y,w,h (pixels or 0..1)")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.subcommand == "extract-candidates":
            res = extract_candidates(
                source_video=Path(args.source_video),
                work_dir=Path(args.work_dir),
                edited_video=Path(args.edited_video) if args.edited_video else None,
                ffmpeg_bin=args.ffmpeg,
                ffprobe_bin=args.ffprobe,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "init":
            res = init_workflow(
                work_dir=Path(args.work_dir),
                title=args.title,
                background_regime=args.background_regime,
                portrait=Path(args.portrait) if args.portrait else None,
                scene=Path(args.scene) if args.scene else None,
                reference_template=Path(args.reference_template) if args.reference_template else None,
                portrait_index=args.portrait_index,
                scene_index=args.scene_index,
                aspect=args.aspect,
                overwrite=args.overwrite,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "build-prompt":
            state = load_state(Path(args.work_dir))
            text = build_prompt(state, extra_notes=args.extra_notes)
            if args.output:
                out_p = Path(args.output).expanduser().resolve()
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(text, encoding="utf-8")
            print(text, end="")
            return 0

        if args.subcommand == "generate":
            res = generate_cover(
                work_dir=Path(args.work_dir),
                prompt=args.prompt,
                size=args.size,
                model=args.model,
                dry_run=args.dry_run,
                timeout=args.timeout,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "resolve-uncertain":
            res = resolve_uncertain(
                work_dir=Path(args.work_dir),
                outcome=args.outcome,
                attempt_id=args.attempt_id,
                recovered_image=Path(args.recovered_image) if args.recovered_image else None,
                reason=args.reason,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "revise-strategy":
            res = revise_strategy(work_dir=Path(args.work_dir), strategy=args.strategy)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "grant-batch":
            res = grant_batch(
                work_dir=Path(args.work_dir),
                authorize_additional=args.authorize_additional,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "review":
            report_path = Path(args.review_json).expanduser().resolve()
            if not report_path.is_file():
                raise CoverWorkflowError("COVER_REVIEW_SCHEMA", f"review JSON file not found: {report_path}")
            report_data = json.loads(report_path.read_text(encoding="utf-8-sig"))
            res = review_candidate(work_dir=Path(args.work_dir), review_report=report_data)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.subcommand == "preflight":
            targets = [part.strip() for part in args.aspect_targets.split(",") if part.strip()]
            res = preflight_cover(
                image_path=Path(args.image),
                output_dir=Path(args.output_dir),
                aspect_targets=targets,
                title_box=args.title_box,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

    except CoverWorkflowError as exc:
        print(f"ERROR code={exc.code} message={exc}", file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"ERROR code=COVER_INVALID_JSON message={exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
