#!/usr/bin/env python3
"""Validate talking-head explanation card geometry, reading rate, and cue boundaries."""

from __future__ import annotations

import argparse
import json
import math
import re
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


PORTRAIT_CANVAS = (1080, 1920)
BENCHMARK_CARD_WIDTH = 1000
BENCHMARK_CARD_HEIGHT = 1640
BENCHMARK_CARD_X = 40
BENCHMARK_CARD_Y = 100
CORNER_BADGE_MAX_WIDTH = 700

READING_UNITS_PER_SEC = 6.0
MIN_TITLE_FRAMES = 24
MIN_DATA_CARD_FRAMES = 48
MIN_TOTAL_FRAMES = 24

SRT_TIME_RE = re.compile(
    r"^\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*$"
)


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    card_id: str
    field: str
    message: str


@dataclass(frozen=True)
class CardReport:
    card_id: str
    kind: str
    start_sec: float
    end_sec: float
    total_frames: int
    fade_in_frames: int
    fade_out_frames: int
    opaque_frames: int
    reading_units: float
    required_opaque_frames: int
    x: int
    y: int
    width: int
    height: int
    captions_on_top: bool
    passed: bool


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    fps: float
    canvas: tuple[int, int]
    cards: list[CardReport]
    issues: list[ValidationIssue]

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "fps": self.fps,
            "canvas": {"width": self.canvas[0], "height": self.canvas[1]},
            "cards": [asdict(card) for card in self.cards],
            "issues": [asdict(issue) for issue in self.issues],
        }


def _half_up_frames(seconds: float, fps: float) -> int:
    return int(math.floor(seconds * fps + 0.5))


def count_reading_units(text: str) -> float:
    """Count visual reading units: CJK=1.0, ASCII alnum/symbol=0.6, whitespace/punct=0."""
    total = 0.0
    for ch in unicodedata.normalize("NFKC", text):
        if ch.isspace():
            continue
        category = unicodedata.category(ch)
        if ord(ch) < 128:
            if ch.isalnum() or category.startswith("S"):
                total += 0.6
            continue
        if category.startswith(("P", "Z", "C", "S")):
            continue
        total += 1.0
    return round(total, 6)


def required_reading_frames(units: float, fps: float = 30.0, kind: str = "data") -> int:
    floor_frames = MIN_TITLE_FRAMES if kind == "title" else MIN_DATA_CARD_FRAMES
    budget_frames = math.ceil(units * fps / READING_UNITS_PER_SEC - 1e-9)
    return max(floor_frames, budget_frames)


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _extract_card_texts(raw_card: dict[str, Any]) -> list[str]:
    pieces: list[str] = []

    def _collect(value: Any) -> None:
        if isinstance(value, str):
            if value.strip():
                pieces.append(value)
        elif isinstance(value, list):
            for entry in value:
                _collect(entry)
        elif isinstance(value, dict):
            if value.get("required") is False:
                return
            for key in ("text", "title", "label", "value", "unit", "subtitle", "body"):
                if isinstance(value.get(key), str) and value[key].strip():
                    pieces.append(value[key])

    for field in ("title", "subtitle", "text", "body", "lines", "items", "bullets"):
        if field in raw_card:
            _collect(raw_card[field])
    if "regions" in raw_card and isinstance(raw_card["regions"], list):
        _collect(raw_card["regions"])
    return pieces


def _parse_srt(content: str) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    blocks = re.split(r"\r?\n\r?\n+", content.strip())
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        cue_id = lines[0]
        time_idx = 1
        match = SRT_TIME_RE.match(lines[time_idx])
        if not match and len(lines) >= 1 and SRT_TIME_RE.match(lines[0]):
            cue_id = str(len(cues) + 1)
            time_idx = 0
            match = SRT_TIME_RE.match(lines[0])
        if not match:
            continue
        nums = [int(group) for group in match.groups()]
        start_sec = nums[0] * 3600 + nums[1] * 60 + nums[2] + nums[3] / 1000.0
        end_sec = nums[4] * 3600 + nums[5] * 60 + nums[6] + nums[7] / 1000.0
        text = " ".join(lines[time_idx + 1 :])
        cues.append({"id": str(cue_id), "startSec": start_sec, "endSec": end_sec, "text": text})
    return cues


