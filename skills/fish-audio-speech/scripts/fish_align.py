#!/usr/bin/env python3
"""Deterministic offline caption alignment against Fish Audio STT JSON."""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import math
import re
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_STT_MODEL = "fish-transcribe-1"
OUTPUT_PROVIDER = "fish.audio"
WHISPER_MARKERS = ("tokens", "avg_logprob", "compression_ratio", "no_speech_prob")
ORDINARY_PAUSE_MARKS = frozenset({"，", ",", "。", "．", "."})
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
ENUM_BOUNDARY_RE = re.compile(r"(?:^、|、$|、\s*、)")

URL_RE = re.compile(r"https?://[^\s\u3000，。！？；、]+", re.IGNORECASE)
DOMAIN_OR_DOTTED_RE = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+(?:/[^\s\u3000，。！？；、]*)?")
ABBREV_MULTI_DOT_RE = re.compile(r"(?<![A-Za-z0-9_])(?:[A-Za-z]\.){2,}")
ABBREV_CORP_RE = re.compile(r"(?<![A-Za-z0-9_])(?:Inc|Ltd|Corp|Co|Jr|Sr)\.")
THOUSANDS_NUMBER_RE = re.compile(
    r"(?<![0-9０-９])[0-9０-９]{1,3}(?:[,，][0-9０-９]{3})+(?:[.．][0-9０-９]+)?(?![0-9０-９])"
)
DECIMAL_CHAIN_RE = re.compile(r"[0-9０-９]+(?:[.．][0-9０-９]+)+")
LEADING_DOT_DECIMAL_RE = re.compile(r"[.．][0-9０-９]+")
ENGLISH_COMMA_LIST_RE = re.compile(r"[A-Za-z]+(?:,\s*[A-Za-z]+)+")


@dataclass(frozen=True, slots=True)
class ValidatedStt:
    model: str
    duration: float
    language_code: str
    reference_text: str
    segments: list[dict[str, Any]]
    audio_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class DraftCueInput:
    id: str
    raw_text: str
    audio_start_sec: float
    audio_end_sec: float


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _reject_whisper_keys(mapping: dict[str, Any], location: str) -> None:
    found = [key for key in WHISPER_MARKERS if key in mapping]
    if found:
        joined = ", ".join(found)
        raise ValueError(f"Whisper-specific fields rejected at {location}: {joined}")


def _validate_segment_list(raw_segments: Any, location: str) -> list[dict[str, Any]]:
    if not isinstance(raw_segments, list):
        raise ValueError(f"{location} must be a list")
    validated: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_segments):
        seg_loc = f"{location}[{idx}]"
        if not isinstance(item, dict):
            raise ValueError(f"{seg_loc} must be an object")
        _reject_whisper_keys(item, seg_loc)
        start = item.get("start")
        end = item.get("end")
        text = item.get("text")
        if not _is_finite_number(start) or not _is_finite_number(end):
            raise ValueError(f"{seg_loc} requires finite numeric start and end")
        if float(start) < 0 or float(end) < 0:
            raise ValueError(f"{seg_loc} has negative timestamp")
        if not isinstance(text, str):
            raise ValueError(f"{seg_loc} requires string text")
        validated.append(item)
    return validated


