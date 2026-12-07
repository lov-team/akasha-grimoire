#!/usr/bin/env python3
"""Verify encoded video frames via macOS Apple Vision for OCR accuracy, safe zones, face overlap, and premature card leaks."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np


ALLOWED_CARD_SYMBOLS = frozenset({"%", ".", "+", "-", "≠", "=", "≤", "≥"})
MINUS_TRANSLATION = str.maketrans(
    {
        "\N{MINUS SIGN}": "-",
        "\N{SMALL HYPHEN-MINUS}": "-",
        "\N{FULLWIDTH HYPHEN-MINUS}": "-",
        "\N{EN DASH}": "-",
        "\N{EM DASH}": "-",
    }
)
SWIFT_HELPER_PATH = Path(__file__).with_name("vision_ocr_faces.swift")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_tool(name: str, explicit: str | Path | None = None) -> str:
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())
        found = shutil.which(str(explicit))
        if found:
            return found
        raise RuntimeError(f"executable not found: {explicit}")
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"missing required tool: {name}")
    return found


def card_norm(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).lower().translate(MINUS_TRANSLATION)
    kept: list[str] = []
    for ch in normalized:
        if ch in ALLOWED_CARD_SYMBOLS:
            kept.append(ch)
        elif unicodedata.category(ch)[0] in ("L", "N"):
            kept.append(ch)
    return "".join(kept)


def boxes_overlap(a: dict[str, float], b: dict[str, float]) -> bool:
    return (
        min(float(a["x"]) + float(a["w"]), float(b["x"]) + float(b["w"])) > max(float(a["x"]), float(b["x"]))
        and min(float(a["y"]) + float(a["h"]), float(b["y"]) + float(b["h"])) > max(float(a["y"]), float(b["y"]))
    )


def box_contains(outer: dict[str, float], inner: dict[str, float], tolerance: float = 8.0) -> bool:
    ox, oy, ow, oh = float(outer["x"]), float(outer["y"]), float(outer["w"]), float(outer["h"])
    ix, iy, iw, ih = float(inner["x"]), float(inner["y"]), float(inner["w"]), float(inner["h"])
    return (
        ix >= ox - tolerance
        and iy >= oy - tolerance
        and (ix + iw) <= (ox + ow + tolerance)
        and (iy + ih) <= (oy + oh + tolerance)
    )


def union_boxes(boxes: list[dict[str, float]]) -> dict[str, float]:
    min_x = min(float(b["x"]) for b in boxes)
    min_y = min(float(b["y"]) for b in boxes)
    max_r = max(float(b["x"]) + float(b["w"]) for b in boxes)
    max_b = max(float(b["y"]) + float(b["h"]) for b in boxes)
    return {
        "x": round(min_x, 2),
        "y": round(min_y, 2),
        "w": round(max_r - min_x, 2),
        "h": round(max_b - min_y, 2),
    }


def _match_single_line_boxes(
    candidates: list[dict[str, Any]],
    target_norm: str,
) -> dict[str, Any] | None:
    if not target_norm:
        return None
    for item in candidates:
        if card_norm(item.get("text")) == target_norm:
            return item

    # Group horizontally collinear boxes in case Vision split CJK and ASCII/numeric tokens on one baseline.
    ordered = sorted(candidates, key=lambda tb: (float(tb["box"]["y"]), float(tb["box"]["x"])))
    rows: list[list[dict[str, Any]]] = []
    for item in ordered:
        b = item["box"]
        cy = float(b["y"]) + 0.5 * float(b["h"])
        h = max(1.0, float(b["h"]))
        placed = False
        for row in rows:
            rb = row[0]["box"]
            rcy = float(rb["y"]) + 0.5 * float(rb["h"])
            rh = max(1.0, float(rb["h"]))
            if abs(cy - rcy) <= 0.65 * max(h, rh):
                row.append(item)
                placed = True
                break
        if not placed:
            rows.append([item])

    for row in rows:
        row_sorted = sorted(row, key=lambda tb: float(tb["box"]["x"]))
        count = len(row_sorted)
        for i in range(count):
            acc_text: list[str] = []
            for j in range(i, count):
                acc_text.append(str(row_sorted[j].get("text") or ""))
                joined = "".join(acc_text)
                normed = card_norm(joined)
                if normed == target_norm:
                    span = row_sorted[i : j + 1]
                    return {
                        "text": " ".join(str(x.get("text") or "") for x in span),
                        "confidence": min(float(x.get("confidence", 1.0)) for x in span),
                        "box": union_boxes([x["box"] for x in span]),
                    }
                if len(normed) > len(target_norm) and not target_norm.startswith(normed):
                    break
    return None


def match_text_boxes(
    text_boxes: list[dict[str, Any]],
    target_text: str,
    container: dict[str, float] | None = None,
    container_tolerance: float = 10.0,
) -> dict[str, Any] | None:
    candidates = [
        tb
        for tb in text_boxes
        if isinstance(tb, dict)
        and isinstance(tb.get("box"), dict)
        and (container is None or box_contains(container, tb["box"], tolerance=container_tolerance))
    ]
    if not candidates:
        return None

    target_norm = card_norm(target_text)
    direct = _match_single_line_boxes(candidates, target_norm)
    if direct is not None:
        return direct

    lines = [ln.strip() for ln in str(target_text).splitlines() if card_norm(ln)]
    if len(lines) >= 2:
        matched_lines: list[dict[str, Any]] = []
        for ln in lines:
            found = _match_single_line_boxes(candidates, card_norm(ln))
            if found is None:
                return None
            matched_lines.append(found)
        return {
            "text": "\n".join(str(m.get("text") or "") for m in matched_lines),
            "confidence": min(float(m.get("confidence", 1.0)) for m in matched_lines),
            "box": union_boxes([m["box"] for m in matched_lines]),
        }
    return None


def ensure_vision_binary(
    swift_source: Path = SWIFT_HELPER_PATH,
    swiftc_bin: str | Path | None = None,
) -> Path:
    if sys.platform != "darwin":
        raise RuntimeError("Apple Vision OCR requires macOS (darwin)")
    if not swift_source.is_file():
        raise FileNotFoundError(f"missing Swift Vision helper: {swift_source}")
    digest = sha256(swift_source)[:16]
    cached = Path(tempfile.gettempdir()) / f"akasha_vision_ocr_faces_{digest}"
    if cached.is_file() and os.access(cached, os.X_OK):
        return cached

    swiftc = resolve_tool("swiftc", swiftc_bin or "/usr/bin/swiftc")
    fd, tmp_bin = tempfile.mkstemp(prefix=f".vision_ocr_faces_{digest}_", dir=cached.parent)
    os.close(fd)
    try:
        subprocess.run(
            [swiftc, "-O", str(swift_source), "-o", tmp_bin],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        os.chmod(tmp_bin, 0o755)
        os.replace(tmp_bin, cached)
    except subprocess.CalledProcessError as exc:
        if os.path.exists(tmp_bin):
            os.unlink(tmp_bin)
        raise RuntimeError(f"failed to compile {swift_source.name}: {(exc.stderr or exc.stdout).strip()}") from exc
    return cached


def run_vision_ocr(
    frames_dir: Path,
    output_json: Path,
    swiftc_bin: str | Path | None = None,
) -> dict[str, Any]:
    binary = ensure_vision_binary(swiftc_bin=swiftc_bin)
    completed = subprocess.run(
        [str(binary), str(frames_dir), str(output_json)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"vision_ocr_faces failed: {(completed.stderr or completed.stdout).strip()}")
    return json.loads(output_json.read_text(encoding="utf-8"))


def _srt_seconds(ts: str) -> float:
    match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})", ts.strip())
    if not match:
        raise ValueError(f"invalid SRT timestamp: {ts}")
    hh, mm, ss, ms = (int(part) for part in match.groups())
    return hh * 3600.0 + mm * 60.0 + ss + ms / 1000.0


def _frame_span_from_item(
    item: dict[str, Any],
    fps: float,
    default_time_unit: str = "auto",
) -> tuple[int, int] | None:
    if item.get("startFrame") is not None and item.get("endFrame") is not None:
        sf = int(item["startFrame"])
        ef = int(item["endFrame"])
        return sf, max(sf + 1, ef)

    for s_key, e_key in (
        ("startSec", "endSec"),
        ("captionStartSec", "captionEndSec"),
        ("sttStartSec", "sttEndSec"),
    ):
        if item.get(s_key) is not None and item.get(e_key) is not None:
            sf = int(round(float(item[s_key]) * fps))
            ef = int(round(float(item[e_key]) * fps))
            return sf, max(sf + 1, ef)

    if item.get("start") is not None and item.get("end") is not None:
        raw_s, raw_e = item["start"], item["end"]
        if default_time_unit == "frames" or (
            default_time_unit == "auto" and isinstance(raw_s, int) and isinstance(raw_e, int)
        ):
            sf, ef = int(raw_s), int(raw_e)
        else:
            sf = int(round(float(raw_s) * fps))
            ef = int(round(float(raw_e) * fps))
        return sf, max(sf + 1, ef)
    return None


def parse_captions(path: Path, fps: float) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return []
    if path.suffix.lower() == ".srt":
        cues: list[dict[str, Any]] = []
        for idx, block in enumerate(re.split(r"\n\s*\n", raw), start=1):
            lines = [ln.rstrip("\r") for ln in block.splitlines() if ln.strip()]
            if len(lines) < 2:
                continue
            time_line_idx = 1 if "-->" in lines[1] else (0 if "-->" in lines[0] else -1)
            if time_line_idx < 0:
                continue
            start_str, end_str = lines[time_line_idx].split("-->", 1)
            sf = int(round(_srt_seconds(start_str) * fps))
            ef = max(sf + 1, int(round(_srt_seconds(end_str) * fps)))
            text = "\n".join(lines[time_line_idx + 1 :]).strip()
            if text:
                cue_id = lines[0].strip() if time_line_idx == 1 else f"srt-{idx}"
                cues.append({"id": cue_id, "startFrame": sf, "endFrame": ef, "text": text})
        return cues

    data = json.loads(raw)
    unit = "auto"
    file_fps = fps
    entries: list[Any] = []
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        if data.get("fps"):
            file_fps = float(data["fps"])
        if data.get("timeUnit") in ("frames", "seconds"):
            unit = str(data["timeUnit"])
        elif "renderRange" in data:
            unit = "frames"
        if isinstance(data.get("cues"), list):
            entries = data["cues"]
        elif isinstance(data.get("scenes"), list):
            for scene in data["scenes"]:
                if isinstance(scene, dict) and isinstance(scene.get("lines"), list):
                    entries.extend(scene["lines"])

    parsed: list[dict[str, Any]] = []
    for idx, item in enumerate(entries, start=1):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") if item.get("text") is not None else (item.get("caption") or "")).strip()
        if not text:
            continue
        span = _frame_span_from_item(item, file_fps, default_time_unit=unit)
        if span is None:
            continue
        parsed.append(
            {
                "id": str(item.get("id", f"cue-{idx}")),
                "startFrame": span[0],
                "endFrame": span[1],
                "text": text,
            }
        )
    return parsed


def default_v2_card_box(width: int, height: int) -> dict[str, float]:
    sx = width / 1080.0
    sy = height / 1920.0
    return {
        "x": round(40.0 * sx, 2),
        "y": round(100.0 * sy, 2),
        "w": round(1000.0 * sx, 2),
        "h": round(1640.0 * sy, 2),
    }


def normalize_cards(
    raw_cards: Any,
    fps: float = 30.0,
    width: int = 1080,
    height: int = 1920,
) -> list[dict[str, Any]]:
    unit = "auto"
    file_fps = fps
    if isinstance(raw_cards, dict):
        if raw_cards.get("fps"):
            file_fps = float(raw_cards["fps"])
        if raw_cards.get("timeUnit") in ("frames", "seconds"):
            unit = str(raw_cards["timeUnit"])
        elif "renderRange" in raw_cards:
            unit = "frames"
        items = raw_cards.get("cards", [])
    elif isinstance(raw_cards, list):
        items = raw_cards
    else:
        return []

    frame_area = max(1.0, float(width * height))
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        span = _frame_span_from_item(item, file_fps, default_time_unit=unit)
        if span is None:
            continue
        start_f, end_f = span
        raw_box = item.get("box") or item.get("renderBox") or item.get("placement")
        if isinstance(raw_box, dict) and all(k in raw_box for k in ("x", "y", "w", "h")):
            box = {k: float(raw_box[k]) for k in ("x", "y", "w", "h")}
        else:
            box = default_v2_card_box(width, height)

        covers_raw = item.get("coversSpeaker")
        if isinstance(covers_raw, bool):
            covers_speaker = covers_raw
        else:
            covers_speaker = (box["w"] * box["h"]) >= 0.50 * frame_area

        regions_out: list[dict[str, Any]] = []
        for r_idx, reg in enumerate(item.get("regions") or [], start=1):
            if not isinstance(reg, dict):
                continue
            text = str(reg.get("text") or "").strip()
            if not text:
                continue
            show_start = reg.get("showStartFrame", reg.get("showStart"))
            show_end = reg.get("showEndFrame", reg.get("showEnd"))
            if show_start is None and reg.get("showStartSec") is not None:
                show_start = int(round(float(reg["showStartSec"]) * file_fps))
            if show_end is None and reg.get("showEndSec") is not None:
                show_end = int(round(float(reg["showEndSec"]) * file_fps))
            s_frame = int(show_start) if show_start is not None else start_f
            e_frame = int(show_end) if show_end is not None else end_f

            raw_bounds = reg.get("bounds")
            has_explicit_bounds = isinstance(raw_bounds, dict) and all(k in raw_bounds for k in ("x", "y", "w", "h"))
            if has_explicit_bounds:
                bx, by, bw, bh = (float(raw_bounds[k]) for k in ("x", "y", "w", "h"))
                if reg.get("boundsSpace") == "pixel" or bw > 1.5 or bh > 1.5:
                    bounds = {
                        "x": (bx - box["x"]) / max(1.0, box["w"]),
                        "y": (by - box["y"]) / max(1.0, box["h"]),
                        "w": bw / max(1.0, box["w"]),
                        "h": bh / max(1.0, box["h"]),
                    }
                else:
                    bounds = {"x": bx, "y": by, "w": bw, "h": bh}
            else:
                bounds = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}

            regions_out.append(
                {
                    "id": str(reg.get("id", f"region-{r_idx}")),
                    "text": text,
                    "required": reg.get("required") is not False,
                    "showStartFrame": s_frame,
                    "showEndFrame": max(s_frame + 1, e_frame),
                    "bounds": bounds,
                    "hasExplicitBounds": has_explicit_bounds,
                }
            )

        out.append(
            {
                "id": str(item.get("id", f"card-{idx}")),
                "startFrame": start_f,
                "endFrame": end_f,
                "box": box,
                "coversSpeaker": covers_speaker,
                "regions": regions_out,
            }
        )
    return out


def select_sample_frames(
    total_frames: int,
    cues: list[dict[str, Any]],
    cards: list[dict[str, Any]],
    max_cues: int = 40,
) -> tuple[list[int], list[dict[str, Any]]]:
    if max_cues > 0 and len(cues) > max_cues:
        indices = sorted({int(i) for i in np.linspace(0, len(cues) - 1, max_cues, dtype=int)})
        selected_cues = [cues[i] for i in indices]
    else:
        selected_cues = list(cues)

    frames: set[int] = set()

    def add_frame(f: int) -> None:
        if f < 0:
            return
        if total_frames > 0 and f >= total_frames:
            return
        frames.add(f)

    for cue in selected_cues:
        lo = max(0, int(cue["startFrame"]))
        hi = min(total_frames, int(cue["endFrame"])) if total_frames > 0 else int(cue["endFrame"])
        if hi > lo:
            add_frame((lo + hi - 1) // 2)

    for card in cards:
        c_start = max(0, int(card["startFrame"]))
        c_end = min(total_frames, int(card["endFrame"])) if total_frames > 0 else int(card["endFrame"])
        if c_end <= c_start:
            continue
        add_frame(min(c_end - 1, c_start + 1))
        add_frame(max(c_start, c_end - 1))
        add_frame((c_start + c_end - 1) // 2)
        for reg in card.get("regions", []):
            if not reg.get("required", True):
                continue
            r_start = int(reg["showStartFrame"])
            r_end = int(reg["showEndFrame"])
            if r_start > int(card["startFrame"]):
                add_frame(r_start - 1)
            vis_lo = max(c_start, r_start)
            vis_hi = min(c_end, r_end)
            if vis_hi > vis_lo:
                add_frame(min(vis_hi - 1, vis_lo + 1))
                add_frame((vis_lo + vis_hi - 1) // 2)

    if not frames and total_frames > 0:
        add_frame(total_frames // 2)

    return sorted(frames), selected_cues


def inspect_encoded_vision(
    frames: list[int],
    samples: list[dict[str, Any]],
    width: int = 1080,
    height: int = 1920,
    cues: list[dict[str, Any]] | None = None,
    cards: list[dict[str, Any]] | None = None,
    safe_margin_x_ratio: float = 0.05,
) -> dict[str, Any]:
    if len(samples) != len(frames):
        raise ValueError(f"sample count {len(samples)} does not match requested frame count {len(frames)}")

    cue_list = cues or []
    card_list = normalize_cards(cards or [], width=width, height=height)
    frame_map = {frames[idx]: samples[idx] for idx in range(len(frames))}

    safe_left = round(width * safe_margin_x_ratio, 2)
    safe_right = round(width * (1.0 - safe_margin_x_ratio), 2)

    checks: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def speaker_covered(frame_idx: int) -> bool:
        return any(
            int(card["startFrame"]) <= frame_idx < int(card["endFrame"]) and bool(card["coversSpeaker"])
            for card in card_list
        )

    def out_of_safe_zone(box: dict[str, float]) -> bool:
        bx, by, bw, bh = float(box["x"]), float(box["y"]), float(box["w"]), float(box["h"])
        return bx < safe_left or (bx + bw) > safe_right or by < 0.0 or (by + bh) > float(height)

    for cue in cue_list:
        c_start, c_end = int(cue["startFrame"]), int(cue["endFrame"])
        mid = (c_start + c_end - 1) // 2
        if mid in frame_map:
            probe_frame = mid
        else:
            in_span = [f for f in frames if c_start <= f < c_end]
            if not in_span:
                continue
            probe_frame = in_span[len(in_span) // 2]

        sample = frame_map[probe_frame]
        found = match_text_boxes(sample.get("textBoxes") or [], cue["text"])
        if found is None:
            pending.append(
                {
                    "frame": probe_frame,
                    "role": "caption",
                    "cueId": cue["id"],
                    "text": cue["text"],
                    "reason": "unmatched_expected_text",
                }
            )
            continue

        box = found["box"]
        check_entry = {
            "frame": probe_frame,
            "role": "caption",
            "cueId": cue["id"],
            "text": cue["text"],
            "matchedText": found.get("text", cue["text"]),
            "box": box,
            "confidence": float(found.get("confidence", 1.0)),
        }
        checks.append(check_entry)

        if out_of_safe_zone(box):
            failures.append(
                {
                    **check_entry,
                    "safeX": [safe_left, safe_right],
                    "reason": "text_outside_safe_margin",
                }
            )

        if not speaker_covered(probe_frame):
            for face in sample.get("faces") or []:
                face_box = face.get("box")
                if isinstance(face_box, dict) and boxes_overlap(box, face_box):
                    failures.append(
                        {
                            **check_entry,
                            "face": face_box,
                            "reason": "caption_overlaps_face",
                        }
                    )

    for card in card_list:
        c_start, c_end = int(card["startFrame"]), int(card["endFrame"])
        placement = card["box"]
        regions = [r for r in card.get("regions", []) if r.get("required", True) and r.get("text")]

        for region in regions:
            target_norm = card_norm(region["text"])
            peers = [r for r in regions if card_norm(r["text"]) == target_norm]

            def region_center(reg: dict[str, Any]) -> tuple[float, float]:
                b = reg["bounds"]
                return (
                    placement["x"] + (b["x"] + 0.5 * b["w"]) * placement["w"],
                    placement["y"] + (b["y"] + 0.5 * b["h"]) * placement["h"],
                )

            def dist_to_region(reg: dict[str, Any], box: dict[str, float]) -> float:
                rcx, rcy = region_center(reg)
                bcx = float(box["x"]) + 0.5 * float(box["w"])
                bcy = float(box["y"]) + 0.5 * float(box["h"])
                return math.hypot(rcx - bcx, rcy - bcy)

            def find_owned_box(sample: dict[str, Any]) -> dict[str, Any] | None:
                tboxes = sample.get("textBoxes") or []
                exact_matches = [
                    tb
                    for tb in tboxes
                    if isinstance(tb, dict)
                    and isinstance(tb.get("box"), dict)
                    and card_norm(tb.get("text")) == target_norm
                    and box_contains(placement, tb["box"], tolerance=10.0)
                ]
                if not exact_matches and len(peers) == 1:
                    merged = match_text_boxes(tboxes, region["text"], container=placement, container_tolerance=10.0)
                    if merged is not None:
                        exact_matches = [merged]

                owned = [
                    tb
                    for tb in exact_matches
                    if min(peers, key=lambda r: dist_to_region(r, tb["box"])) is region
                ]
                if not owned:
                    return None
                owned.sort(key=lambda tb: dist_to_region(region, tb["box"]))
                return owned[0]

            r_start = int(region["showStartFrame"])
            r_end = int(region["showEndFrame"])

            if r_start > c_start:
                leak_frame = r_start - 1
                if leak_frame in frame_map and c_start <= leak_frame < c_end:
                    leaked = find_owned_box(frame_map[leak_frame])
                    if leaked is not None:
                        failures.append(
                            {
                                "frame": leak_frame,
                                "role": "cardText",
                                "cardId": card["id"],
                                "regionId": region["id"],
                                "text": region["text"],
                                "box": leaked["box"],
                                "reason": "premature_card_text_reveal",
                            }
                        )

            vis_lo = max(c_start, r_start)
            vis_hi = min(c_end, r_end)
            vis_mid = (vis_lo + vis_hi - 1) // 2
            if vis_mid in frame_map and vis_lo <= vis_mid < vis_hi:
                probe_frames = [vis_mid]
            else:
                probe_frames = [f for f in frames if vis_lo <= f < vis_hi][:1]

            for vf in probe_frames:
                sample = frame_map[vf]
                found = find_owned_box(sample)
                if found is None:
                    pending.append(
                        {
                            "frame": vf,
                            "role": "cardText",
                            "cardId": card["id"],
                            "regionId": region["id"],
                            "text": region["text"],
                            "reason": "unmatched_expected_text",
                        }
                    )
                    continue

                box = found["box"]
                b = region["bounds"]
                expected_box = {
                    "x": round(placement["x"] + b["x"] * placement["w"], 2),
                    "y": round(placement["y"] + b["y"] * placement["h"], 2),
                    "w": round(b["w"] * placement["w"], 2),
                    "h": round(b["h"] * placement["h"], 2),
                }
                row = {
                    "frame": vf,
                    "role": "cardText",
                    "cardId": card["id"],
                    "regionId": region["id"],
                    "text": region["text"],
                    "matchedText": found.get("text", region["text"]),
                    "box": box,
                    "expectedBox": expected_box,
                    "confidence": float(found.get("confidence", 1.0)),
                }
                checks.append(row)

                if out_of_safe_zone(box):
                    failures.append(
                        {
                            **row,
                            "safeX": [safe_left, safe_right],
                            "reason": "text_outside_safe_margin",
                        }
                    )
                if region.get("hasExplicitBounds") and not box_contains(expected_box, box, tolerance=12.0):
                    failures.append(
                        {
                            **row,
                            "reason": "card_text_outside_region_bounds",
                        }
                    )
                if not speaker_covered(vf):
                    for face in sample.get("faces") or []:
                        face_box = face.get("box")
                        if isinstance(face_box, dict) and boxes_overlap(box, face_box):
                            failures.append(
                                {
                                    **row,
                                    "face": face_box,
                                    "reason": "caption_overlaps_face",
                                }
                            )

    status = "fail" if failures else ("pending" if pending else "pass")
    return {
        "status": status,
        "width": width,
        "height": height,
        "safeMarginXRatio": safe_margin_x_ratio,
        "safeX": [safe_left, safe_right],
        "sampledFrames": frames,
        "checks": checks,
        "failures": failures,
        "pending": pending,
    }


def probe_video_geometry(video_path: Path, ffprobe_bin: str, fallback_fps: float) -> tuple[int, int, float, int]:
    completed = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate,nb_frames:format=duration",
            "-of",
            "json",
            str(video_path),
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    info = json.loads(completed.stdout)
    streams = info.get("streams") or []
    if not streams:
        raise RuntimeError(f"no video stream found in {video_path}")
    stream = streams[0]
    width = int(stream["width"])
    height = int(stream["height"])

    fps = fallback_fps
    rate_str = stream.get("avg_frame_rate")
    if isinstance(rate_str, str) and "/" in rate_str:
        num, den = rate_str.split("/", 1)
        if float(den) > 0 and float(num) > 0:
            fps = float(num) / float(den)

    nb_frames_raw = stream.get("nb_frames")
    if nb_frames_raw and str(nb_frames_raw).isdigit() and int(nb_frames_raw) > 0:
        total_frames = int(nb_frames_raw)
    else:
        duration = float(info.get("format", {}).get("duration") or 0.0)
        total_frames = max(1, int(round(duration * fps)))
    return width, height, fps, total_frames


def extract_exact_frames_png(
    video_path: Path,
    frames: list[int],
    dest_dir: Path,
    ffmpeg_bin: str,
) -> list[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    if not frames:
        return []
    select_expr = "+".join(f"eq(n\\,{frame_idx})" for frame_idx in frames)
    pattern = dest_dir / "sample_%05d.png"
    cmd = [
        ffmpeg_bin,
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(video_path),
        "-vf",
        f"select={select_expr}",
        "-fps_mode",
        "passthrough",
        "-y",
        str(pattern),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    extracted = sorted(p for p in dest_dir.glob("sample_*.png") if not p.name.startswith("."))
    if len(extracted) != len(frames):
        raise RuntimeError(f"expected {len(frames)} extracted PNG frames, got {len(extracted)}")
    return extracted


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_path = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True, help="Encoded video path")
    parser.add_argument("--output", type=Path, required=True, help="Output JSON report path")
    parser.add_argument("--captions", type=Path, default=None, help="Optional captions.json, timeline.json, or .srt")
    parser.add_argument("--cards", type=Path, default=None, help="Optional cards.json")
    parser.add_argument("--fps", type=float, default=30.0, help="Fallback frame rate when timestamps are in seconds")
    parser.add_argument("--safe-margin-x-ratio", type=float, default=0.05, help="Horizontal safe margin ratio (default 0.05)")
    parser.add_argument("--max-cues", type=int, default=40, help="Maximum evenly subsampled caption cues to inspect")
    parser.add_argument("--ffmpeg", type=str, default="ffmpeg", help="ffmpeg executable")
    parser.add_argument("--ffprobe", type=str, default="ffprobe", help="ffprobe executable")
    parser.add_argument("--swiftc", type=str, default=None, help="swiftc executable")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    video_path = args.video.expanduser().resolve()
    output_path = args.output.expanduser().resolve()
    if not video_path.is_file():
        print(f"error: video does not exist: {video_path}", file=sys.stderr)
        return 2

    ffmpeg_bin = resolve_tool("ffmpeg", args.ffmpeg)
    ffprobe_bin = resolve_tool("ffprobe", args.ffprobe)

    video_sha = sha256(video_path)
    width, height, detected_fps, total_frames = probe_video_geometry(video_path, ffprobe_bin, args.fps)
    effective_fps = args.fps if args.fps > 0 else detected_fps

    cues: list[dict[str, Any]] = []
    captions_sha: str | None = None
    if args.captions:
        cap_path = args.captions.expanduser().resolve()
        if not cap_path.is_file():
            print(f"error: captions file does not exist: {cap_path}", file=sys.stderr)
            return 2
        captions_sha = sha256(cap_path)
        cues = parse_captions(cap_path, effective_fps)

    cards: list[dict[str, Any]] = []
    cards_sha: str | None = None
    if args.cards:
        cards_path = args.cards.expanduser().resolve()
        if not cards_path.is_file():
            print(f"error: cards file does not exist: {cards_path}", file=sys.stderr)
            return 2
        cards_sha = sha256(cards_path)
        raw_cards = json.loads(cards_path.read_text(encoding="utf-8-sig"))
        cards = normalize_cards(raw_cards, fps=effective_fps, width=width, height=height)

    frames, selected_cues = select_sample_frames(total_frames, cues, cards, max_cues=args.max_cues)

    with tempfile.TemporaryDirectory(prefix="encoded-vision-qc-") as tmp:
        tmp_dir = Path(tmp)
        frames_dir = tmp_dir / "frames"
        ocr_json_path = tmp_dir / "ocr.json"
        if frames:
            extract_exact_frames_png(video_path, frames, frames_dir, ffmpeg_bin)
            ocr_payload = run_vision_ocr(frames_dir, ocr_json_path, swiftc_bin=args.swiftc)
            samples = ocr_payload.get("samples") or []
        else:
            samples = []

    if video_sha != sha256(video_path):
        raise RuntimeError("video changed during encoded vision check")

    report = inspect_encoded_vision(
        frames=frames,
        samples=samples,
        width=width,
        height=height,
        cues=selected_cues,
        cards=cards,
        safe_margin_x_ratio=args.safe_margin_x_ratio,
    )
    report["inputs"] = {
        "videoPath": str(video_path),
        "videoSha256": video_sha,
        "captionsPath": str(args.captions.expanduser().resolve()) if args.captions else None,
        "captionsSha256": captions_sha,
        "cardsPath": str(args.cards.expanduser().resolve()) if args.cards else None,
        "cardsSha256": cards_sha,
        "fps": effective_fps,
        "detectedFps": detected_fps,
        "totalFrames": total_frames,
    }
    report["scope"] = (
        "encoded pixel OCR, safe-zone, face-overlap, and delayed card-reveal geometry only; "
        "unmatched expected text stays pending and never passes silently"
    )

    atomic_write_json(output_path, report)
    summary = {
        "status": report["status"],
        "sampledFrames": len(frames),
        "checks": len(report["checks"]),
        "failures": len(report["failures"]),
        "pending": len(report["pending"]),
    }
    print(json.dumps(summary, ensure_ascii=False))
    if report["status"] == "fail":
        return 2
    if report["status"] == "pending":
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