def load_captions(path: Path) -> list[dict[str, Any]]:
    content = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".srt":
        return _parse_srt(content)
    parsed = json.loads(content)
    return _normalize_captions(parsed)


def _normalize_captions(raw: list[dict[str, Any]] | dict[str, Any] | None) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, dict):
        items = _first_present(raw, "cues", "captions", "segments", "items")
        if not isinstance(items, list):
            raise ValueError("captions JSON object must contain a cues, captions, or segments list")
    elif isinstance(raw, list):
        items = raw
    else:
        raise ValueError("captions must be a list or JSON object")

    normalized: list[dict[str, Any]] = []
    for index, entry in enumerate(items):
        if not isinstance(entry, dict):
            raise ValueError(f"caption cue at index {index} must be an object")
        cue_id = _first_present(entry, "id", "cueId", "cue_id", "index")
        if cue_id is None:
            cue_id = str(index + 1)
        start_val = _first_present(entry, "startSec", "start_sec", "start")
        end_val = _first_present(entry, "endSec", "end_sec", "end")
        if not isinstance(start_val, (int, float)) or not isinstance(end_val, (int, float)):
            raise ValueError(f"caption cue {cue_id!r} requires numeric startSec and endSec")
        normalized.append(
            {
                "id": str(cue_id),
                "startSec": float(start_val),
                "endSec": float(end_val),
                "text": str(entry.get("text", "")),
            }
        )
    normalized.sort(key=lambda item: (item["startSec"], item["endSec"]))
    return normalized