def validate_fish_stt_payload(
    stt: Any,
    *,
    allow_model: str | None = None,
) -> ValidatedStt:
    if not isinstance(stt, dict):
        raise ValueError("Fish STT payload must be a JSON object")
    _reject_whisper_keys(stt, "root")

    if "segments" in stt and stt["segments"] is not None:
        _validate_segment_list(stt["segments"], "segments")
    if "words" in stt and stt["words"] is not None:
        if not isinstance(stt["words"], list):
            raise ValueError("words must be a list when present")
        for idx, word in enumerate(stt["words"]):
            if isinstance(word, dict):
                _reject_whisper_keys(word, f"words[{idx}]")

    for empty_field in ("failures", "skipped_chunks"):
        if empty_field in stt:
            value = stt[empty_field]
            if not isinstance(value, list) or len(value) > 0:
                raise ValueError(f"Fish STT {empty_field} must be empty, got {value!r}")

    expected_model = allow_model.strip() if isinstance(allow_model, str) and allow_model.strip() else DEFAULT_STT_MODEL
    has_raw_responses = "raw_responses" in stt and stt["raw_responses"] is not None

    if "model" in stt or has_raw_responses:
        actual_model = stt.get("model")
        if not isinstance(actual_model, str) or actual_model != expected_model:
            raise ValueError(f"Fish STT model must be {expected_model!r}, got {actual_model!r}")
        resolved_model = actual_model
    else:
        resolved_model = expected_model

    if allow_model is None and "provider" in stt and stt["provider"] is not None:
        if stt["provider"] not in {"fish-audio", "fish.audio"}:
            raise ValueError(f"Fish STT provider must be fish-audio or fish.audio, got {stt['provider']!r}")

    duration_raw = stt.get("duration")
    if not _is_finite_number(duration_raw) or float(duration_raw) <= 0:
        raise ValueError(f"Fish STT duration must be a positive number, got {duration_raw!r}")
    duration = float(duration_raw)

    absolute: list[dict[str, Any]] = []
    language_code = ""

    if has_raw_responses:
        raw_chunks = stt["raw_responses"]
        if not isinstance(raw_chunks, list) or not raw_chunks:
            raise ValueError("Fish STT raw_responses must be a non-empty list")
        covered_until = -1.0
        prev_chunk_start = -1.0
        for chunk_idx, chunk in enumerate(raw_chunks):
            chunk_loc = f"raw_responses[{chunk_idx}]"
            if not isinstance(chunk, dict):
                raise ValueError(f"{chunk_loc} must be an object")
            _reject_whisper_keys(chunk, chunk_loc)
            start_offset = chunk.get("start")
            if not _is_finite_number(start_offset) or float(start_offset) < 0:
                raise ValueError(f"{chunk_loc}.start must be a non-negative number")
            base = float(start_offset)
            if base < prev_chunk_start - 1e-6:
                raise ValueError(f"{chunk_loc}.start rewinds from {prev_chunk_start} to {base}")
            prev_chunk_start = base

            body = chunk.get("response")
            if not isinstance(body, dict):
                raise ValueError(f"{chunk_loc}.response must be an object")
            _reject_whisper_keys(body, f"{chunk_loc}.response")
            for required_key in ("duration", "language_code", "segments"):
                if required_key not in body:
                    raise ValueError(f"{chunk_loc}.response missing required field {required_key!r}")
            if not _is_finite_number(body["duration"]) or float(body["duration"]) < 0:
                raise ValueError(f"{chunk_loc}.response.duration must be non-negative")
            chunk_lang = body["language_code"]
            if not isinstance(chunk_lang, str) or not chunk_lang.strip():
                raise ValueError(f"{chunk_loc}.response.language_code must be a non-empty string")
            if not language_code:
                language_code = chunk_lang.strip()

            chunk_segments = _validate_segment_list(body["segments"], f"{chunk_loc}.response.segments")
            chunk_last_raw_end = covered_until
            chunk_kept_zero_end = False
            for seg_idx, seg in enumerate(chunk_segments):
                raw_start = base + float(seg["start"])
                raw_end = base + float(seg["end"])
                if raw_start < covered_until - 1e-6:
                    continue
                start = max(absolute[-1]["start"], raw_start) if absolute else raw_start
                if raw_end <= start:
                    end = start + 0.08
                    chunk_kept_zero_end = True
                else:
                    end = raw_end
                    chunk_kept_zero_end = False
                absolute.append({"start": round(start, 6), "end": round(end, 6), "text": seg["text"]})
                covered_until = max(covered_until, raw_end if raw_end > raw_start else raw_start)
                chunk_last_raw_end = covered_until
            if chunk_kept_zero_end and chunk_last_raw_end >= 0:
                covered_until = max(covered_until, chunk_last_raw_end + 1e-4)
    else:
        for required_key in ("language_code", "segments"):
            if required_key not in stt:
                raise ValueError(f"Single-chunk Fish STT JSON missing required field {required_key!r}")
        raw_lang = stt["language_code"]
        if not isinstance(raw_lang, str) or not raw_lang.strip():
            raise ValueError("Single-chunk Fish STT language_code must be a non-empty string")
        language_code = raw_lang.strip()
        single_segments = _validate_segment_list(stt["segments"], "segments")
        covered_until = -1.0
        for seg_idx, seg in enumerate(single_segments):
            raw_start = float(seg["start"])
            raw_end = float(seg["end"])
            if raw_start < covered_until - 1e-6:
                raise ValueError(f"segments[{seg_idx}] rewinds from {covered_until} to {raw_start}")
            start = max(absolute[-1]["start"], raw_start) if absolute else raw_start
            end = start + 0.08 if raw_end <= start else raw_end
            absolute.append({"start": round(start, 6), "end": round(end, 6), "text": seg["text"]})
            covered_until = max(covered_until, raw_end if raw_end > raw_start else raw_start)

    if not absolute:
        raise ValueError("Fish STT payload produced zero usable segments")

    starts = [seg["start"] for seg in absolute]
    if starts != sorted(starts):
        raise ValueError("Rebased Fish STT segment starts are not monotonic")

    ref_text_raw = stt.get("text") if isinstance(stt.get("text"), str) else stt.get("asr_text")
    reference_text = ref_text_raw if isinstance(ref_text_raw, str) else ""

    embedded_sha: str | None = None
    for sha_key in ("audioSha256", "audio_sha256"):
        candidate = stt.get(sha_key)
        if isinstance(candidate, str) and SHA256_RE.match(candidate.strip()):
            embedded_sha = candidate.strip().lower()
            break

    return ValidatedStt(
        model=resolved_model,
        duration=duration,
        language_code=language_code,
        reference_text=reference_text,
        segments=absolute,
        audio_sha256=embedded_sha,
    )


def build_absolute_segments(
    stt: dict[str, Any],
    *,
    allow_model: str | None = None,
) -> list[dict[str, Any]]:
    return validate_fish_stt_payload(stt, allow_model=allow_model).segments


def _is_punct_or_space(ch: str) -> bool:
    return ch.isspace() or unicodedata.category(ch).startswith("P")


def _enumeration_signature(value: str) -> tuple[str, list[int], list[int], list[int]]:
    plain_chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    separators: list[int] = []
    for idx, ch in enumerate(value):
        if _is_punct_or_space(ch):
            if ch == "、":
                separators.append(len(plain_chars))
        else:
            plain_chars.append(ch)
            starts.append(idx)
            ends.append(idx + 1)
    return "".join(plain_chars), starts, ends, separators


def _protected_punctuation_offsets(text: str) -> set[int]:
    protected: set[int] = set()

    for match in URL_RE.finditer(text):
        token = re.sub(r"[.,，。．]+$", "", match.group(0))
        protected.update(range(match.start(), match.start() + len(token)))

    for match in DOMAIN_OR_DOTTED_RE.finditer(text):
        token = match.group(0)
        if "/" in token:
            token = re.sub(r"[.,，。．]+$", "", token)
        protected.update(range(match.start(), match.start() + len(token)))

    for pattern in (ABBREV_MULTI_DOT_RE, ABBREV_CORP_RE, THOUSANDS_NUMBER_RE, DECIMAL_CHAIN_RE, ENGLISH_COMMA_LIST_RE):
        for match in pattern.finditer(text):
            protected.update(range(match.start(), match.end()))

    for match in LEADING_DOT_DECIMAL_RE.finditer(text):
        at = match.start()
        if at == 0 or not (text[at - 1].isalpha() or text[at - 1].isnumeric()):
            protected.update(range(match.start(), match.end()))

    return protected


def _assert_enumeration_integrity(text: str, *, reference_text: str | None = None) -> None:
    stripped = text.strip()
    if ENUM_BOUNDARY_RE.search(stripped):
        raise ValueError(f"Invalid Chinese enumeration mark '、' boundary or repetition in cue: {stripped!r}")
    if not reference_text:
        return
    src_plain, src_starts, src_ends, src_seps = _enumeration_signature(reference_text)
    if not src_seps:
        return
    cue_plain, _, _, cue_seps = _enumeration_signature(stripped)
    if not cue_plain:
        return
    at = src_plain.find(cue_plain)
    if at < 0 or src_plain.find(cue_plain, at + 1) >= 0:
        return
    excerpt = reference_text[src_starts[at] : src_ends[at + len(cue_plain) - 1]]
    _, _, _, excerpt_seps = _enumeration_signature(excerpt)
    missing = [pos for pos in excerpt_seps if 0 < pos < len(cue_plain) and pos not in cue_seps]
    if missing:
        raise ValueError(
            f"Dropped Chinese enumeration mark '、' in cue {stripped!r} compared to source {excerpt!r}"
        )


def clean_chinese_caption(value: str, *, reference_text: str | None = None) -> str:
    raw = str(value or "").strip()
    _assert_enumeration_integrity(raw, reference_text=reference_text)
    protected = _protected_punctuation_offsets(raw)
    cleaned_chars = [
        ch
        for idx, ch in enumerate(raw)
        if not (ch in ORDINARY_PAUSE_MARKS and idx not in protected)
    ]
    cleaned = "".join(cleaned_chars).strip()
    _assert_enumeration_integrity(cleaned, reference_text=raw)
    if reference_text:
        _assert_enumeration_integrity(cleaned, reference_text=reference_text)
    return cleaned