def validate_card_plan(
    plan: dict[str, Any],
    *,
    fps: float = 30.0,
    captions: list[dict[str, Any]] | dict[str, Any] | None = None,
) -> ValidationResult:
    if not isinstance(plan, dict):
        raise ValueError("card plan must be a JSON object")
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("fps must be a positive number")

    canvas_obj = plan.get("canvas") if isinstance(plan.get("canvas"), dict) else {}
    canvas_w = int(canvas_obj.get("width", PORTRAIT_CANVAS[0]))
    canvas_h = int(canvas_obj.get("height", PORTRAIT_CANVAS[1]))
    canvas = (canvas_w, canvas_h)

    raw_cards: list[tuple[str, dict[str, Any]]] = []
    for list_key in ("cards", "overlays"):
        entries = plan.get(list_key)
        if isinstance(entries, list):
            for idx, entry in enumerate(entries):
                raw_cards.append((f"{list_key}[{idx}]", entry))

    issues: list[ValidationIssue] = []
    reports: list[CardReport] = []
    cues = _normalize_captions(captions)
    cue_index_by_id = {cue["id"]: idx for idx, cue in enumerate(cues)}

    if not raw_cards:
        issues.append(
            ValidationIssue(
                code="EMPTY_CARD_PLAN",
                card_id="plan",
                field="overlays",
                message="plan contains no cards[] or overlays[] entries",
            )
        )
        return ValidationResult(valid=False, fps=fps, canvas=canvas, cards=[], issues=issues)

    resolved_spans: list[tuple[str, float, float, bool]] = []

    for field_prefix, card in raw_cards:
        if not isinstance(card, dict):
            issues.append(
                ValidationIssue(
                    code="INVALID_CARD_ENTRY",
                    card_id=field_prefix,
                    field=field_prefix,
                    message="card entry must be an object",
                )
            )
            continue

        card_id = str(_first_present(card, "id", "cardId", "card_id") or field_prefix)
        card_issues_before = len(issues)
        kind = str(card.get("kind") or "data").strip().lower()

        start_frame_val = _first_present(card, "startFrame", "start_frame")
        end_frame_val = _first_present(card, "endFrame", "end_frame")
        start_sec_val = _first_present(card, "startSec", "start_sec", "start")
        end_sec_val = _first_present(card, "endSec", "end_sec", "end")

        if isinstance(start_frame_val, int) and isinstance(end_frame_val, int):
            start_frame = start_frame_val
            end_frame = end_frame_val
            start_sec = start_frame / fps
            end_sec = end_frame / fps
            total_frames = end_frame - start_frame
        elif isinstance(start_sec_val, (int, float)) and isinstance(end_sec_val, (int, float)):
            start_sec = float(start_sec_val)
            end_sec = float(end_sec_val)
            total_frames = _half_up_frames(end_sec - start_sec, fps)
        else:
            issues.append(
                ValidationIssue(
                    code="MISSING_TIME_RANGE",
                    card_id=card_id,
                    field=f"{field_prefix}.start",
                    message="card requires numeric start/end seconds or startFrame/endFrame",
                )
            )
            continue

        if start_sec < 0 or end_sec <= start_sec or total_frames <= 0:
            issues.append(
                ValidationIssue(
                    code="INVALID_TIME_RANGE",
                    card_id=card_id,
                    field=f"{field_prefix}.end",
                    message=f"card end ({end_sec:.3f}s) must exceed non-negative start ({start_sec:.3f}s)",
                )
            )
            continue

        if total_frames < MIN_TOTAL_FRAMES:
            issues.append(
                ValidationIssue(
                    code="FLASH_FRAGMENT",
                    card_id=card_id,
                    field=f"{field_prefix}.end",
                    message=f"card lasts {total_frames} frames (< {MIN_TOTAL_FRAMES} frame minimum)",
                )
            )

        layout = card.get("layout") if isinstance(card.get("layout"), dict) else card
        x_val = _first_present(layout, "x")
        y_val = _first_present(layout, "y")
        w_val = _first_present(layout, "width", "w")
        h_val = _first_present(layout, "height", "h")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x_val, y_val, w_val, h_val)):
            issues.append(
                ValidationIssue(
                    code="MISSING_GEOMETRY",
                    card_id=card_id,
                    field=f"{field_prefix}.layout",
                    message="card layout requires numeric x, y, width, and height",
                )
            )
            continue

        x, y, width, height = int(x_val), int(y_val), int(w_val), int(h_val)
        if width <= 0 or height <= 0 or x < 0 or y < 0 or x + width > canvas_w or y + height > canvas_h:
            issues.append(
                ValidationIssue(
                    code="GEOMETRY_OUT_OF_BOUNDS",
                    card_id=card_id,
                    field=f"{field_prefix}.layout",
                    message=(
                        f"card box ({x}, {y}, {width}x{height}) exceeds canvas "
                        f"{canvas_w}x{canvas_h}"
                    ),
                )
            )

        small_pip_reason_raw = _first_present(card, "allowSmallPipReason", "allow_small_pip_reason")
        allow_small_pip = isinstance(small_pip_reason_raw, str) and bool(small_pip_reason_raw.strip())

        if canvas == PORTRAIT_CANVAS and not allow_small_pip:
            if width < CORNER_BADGE_MAX_WIDTH:
                issues.append(
                    ValidationIssue(
                        code="CORNER_BADGE_FORBIDDEN",
                        card_id=card_id,
                        field=f"{field_prefix}.layout.width",
                        message=(
                            f"1080x1920 explanation card shrunk to {width}x{height} corner badge "
                            f"(< {CORNER_BADGE_MAX_WIDTH}px wide) without allowSmallPipReason; "
                            f"use 1000x1640 at ({BENCHMARK_CARD_X}, {BENCHMARK_CARD_Y})"
                        ),
                    )
                )
            elif width < BENCHMARK_CARD_WIDTH or height < BENCHMARK_CARD_HEIGHT:
                issues.append(
                    ValidationIssue(
                        code="CARD_BELOW_BENCHMARK",
                        card_id=card_id,
                        field=f"{field_prefix}.layout",
                        message=(
                            f"1080x1920 explanation card ({width}x{height}) is smaller than the "
                            f"{BENCHMARK_CARD_WIDTH}x{BENCHMARK_CARD_HEIGHT} near-fullscreen benchmark "
                            "without allowSmallPipReason"
                        ),
                    )
                )

        fade_in_frames_val = _first_present(card, "fadeInFrames", "fade_in_frames")
        fade_out_frames_val = _first_present(card, "fadeOutFrames", "fade_out_frames")
        fade_in_sec_val = _first_present(card, "fadeIn", "fade_in")
        fade_out_sec_val = _first_present(card, "fadeOut", "fade_out")

        if isinstance(fade_in_frames_val, int) and not isinstance(fade_in_frames_val, bool):
            fade_in_frames = fade_in_frames_val
            fade_in_sec = fade_in_frames / fps
        elif isinstance(fade_in_sec_val, (int, float)) and not isinstance(fade_in_sec_val, bool):
            fade_in_sec = float(fade_in_sec_val)
            fade_in_frames = _half_up_frames(fade_in_sec, fps)
        else:
            fade_in_sec = -1.0
            fade_in_frames = 0
            issues.append(
                ValidationIssue(
                    code="INVALID_FADE",
                    card_id=card_id,
                    field=f"{field_prefix}.fade_in",
                    message="card requires explicit fade_in / fadeIn (target ~0.25s)",
                )
            )

        if isinstance(fade_out_frames_val, int) and not isinstance(fade_out_frames_val, bool):
            fade_out_frames = fade_out_frames_val
            fade_out_sec = fade_out_frames / fps
        elif isinstance(fade_out_sec_val, (int, float)) and not isinstance(fade_out_sec_val, bool):
            fade_out_sec = float(fade_out_sec_val)
            fade_out_frames = _half_up_frames(fade_out_sec, fps)
        else:
            fade_out_sec = -1.0
            fade_out_frames = 0
            issues.append(
                ValidationIssue(
                    code="INVALID_FADE",
                    card_id=card_id,
                    field=f"{field_prefix}.fade_out",
                    message="card requires explicit fade_out / fadeOut (target ~0.30s)",
                )
            )

        if fade_in_sec >= 0 and not (0.05 <= fade_in_sec <= 0.60):
            issues.append(
                ValidationIssue(
                    code="INVALID_FADE",
                    card_id=card_id,
                    field=f"{field_prefix}.fade_in",
                    message=f"fade_in ({fade_in_sec:.2f}s) must stay within 0.05s..0.60s (benchmark ~0.25s)",
                )
            )
        if fade_out_sec >= 0 and not (0.05 <= fade_out_sec <= 0.60):
            issues.append(
                ValidationIssue(
                    code="INVALID_FADE",
                    card_id=card_id,
                    field=f"{field_prefix}.fade_out",
                    message=f"fade_out ({fade_out_sec:.2f}s) must stay within 0.05s..0.60s (benchmark ~0.30s)",
                )
            )

        captions_on_top_val = _first_present(card, "captionsOnTop", "captions_on_top")
        captions_on_top = captions_on_top_val is True
        if not captions_on_top and not allow_small_pip:
            issues.append(
                ValidationIssue(
                    code="CAPTIONS_NOT_ON_TOP",
                    card_id=card_id,
                    field=f"{field_prefix}.captionsOnTop",
                    message="near-fullscreen explanation cards must set captionsOnTop: true so subtitles render above the card",
                )
            )

        texts = _extract_card_texts(card)
        units = count_reading_units("\n".join(texts))
        opaque_frames = total_frames - max(0, fade_in_frames) - max(0, fade_out_frames)
        required_frames = required_reading_frames(units, fps=fps, kind=kind)
        if opaque_frames < required_frames:
            issues.append(
                ValidationIssue(
                    code="INSUFFICIENT_READING_TIME",
                    card_id=card_id,
                    field=f"{field_prefix}.duration",
                    message=(
                        f"card {card_id!r} has {opaque_frames} opaque readable frames "
                        f"({total_frames} total - {fade_in_frames} fade-in - {fade_out_frames} fade-out), "
                        f"but {units:.1f} reading units require at least {required_frames} frames at {fps:g}fps"
                    ),
                )
            )

        next_cue_start: float | None = None
        explicit_next = _first_present(
            card,
            "nextUnrelatedCueStartSec",
            "next_unrelated_cue_start_sec",
            "nextCueStartSec",
            "next_cue_start_sec",
        )
        explicit_next_frame = _first_present(
            card,
            "nextUnrelatedCueStartFrame",
            "next_unrelated_cue_start_frame",
        )
        if isinstance(explicit_next, (int, float)) and not isinstance(explicit_next, bool):
            next_cue_start = float(explicit_next)
        elif isinstance(explicit_next_frame, int) and not isinstance(explicit_next_frame, bool):
            next_cue_start = explicit_next_frame / fps

        cue_ids_raw = _first_present(card, "cueIds", "cue_ids")
        if cue_ids_raw is not None:
            if not isinstance(cue_ids_raw, list) or not cue_ids_raw:
                issues.append(
                    ValidationIssue(
                        code="INVALID_CUE_IDS",
                        card_id=card_id,
                        field=f"{field_prefix}.cueIds",
                        message="cueIds must be a non-empty list when provided",
                    )
                )
            elif cues:
                cue_ids = [str(cid) for cid in cue_ids_raw]
                missing = [cid for cid in cue_ids if cid not in cue_index_by_id]
                if missing:
                    issues.append(
                        ValidationIssue(
                            code="UNKNOWN_CUE_ID",
                            card_id=card_id,
                            field=f"{field_prefix}.cueIds",
                            message=f"cueIds {missing!r} not found in captions",
                        )
                    )
                else:
                    indices = sorted(cue_index_by_id[cid] for cid in cue_ids)
                    if indices[-1] - indices[0] + 1 != len(set(indices)):
                        issues.append(
                            ValidationIssue(
                                code="DISCONTIGUOUS_CUE_IDS",
                                card_id=card_id,
                                field=f"{field_prefix}.cueIds",
                                message="linked cueIds must form a contiguous spoken span",
                            )
                        )
                    last_idx = indices[-1]
                    if last_idx + 1 < len(cues):
                        inferred_next = cues[last_idx + 1]["startSec"]
                        next_cue_start = (
                            inferred_next
                            if next_cue_start is None
                            else min(next_cue_start, inferred_next)
                        )

        if next_cue_start is not None and end_sec > next_cue_start + 1e-6:
            issues.append(
                ValidationIssue(
                    code="CARD_DRAGGED_PAST_NEXT_CUE",
                    card_id=card_id,
                    field=f"{field_prefix}.end",
                    message=(
                        f"card {card_id!r} ends at {end_sec:.3f}s, dragging past next unrelated cue "
                        f"at {next_cue_start:.3f}s; split or simplify card text instead of padding across cues"
                    ),
                )
            )

        for prev_id, prev_start, prev_end, _ in resolved_spans:
            if start_sec < prev_end - 1e-6 and end_sec > prev_start + 1e-6:
                issues.append(
                    ValidationIssue(
                        code="OVERLAPPING_CARDS",
                        card_id=card_id,
                        field=f"{field_prefix}.start",
                        message=f"card {card_id!r} ({start_sec:.3f}s..{end_sec:.3f}s) overlaps {prev_id!r} ({prev_start:.3f}s..{prev_end:.3f}s)",
                    )
                )

        resolved_spans.append((card_id, start_sec, end_sec, allow_small_pip))
        card_passed = len(issues) == card_issues_before
        reports.append(
            CardReport(
                card_id=card_id,
                kind=kind,
                start_sec=start_sec,
                end_sec=end_sec,
                total_frames=total_frames,
                fade_in_frames=fade_in_frames,
                fade_out_frames=fade_out_frames,
                opaque_frames=opaque_frames,
                reading_units=units,
                required_opaque_frames=required_frames,
                x=x,
                y=y,
                width=width,
                height=height,
                captions_on_top=captions_on_top,
                passed=card_passed,
            )
        )

    return ValidationResult(
        valid=len(issues) == 0,
        fps=fps,
        canvas=canvas,
        cards=reports,
        issues=issues,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan_pos", nargs="?", help="Path to visual-overlay-plan.json")
    parser.add_argument("--plan", help="Path to visual-overlay-plan.json")
    parser.add_argument("--fps", type=float, default=30.0, help="Timeline frame rate (default: 30)")
    parser.add_argument("--captions", help="Optional captions JSON or SRT file for cue boundary checks")
    parser.add_argument("--output", help="Optional JSON report output path")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    plan_arg = args.plan or args.plan_pos
    if not plan_arg:
        parser.error("provide a plan path via positional argument or --plan")

    plan_path = Path(plan_arg).expanduser().resolve()
    if not plan_path.is_file():
        raise SystemExit(f"card plan file does not exist: {plan_path}")

    try:
        plan_data = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"invalid JSON in card plan {plan_path}: {exc}") from exc

    captions_data: list[dict[str, Any]] | None = None
    if args.captions:
        captions_path = Path(args.captions).expanduser().resolve()
        if not captions_path.is_file():
            raise SystemExit(f"captions file does not exist: {captions_path}")
        try:
            captions_data = load_captions(captions_path)
        except (ValueError, json.JSONDecodeError) as exc:
            raise SystemExit(f"invalid captions file {captions_path}: {exc}") from exc

    try:
        result = validate_card_plan(plan_data, fps=args.fps, captions=captions_data)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    payload = json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        out_path = Path(args.output).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload, encoding="utf-8")

    print(payload, end="")
    return 0 if result.valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