def format_srt_timestamp(seconds: float) -> str:
    clamped = max(0.0, float(seconds))
    ms_total = int(round(clamped * 1000))
    hours = ms_total // 3_600_000
    rem = ms_total % 3_600_000
    minutes = rem // 60_000
    rem %= 60_000
    secs = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def render_srt(cues: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for cue in cues:
        blocks.append(
            f"{cue['index']}\n"
            f"{format_srt_timestamp(cue['startSec'])} --> {format_srt_timestamp(cue['endSec'])}\n"
            f"{cue['text']}\n"
        )
    return "\n".join(blocks) + ("\n" if blocks else "")


def render_review_tsv(cues: list[dict[str, Any]], excerpts: list[str]) -> str:
    lines = ["index\tid\tstartSec\tendSec\ttext\tsttExcerpt\tstatus"]
    for cue, excerpt in zip(cues, excerpts):
        clean_id = str(cue["id"]).replace("\t", " ").replace("\n", " ").replace("\r", " ")
        clean_text = str(cue["text"]).replace("\t", " ").replace("\n", " ").replace("\r", " ")
        clean_excerpt = excerpt.replace("\t", " ").replace("\n", " ").replace("\r", " ")
        lines.append(
            f"{cue['index']}\t{clean_id}\t{cue['startSec']:.3f}\t{cue['endSec']:.3f}\t"
            f"{clean_text}\t{clean_excerpt}\tPENDING"
        )
    return "\n".join(lines) + "\n"


def _normalize_match_chars(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def align_script_lines(
    lines: list[str],
    validated: ValidatedStt,
    *,
    fps: int = 30,
    lead_sec: float = 0.06,
    tail_sec: float = 0.10,
    min_duration_sec: float = 0.60,
    clean_punctuation: bool = True,
    reference_text: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    if fps <= 0:
        raise ValueError("fps must be positive")
    if lead_sec < 0 or tail_sec < 0 or min_duration_sec <= 0:
        raise ValueError("lead_sec and tail_sec must be non-negative and min_duration_sec must be positive")

    non_empty = [line.strip() for line in lines if isinstance(line, str) and line.strip()]
    if not non_empty:
        raise ValueError("Script file contains no non-empty lines")

    stt_chars: list[str] = []
    char_to_seg: list[int] = []
    for seg_idx, seg in enumerate(validated.segments):
        for ch in _normalize_match_chars(seg["text"]):
            stt_chars.append(ch)
            char_to_seg.append(seg_idx)
    if not stt_chars:
        raise ValueError("Fish STT segments contain no alphanumeric characters to anchor against")

    norm_lines = [_normalize_match_chars(row) for row in non_empty]
    for idx, norm in enumerate(norm_lines, start=1):
        if not norm:
            raise ValueError(f"Script line {idx} has no matchable characters: {non_empty[idx - 1]!r}")

    matcher = difflib.SequenceMatcher(None, "".join(norm_lines), "".join(stt_chars), autojunk=False)
    anchors = {a + k: b + k for a, b, size in matcher.get_matching_blocks() for k in range(size)}
    opcodes = matcher.get_opcodes()

    effective_ref = reference_text if reference_text is not None else validated.reference_text
    anchored_spans: list[tuple[int, int, str, str]] = []
    cursor = 0
    for idx, (raw_line, norm_line) in enumerate(zip(non_empty, norm_lines), start=1):
        span_end = cursor + len(norm_line)
        hits = [anchors[pos] for pos in range(cursor, span_end) if pos in anchors]
        if hits:
            s_tok_idx = char_to_seg[hits[0]]
            e_tok_idx = char_to_seg[hits[-1]]
        else:
            fallback_chars: list[int] = []
            for tag, i1, i2, j1, j2 in opcodes:
                if i2 <= cursor or i1 >= span_end or j1 >= j2:
                    continue
                if tag in {"replace", "equal"} and i2 > i1:
                    rel_start = max(0.0, (max(cursor, i1) - i1) / (i2 - i1))
                    rel_end = min(1.0, (min(span_end, i2) - i1) / (i2 - i1))
                    sub_j1 = j1 + int(math.floor(rel_start * (j2 - j1)))
                    sub_j2 = max(sub_j1 + 1, j1 + int(math.ceil(rel_end * (j2 - j1))))
                    fallback_chars.extend(range(min(sub_j1, j2 - 1), min(sub_j2, j2)))
            if not fallback_chars:
                raise ValueError(f"Script line {idx} could not be anchored to Fish STT tokens: {raw_line!r}")
            s_tok_idx = char_to_seg[fallback_chars[0]]
            e_tok_idx = char_to_seg[fallback_chars[-1]]

        display_text = (
            clean_chinese_caption(raw_line, reference_text=effective_ref)
            if clean_punctuation
            else raw_line
        )
        if not display_text:
            raise ValueError(f"Script line {idx} became empty after punctuation cleaning: {raw_line!r}")
        anchored_spans.append((s_tok_idx, e_tok_idx, raw_line, display_text))
        cursor = span_end

    min_step = round(1.0 / fps, 6)
    starts_sec: list[float] = []
    for i, (s_tok_idx, e_tok_idx, _, _) in enumerate(anchored_spans):
        stt_start = float(validated.segments[s_tok_idx]["start"])
        candidate = max(0.0, stt_start - lead_sec)
        if i > 0:
            prev_stt_end = float(validated.segments[anchored_spans[i - 1][1]]["end"])
            if stt_start >= prev_stt_end:
                candidate = max(prev_stt_end, candidate)
            if candidate <= starts_sec[i - 1]:
                candidate = starts_sec[i - 1] + min_step
        starts_sec.append(candidate)

    total_duration = max(validated.duration, float(validated.segments[-1]["end"]) + tail_sec)
    cues: list[dict[str, Any]] = []
    excerpts: list[str] = []

    for i, (s_tok_idx, e_tok_idx, raw_line, display_text) in enumerate(anchored_spans):
        stt_start = float(validated.segments[s_tok_idx]["start"])
        stt_end = float(validated.segments[e_tok_idx]["end"])
        start_sec = starts_sec[i]
        next_start = starts_sec[i + 1] if i + 1 < len(anchored_spans) else total_duration
        desired_end = max(stt_end + tail_sec, start_sec + min_duration_sec)
        end_sec = min(next_start, desired_end)
        if end_sec <= start_sec:
            raise ValueError(f"Cue L{i + 1:02d} collapsed to non-positive duration ({start_sec:.4f}..{end_sec:.4f})")

        start_frame = max(0, int(math.floor(round(start_sec * fps, 6))))
        if i > 0 and start_frame <= cues[i - 1]["endFrame"]:
            start_frame = cues[i - 1]["endFrame"] + 1
        end_frame = max(start_frame, int(math.floor(round(end_sec * fps, 6))))
        if i + 1 < len(anchored_spans):
            next_start_frame = max(start_frame + 1, int(math.floor(round(next_start * fps, 6))))
            end_frame = min(end_frame, next_start_frame - 1)

        cues.append(
            {
                "id": f"L{i + 1:02d}",
                "index": i + 1,
                "text": display_text,
                "rawText": raw_line,
                "startSec": round(start_sec, 4),
                "endSec": round(end_sec, 4),
                "startFrame": start_frame,
                "endFrame": end_frame,
                "sttStartSec": round(stt_start, 4),
                "sttEndSec": round(stt_end, 4),
                "sttStartToken": validated.segments[s_tok_idx]["text"],
                "sttEndToken": validated.segments[e_tok_idx]["text"],
            }
        )
        excerpts.append("".join(seg["text"] for seg in validated.segments[s_tok_idx : e_tok_idx + 1]))

    return cues, excerpts


def _parse_draft_timeline(payload: Any) -> tuple[list[DraftCueInput], float | None, int | None]:
    raw_lines: list[Any]
    total_duration_sec: float | None = None
    total_frames: int | None = None

    if isinstance(payload, list):
        raw_lines = payload
    elif isinstance(payload, dict):
        if "totalDurationSec" in payload and payload["totalDurationSec"] is not None:
            if not _is_finite_number(payload["totalDurationSec"]) or float(payload["totalDurationSec"]) <= 0:
                raise ValueError("Draft timeline totalDurationSec must be a positive number")
            total_duration_sec = float(payload["totalDurationSec"])
        if "totalFrames" in payload and payload["totalFrames"] is not None:
            if not isinstance(payload["totalFrames"], int) or isinstance(payload["totalFrames"], bool) or payload["totalFrames"] <= 0:
                raise ValueError("Draft timeline totalFrames must be a positive integer")
            total_frames = payload["totalFrames"]

        if isinstance(payload.get("scenes"), list):
            raw_lines = []
            for s_idx, scene in enumerate(payload["scenes"]):
                if not isinstance(scene, dict) or not isinstance(scene.get("lines"), list):
                    raise ValueError(f"Draft timeline scenes[{s_idx}] must contain a 'lines' list")
                raw_lines.extend(scene["lines"])
        elif isinstance(payload.get("lines"), list):
            raw_lines = payload["lines"]
        else:
            raise ValueError("Draft timeline object must contain 'scenes' or 'lines'")
    else:
        raise ValueError("Draft timeline JSON must be an object or array")

    if not raw_lines:
        raise ValueError("Draft timeline contains zero caption lines")

    parsed: list[DraftCueInput] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_lines, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Draft timeline line {idx} must be an object")
        cue_id = str(item.get("id") or f"L{idx:02d}").strip()
        if not cue_id:
            cue_id = f"L{idx:02d}"
        if cue_id in seen_ids:
            raise ValueError(f"Duplicate cue id in draft timeline: {cue_id!r}")
        seen_ids.add(cue_id)

        raw_text_val = item.get("caption") if "caption" in item and item["caption"] is not None else item.get("text")
        if not isinstance(raw_text_val, str) or not raw_text_val.strip():
            raise ValueError(f"Draft timeline cue {cue_id} requires non-empty 'caption' or 'text'")

        start_val = item.get("audioStartSec")
        end_val = item.get("audioEndSec")
        if not _is_finite_number(start_val) or not _is_finite_number(end_val):
            raise ValueError(f"Draft timeline cue {cue_id} requires numeric audioStartSec and audioEndSec")
        start_f = float(start_val)
        end_f = float(end_val)
        if start_f < 0 or end_f <= start_f:
            raise ValueError(f"Draft timeline cue {cue_id} has invalid range [{start_f}, {end_f}]")

        parsed.append(
            DraftCueInput(
                id=cue_id,
                raw_text=raw_text_val.strip(),
                audio_start_sec=start_f,
                audio_end_sec=end_f,
            )
        )
    return parsed, total_duration_sec, total_frames


def _snap_nearest_edge(target: float, edges: list[float], window: float) -> tuple[int | None, float | None]:
    best_idx: int | None = None
    best_delta: float | None = None
    for idx, edge in enumerate(edges):
        delta = edge - target
        if abs(delta) <= window and (best_delta is None or abs(delta) < abs(best_delta)):
            best_idx = idx
            best_delta = delta
    return best_idx, best_delta


def align_draft_timeline(
    draft_payload: Any,
    validated: ValidatedStt,
    *,
    fps: int = 30,
    lead_sec: float = 0.06,
    tail_sec: float = 0.10,
    snap_window_sec: float = 0.9,
    max_snap_delta_sec: float = 0.55,
    clean_punctuation: bool = True,
    reference_text: str | None = None,
) -> tuple[list[dict[str, Any]], list[str], float]:
    if fps <= 0:
        raise ValueError("fps must be positive")
    if lead_sec < 0 or tail_sec < 0 or snap_window_sec <= 0 or max_snap_delta_sec <= 0:
        raise ValueError("lead/tail must be non-negative and snap_window_sec/max_snap_delta_sec must be positive")

    draft_cues, draft_duration, total_frames = _parse_draft_timeline(draft_payload)
    if draft_duration is not None and abs(validated.duration - draft_duration) > max(1.0, snap_window_sec):
        raise ValueError(
            f"Fish STT duration ({validated.duration:.3f}s) disagrees with draft timeline ({draft_duration:.3f}s)"
        )

    seg_starts = [float(seg["start"]) for seg in validated.segments]
    seg_ends = [float(seg["end"]) for seg in validated.segments]
    effective_ref = reference_text if reference_text is not None else validated.reference_text

    cues: list[dict[str, Any]] = []
    excerpts: list[str] = []
    prev_stt_end = -1.0
    max_abs_delta = 0.0

    for idx, item in enumerate(draft_cues, start=1):
        s_idx, _ = _snap_nearest_edge(item.audio_start_sec, seg_starts, snap_window_sec)
        e_idx, _ = _snap_nearest_edge(item.audio_end_sec, seg_ends, snap_window_sec)
        if s_idx is None:
            raise ValueError(
                f"{item.id}: no Fish STT token start within {snap_window_sec}s of {item.audio_start_sec}"
            )
        if e_idx is None:
            raise ValueError(
                f"{item.id}: no Fish STT token end within {snap_window_sec}s of {item.audio_end_sec}"
            )
        if e_idx < s_idx:
            raise ValueError(f"{item.id}: snapped Fish STT end token precedes start token")

        snp_start = seg_starts[s_idx]
        snp_end = seg_ends[e_idx]
        if prev_stt_end > 0:
            snp_start = max(snp_start, prev_stt_end + 0.02)
        if snp_end <= snp_start:
            raise ValueError(f"{item.id}: snapped STT window [{snp_start:.4f}, {snp_end:.4f}] is empty")
        prev_stt_end = snp_end

        delta_start = abs(snp_start - item.audio_start_sec)
        delta_end = abs(snp_end - item.audio_end_sec)
        cue_max_delta = max(delta_start, delta_end)
        if cue_max_delta > max_snap_delta_sec + 1e-9:
            raise ValueError(
                f"{item.id}: Fish STT snap delta {cue_max_delta:.4f}s exceeds max {max_snap_delta_sec:.4f}s"
            )
        max_abs_delta = max(max_abs_delta, cue_max_delta)

        display_text = (
            clean_chinese_caption(item.raw_text, reference_text=effective_ref)
            if clean_punctuation
            else item.raw_text
        )
        if not display_text:
            raise ValueError(f"{item.id}: caption became empty after punctuation cleaning: {item.raw_text!r}")

        start_sec = max(0.0, snp_start - lead_sec)
        end_sec = min(max(validated.duration, snp_end), snp_end + tail_sec)
        start_frame = max(0, int(math.ceil(round(start_sec * fps, 6))))
        end_frame = max(start_frame, int(math.floor(round(end_sec * fps, 6))))
        if total_frames is not None and end_frame >= total_frames:
            spoken_end_frame = int(math.floor(round(snp_end * fps, 6)))
            if spoken_end_frame < total_frames:
                end_frame = total_frames - 1
                end_sec = min(end_sec, end_frame / fps)
            else:
                raise ValueError(f"{item.id}: spoken token end frame {spoken_end_frame} exceeds totalFrames {total_frames}")

        cues.append(
            {
                "id": item.id,
                "index": idx,
                "text": display_text,
                "rawText": item.raw_text,
                "startSec": round(start_sec, 4),
                "endSec": round(end_sec, 4),
                "startFrame": start_frame,
                "endFrame": end_frame,
                "sttStartSec": round(snp_start, 4),
                "sttEndSec": round(snp_end, 4),
                "sttStartToken": validated.segments[s_idx]["text"],
                "sttEndToken": validated.segments[e_idx]["text"],
            }
        )
        excerpts.append("".join(seg["text"] for seg in validated.segments[s_idx : e_idx + 1]))

    for i in range(len(cues) - 1):
        earliest_next_frame = cues[i]["endFrame"] + 1
        next_cue = cues[i + 1]
        if next_cue["startFrame"] < earliest_next_frame or next_cue["startSec"] < cues[i]["endSec"]:
            postponed_frame = max(next_cue["startFrame"], earliest_next_frame)
            postponed_sec = max(cues[i]["endSec"], postponed_frame / fps)
            postponed_frame = max(postponed_frame, int(math.ceil(round(postponed_sec * fps, 6))))
            postponed_sec = round(max(postponed_sec, postponed_frame / fps), 4)
            next_cue["startFrame"] = postponed_frame
            next_cue["startSec"] = postponed_sec
        if next_cue["startSec"] >= next_cue["endSec"] or next_cue["startFrame"] > next_cue["endFrame"]:
            raise ValueError(
                f"{next_cue['id']}: delaying startFrame to {next_cue['startFrame']} passed cue end ({next_cue['endFrame']})"
            )

    return cues, excerpts, round(max_abs_delta, 4)


def build_alignment_document(
    *,
    validated: ValidatedStt,
    cues: list[dict[str, Any]],
    fps: int,
    input_stt_sha256: str,
    audio_sha256: str | None,
    max_snap_delta_sec: float,
) -> dict[str, Any]:
    return {
        "version": 1,
        "provider": OUTPUT_PROVIDER,
        "model": validated.model,
        "fps": fps,
        "duration": round(validated.duration, 6),
        "inputSttSha256": input_stt_sha256,
        "audioSha256": audio_sha256,
        "maxSnapDeltaSec": round(max_snap_delta_sec, 4),
        "cues": cues,
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_text(path: Path, content: str, *, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise ValueError(f"output exists; use --overwrite to replace: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{path.name}.", suffix=".part", dir=path.parent, delete=False
        ) as temp_file:
            temp_name = temp_file.name
            temp_file.write(data)
        Path(temp_name).replace(path)
        temp_name = None
    finally:
        if temp_name:
            Path(temp_name).unlink(missing_ok=True)


def add_align_arguments(parser: argparse.ArgumentParser, *, subparser_mode: bool = False) -> None:
    parser.add_argument(
        "stt_json",
        nargs="?",
        help="Fish Audio STT raw JSON path (optional if --stt-json is passed)",
    )
    parser.add_argument("--stt-json", dest="stt_json_flag", help="Fish Audio STT raw JSON path")

    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--script", help="UTF-8 proofread lines file (one caption cue per non-empty line)")
    mode_group.add_argument("--draft-timeline", help="Draft Remotion timeline JSON path")

    parser.add_argument("--srt-output", help="Output UTF-8 SRT path")
    parser.add_argument("--json-output", help="Output frozen captions JSON path")
    parser.add_argument("--review-tsv", help="Optional human listening checklist TSV path")

    parser.add_argument("--fps", type=int, default=30, help="Timeline frame rate (default: 30)")
    parser.add_argument("--lead-sec", type=float, default=0.06, help="Caption lead-in before STT start (default: 0.06)")
    parser.add_argument("--tail-sec", type=float, default=0.10, help="Caption hold after STT end (default: 0.10)")
    parser.add_argument(
        "--min-duration-sec",
        type=float,
        default=0.60,
        help="Minimum cue duration in --script mode before next_start clamp (default: 0.60)",
    )
    parser.add_argument(
        "--snap-window-sec",
        type=float,
        default=0.9,
        help="Search window for nearest STT token edge in --draft-timeline mode (default: 0.9)",
    )
    parser.add_argument(
        "--max-snap-delta-sec",
        type=float,
        default=0.55,
        help="Maximum permitted snap drift in --draft-timeline mode (default: 0.55)",
    )
    parser.add_argument(
        "--clean-punctuation",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Clean Chinese ordinary pause commas/periods while protecting numbers/URLs/、 (default: on)",
    )
    parser.add_argument(
        "--allow-model",
        help=f"Explicitly permit an STT model other than {DEFAULT_STT_MODEL}",
    )
    parser.add_argument("--audio", help="Optional locked voiceover audio file to record audioSha256")
    parser.add_argument("--audio-sha256", help="Optional 64-hex SHA-256 of the locked voiceover audio")
    if subparser_mode:
        parser.add_argument("--overwrite", action="store_true", default=argparse.SUPPRESS)
    else:
        parser.add_argument("--overwrite", action="store_true")


def register_align_subparser(subparsers: Any) -> argparse.ArgumentParser:
    align_parser = subparsers.add_parser(
        "align",
        help="deterministically align script lines or draft timeline to Fish STT raw JSON offline",
    )
    add_align_arguments(align_parser, subparser_mode=True)
    return align_parser


def _resolve_align_paths(args: argparse.Namespace) -> Path:
    positional = getattr(args, "stt_json", None)
    flagged = getattr(args, "stt_json_flag", None)
    if positional and flagged and Path(positional).expanduser().resolve() != Path(flagged).expanduser().resolve():
        raise ValueError("pass either positional stt_json or --stt-json, not two different paths")
    chosen = flagged or positional
    if not chosen:
        raise ValueError("Fish STT raw JSON path is required (pass positional stt_json or --stt-json)")
    path = Path(chosen).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"STT JSON file does not exist: {path}")
    return path


def _resolve_audio_sha256(args: argparse.Namespace, validated: ValidatedStt) -> str | None:
    audio_path_arg = getattr(args, "audio", None)
    audio_sha_arg = getattr(args, "audio_sha256", None)
    if audio_path_arg and audio_sha_arg:
        raise ValueError("pass at most one of --audio or --audio-sha256")
    if audio_path_arg:
        audio_path = Path(audio_path_arg).expanduser().resolve()
        if not audio_path.is_file():
            raise ValueError(f"audio file does not exist: {audio_path}")
        return _sha256_file(audio_path)
    if audio_sha_arg:
        cleaned = audio_sha_arg.strip().lower()
        if not SHA256_RE.match(cleaned):
            raise ValueError("--audio-sha256 must be a 64-character hex SHA-256 digest")
        return cleaned
    return validated.audio_sha256


def run_align_cli(args: argparse.Namespace) -> int:
    try:
        if not (args.srt_output or args.json_output or args.review_tsv):
            raise ValueError("specify at least one output: --srt-output, --json-output, or --review-tsv")

        stt_path = _resolve_align_paths(args)
        stt_raw_bytes = stt_path.read_bytes()
        input_stt_sha256 = hashlib.sha256(stt_raw_bytes).hexdigest()
        try:
            stt_payload = json.loads(stt_raw_bytes.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid UTF-8 JSON in {stt_path}: {exc}") from exc

        validated = validate_fish_stt_payload(stt_payload, allow_model=args.allow_model)
        audio_sha256 = _resolve_audio_sha256(args, validated)
        overwrite = bool(getattr(args, "overwrite", False))

        output_targets = [
            Path(target).expanduser().resolve()
            for target in (args.srt_output, args.json_output, args.review_tsv)
            if target
        ]
        if len(set(output_targets)) != len(output_targets):
            raise ValueError("output paths (--srt-output, --json-output, --review-tsv) must be distinct")
        if not overwrite:
            for target in output_targets:
                if target.exists():
                    raise ValueError(f"output exists; use --overwrite to replace: {target}")

        if args.script:
            script_path = Path(args.script).expanduser().resolve()
            if not script_path.is_file():
                raise ValueError(f"script file does not exist: {script_path}")
            script_lines = script_path.read_text(encoding="utf-8-sig").splitlines()
            cues, excerpts = align_script_lines(
                script_lines,
                validated,
                fps=args.fps,
                lead_sec=args.lead_sec,
                tail_sec=args.tail_sec,
                min_duration_sec=args.min_duration_sec,
                clean_punctuation=args.clean_punctuation,
            )
            max_snap_delta = 0.0
            align_mode = "script"
        else:
            timeline_path = Path(args.draft_timeline).expanduser().resolve()
            if not timeline_path.is_file():
                raise ValueError(f"draft timeline file does not exist: {timeline_path}")
            try:
                draft_payload = json.loads(timeline_path.read_text(encoding="utf-8-sig"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"invalid UTF-8 JSON in {timeline_path}: {exc}") from exc
            cues, excerpts, max_snap_delta = align_draft_timeline(
                draft_payload,
                validated,
                fps=args.fps,
                lead_sec=args.lead_sec,
                tail_sec=args.tail_sec,
                snap_window_sec=args.snap_window_sec,
                max_snap_delta_sec=args.max_snap_delta_sec,
                clean_punctuation=args.clean_punctuation,
            )
            align_mode = "draft-timeline"

        if args.srt_output:
            srt_path = Path(args.srt_output).expanduser().resolve()
            _atomic_write_text(srt_path, render_srt(cues), overwrite=overwrite)

        if args.json_output:
            json_path = Path(args.json_output).expanduser().resolve()
            doc = build_alignment_document(
                validated=validated,
                cues=cues,
                fps=args.fps,
                input_stt_sha256=input_stt_sha256,
                audio_sha256=audio_sha256,
                max_snap_delta_sec=max_snap_delta,
            )
            _atomic_write_text(
                json_path,
                json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                overwrite=overwrite,
            )

        if args.review_tsv:
            tsv_path = Path(args.review_tsv).expanduser().resolve()
            _atomic_write_text(tsv_path, render_review_tsv(cues, excerpts), overwrite=overwrite)

    except (OSError, ValueError) as exc:
        print(f"align error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    print(
        f"OK mode=align source={align_mode} model={validated.model} cues={len(cues)} "
        f"tokens={len(validated.segments)} duration={validated.duration:.3f} "
        f"max_snap_delta={max_snap_delta:.4f}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    add_align_arguments(parser, subparser_mode=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_align_cli(args)


if __name__ == "__main__":
    raise SystemExit(main())
