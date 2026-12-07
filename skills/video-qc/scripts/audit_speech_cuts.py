#!/usr/bin/env python3
"""Audit speech-cut retained audio waveforms for timing offset, drift, and seam discontinuities without scipy."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np


VOICE_LOW_HZ = 250.0
VOICE_HIGH_HZ = 3800.0
TAPER_HZ = 30.0
DEFAULT_OFFSET_LIMIT_MS = 1000.0 / 30.0
DEFAULT_DRIFT_LIMIT_MS = 1000.0 / 30.0


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_ffmpeg(explicit: str | Path | None = None) -> str:
    if explicit:
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())
        found = shutil.which(str(explicit))
        if found:
            return found
        raise RuntimeError(f"ffmpeg executable not found: {explicit}")
    found = shutil.which("ffmpeg")
    if not found:
        raise RuntimeError("missing required tool: ffmpeg")
    return found


def decode_audio(
    path: Path,
    ffmpeg_bin: str = "ffmpeg",
    rate: int = 16000,
    start: float | None = None,
    duration: float | None = None,
) -> np.ndarray:
    ffmpeg = resolve_ffmpeg(ffmpeg_bin)
    trim: list[str] = []
    if start is not None:
        trim.extend(["-ss", f"{start:.6f}"])
    if duration is not None:
        trim.extend(["-t", f"{duration:.6f}"])
    cmd = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        *trim,
        "-ac",
        "1",
        "-ar",
        str(rate),
        "-f",
        "f32le",
        "-",
    ]
    completed = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    samples = np.frombuffer(completed.stdout, dtype="<f4").astype(np.float64)
    if samples.size == 0 or not np.isfinite(samples).all():
        raise ValueError(f"missing or non-finite decoded audio samples: {path}")
    return samples


def bandpass_voice_fft(
    samples: np.ndarray,
    rate: int = 16000,
    low_hz: float = VOICE_LOW_HZ,
    high_hz: float = VOICE_HIGH_HZ,
    taper_hz: float = TAPER_HZ,
) -> np.ndarray:
    n = samples.shape[0]
    if n == 0:
        return samples.copy()
    freqs = np.fft.rfftfreq(n, d=1.0 / float(rate))
    mask = np.zeros_like(freqs, dtype=np.float64)
    mask[(freqs >= low_hz) & (freqs <= high_hz)] = 1.0

    if taper_hz > 0.0:
        lo_start = max(0.0, low_hz - taper_hz)
        lo_band = (freqs > lo_start) & (freqs < low_hz)
        if np.any(lo_band):
            phase = (freqs[lo_band] - lo_start) / max(1e-9, low_hz - lo_start)
            mask[lo_band] = 0.5 * (1.0 - np.cos(np.pi * phase))

        nyquist = 0.5 * rate
        hi_end = min(nyquist, high_hz + taper_hz)
        hi_band = (freqs > high_hz) & (freqs < hi_end)
        if np.any(hi_band):
            phase = (freqs[hi_band] - high_hz) / max(1e-9, hi_end - high_hz)
            mask[hi_band] = 0.5 * (1.0 + np.cos(np.pi * phase))

    spectrum = np.fft.rfft(samples)
    return np.fft.irfft(spectrum * mask, n=n)


def correlate_valid_fft(y: np.ndarray, x: np.ndarray) -> np.ndarray:
    m = y.shape[0]
    n = x.shape[0]
    if m < n or n == 0:
        raise ValueError(f"correlate_valid_fft requires len(y) >= len(x) > 0, got {m} and {n}")
    out_len = m - n + 1
    fft_size = 1 << (m + n - 1).bit_length()
    fy = np.fft.rfft(y, n=fft_size)
    fx = np.fft.rfft(x, n=fft_size)
    corr = np.fft.irfft(fy * np.conj(fx), n=fft_size)
    return corr[:out_len]


def normalize_retained_mapping(mapping: dict[str, Any]) -> list[dict[str, float]]:
    if not isinstance(mapping, dict):
        raise ValueError("mapping JSON root must be an object")

    if isinstance(mapping.get("retained"), list):
        retained_raw = mapping["retained"]
        out: list[dict[str, float]] = []
        for entry in retained_raw:
            if not isinstance(entry, dict):
                raise ValueError("each retained item must be an object")
            out.append(
                {
                    "sourceStart": float(entry["sourceStart"]),
                    "sourceEnd": float(entry["sourceEnd"]),
                    "targetStart": float(entry["targetStart"]),
                    "targetEnd": float(entry["targetEnd"]),
                }
            )
        return out

    fps_raw = mapping.get("fps")
    if fps_raw is None and isinstance(mapping.get("timeline"), dict):
        fps_raw = mapping["timeline"].get("fps")
    fps = float(fps_raw or 30.0)
    if fps <= 0:
        raise ValueError(f"invalid fps in mapping: {fps}")

    if isinstance(mapping.get("keeps"), list):
        cursor = 0.0
        converted: list[dict[str, float]] = []
        for item in mapping["keeps"]:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                start_frame, end_frame = float(item[0]), float(item[1])
            elif isinstance(item, dict):
                sf = item.get("first", item.get("startFrame", item.get("start")))
                ef = item.get("stop", item.get("endFrame", item.get("end")))
                if sf is None or ef is None:
                    raise ValueError(f"unrecognized keeps object in mapping: {item}")
                start_frame, end_frame = float(sf), float(ef)
            else:
                raise ValueError(f"unrecognized keeps item in mapping: {item}")
            src_start = start_frame / fps
            src_end = end_frame / fps
            dur = src_end - src_start
            if dur <= 0:
                raise ValueError(f"non-positive keep duration: [{start_frame}, {end_frame}]")
            converted.append(
                {
                    "sourceStart": src_start,
                    "sourceEnd": src_end,
                    "targetStart": cursor,
                    "targetEnd": cursor + dur,
                }
            )
            cursor += dur
        return converted

    if isinstance(mapping.get("clips"), list):
        cursor = 0.0
        converted = []
        for clip in mapping["clips"]:
            if not isinstance(clip, dict) or "source_in" not in clip or "source_out" not in clip:
                raise ValueError(f"unrecognized clip item in mapping: {clip}")
            src_start = float(clip["source_in"])
            src_end = float(clip["source_out"])
            dur = src_end - src_start
            if dur <= 0:
                raise ValueError(f"non-positive clip duration: [{src_start}, {src_end}]")
            converted.append(
                {
                    "sourceStart": src_start,
                    "sourceEnd": src_end,
                    "targetStart": cursor,
                    "targetEnd": cursor + dur,
                }
            )
            cursor += dur
        return converted

    raise ValueError("mapping JSON must contain 'retained', 'keeps', or 'clips'")


def _effective_window_and_stride(
    min_seconds: float,
    window_seconds: float,
    stride_seconds: float,
    search_seconds: float,
    min_viable_window: float,
) -> tuple[float, float]:
    if min_seconds >= window_seconds + 2.0 * search_seconds:
        return window_seconds, stride_seconds
    eff_window_sec = max(min_viable_window, min(window_seconds, min_seconds - 2.0 * search_seconds))
    if eff_window_sec <= min_viable_window:
        eff_window_sec = max(min_viable_window, min_seconds * 0.6)
    eff_stride_sec = min(stride_seconds, max(0.2, eff_window_sec * 0.5))
    return eff_window_sec, eff_stride_sec


def analyze_alignment(
    reference: np.ndarray,
    rendered: np.ndarray,
    rate: int = 16000,
    window_seconds: float = 4.0,
    stride_seconds: float = 2.0,
    search_seconds: float = 0.4,
    allowed_offset_ms: float = DEFAULT_OFFSET_LIMIT_MS,
    allowed_drift_ms: float = DEFAULT_DRIFT_LIMIT_MS,
) -> dict[str, Any]:
    if rate < 8000 or window_seconds <= 0 or stride_seconds <= 0 or search_seconds <= 0:
        raise ValueError("invalid alignment parameters")
    if not np.isfinite(reference).all() or not np.isfinite(rendered).all():
        raise ValueError("non-finite audio samples")

    min_seconds = min(len(reference), len(rendered)) / float(rate)
    min_viable_window = 0.35
    if min_seconds < min_viable_window:
        return {
            "status": "pending",
            "reason": "audio_shorter_than_window",
            "windows": [],
            "listened": False,
            "wholeVideoAccepted": False,
        }

    eff_window_sec, eff_stride_sec = _effective_window_and_stride(
        min_seconds,
        window_seconds,
        stride_seconds,
        search_seconds,
        min_viable_window,
    )

    n = max(1, int(round(eff_window_sec * rate)))
    if min(len(reference), len(rendered)) < n:
        return {
            "status": "pending",
            "reason": "audio_shorter_than_window",
            "windows": [],
            "listened": False,
            "wholeVideoAccepted": False,
        }

    ref = bandpass_voice_fft(reference, rate=rate)
    actual = bandpass_voice_fft(rendered, rate=rate)

    last = len(ref) - n
    stride_samples = max(1, int(round(eff_stride_sec * rate)))
    starts = sorted(set(range(0, last + 1, stride_samples)) | {last})
    radius = max(1, int(round(search_seconds * rate)))

    rows: list[dict[str, Any]] = []
    for start in starts:
        end = start + n
        row: dict[str, Any] = {
            "referenceStartSeconds": start / float(rate),
            "referenceEndSeconds": end / float(rate),
        }
        if end > len(actual) + radius:
            rows.append({**row, "status": "fail", "reason": "rendered_speech_tail_missing"})
            continue

        x = ref[start:end].copy()
        rms = float(np.sqrt(np.mean(x * x)))
        row["referenceBandRms"] = rms
        x -= np.mean(x)
        energy = float(np.dot(x, x))
        if rms < 0.0003 or energy < 1e-8:
            rows.append({**row, "status": "pending", "reason": "reference_window_too_quiet"})
            continue

        lo = max(0, start - radius)
        hi = min(len(actual), end + radius)
        y = actual[lo:hi]
        if len(y) < n:
            rows.append({**row, "status": "fail", "reason": "rendered_speech_tail_missing"})
            continue

        c = correlate_valid_fft(y, x)
        sums = np.concatenate(([0.0], np.cumsum(y)))
        squares = np.concatenate(([0.0], np.cumsum(y * y)))
        local_sum = sums[n:] - sums[:-n]
        local_energy = squares[n:] - squares[:-n] - (local_sum * local_sum) / float(n)
        denom = np.sqrt(np.maximum(local_energy, 1e-20) * energy)
        rho = c / denom
        peak = int(np.argmax(rho))
        score = float(rho[peak])
        lag_ms = (lo + peak - start) * 1000.0 / float(rate)

        if score < 0.75:
            rows.append(
                {
                    **row,
                    "status": "pending",
                    "reason": "speech_match_unreliable",
                    "correlation": score,
                    "offsetMs": lag_ms,
                }
            )
        else:
            within_offset = abs(lag_ms) <= allowed_offset_ms
            rows.append(
                {
                    **row,
                    "status": "pass" if within_offset else "fail",
                    "correlation": score,
                    "offsetMs": lag_ms,
                    "reason": "within_offset_limit" if within_offset else "speech_offset_exceeds_limit",
                }
            )

    reliable = [item for item in rows if item.get("correlation", 0.0) >= 0.75]
    offsets = [float(item["offsetMs"]) for item in reliable]
    spread = (max(offsets) - min(offsets)) if offsets else None
    duration_diff = (len(rendered) - len(reference)) / float(rate)
    failures = [item for item in rows if item["status"] == "fail"]
    pending = [item for item in rows if item["status"] == "pending"]
    duration_ok = abs(duration_diff) <= 0.05
    drift_ok = spread is not None and spread <= allowed_drift_ms

    reasons: list[str] = []
    if failures:
        reasons.extend(sorted({str(item["reason"]) for item in failures}))
    if not duration_ok:
        reasons.append("duration_difference_exceeds_50ms")
    if spread is not None and not drift_ok:
        reasons.append("speech_drift_exceeds_limit")

    if failures or not duration_ok or (spread is not None and not drift_ok):
        status = "fail"
    elif pending or not offsets:
        status = "pending"
    else:
        status = "pass"

    return {
        "status": status,
        "reasons": reasons,
        "scope": "objective speech waveform timing only; no subjective listening, lip-sync, or breath-quality acceptance",
        "referenceSeconds": len(reference) / float(rate),
        "renderedSeconds": len(rendered) / float(rate),
        "durationDifferenceSeconds": duration_diff,
        "durationWithin50ms": duration_ok,
        "effectiveWindowSeconds": n / float(rate),
        "reliableWindows": len(reliable),
        "pendingWindows": len(pending),
        "failedWindows": len(failures),
        "offsetRangeMs": [min(offsets), max(offsets)] if offsets else None,
        "driftSpreadMs": spread,
        "allowedOffsetMs": allowed_offset_ms,
        "allowedDriftMs": allowed_drift_ms,
        "windows": rows,
        "listened": False,
        "wholeVideoAccepted": False,
    }


def audit_cuts(
    source: np.ndarray,
    actual: np.ndarray,
    retained: list[dict[str, float]],
    rate: int = 16000,
    allowed_offset_ms: float = DEFAULT_OFFSET_LIMIT_MS,
    allowed_drift_ms: float = DEFAULT_DRIFT_LIMIT_MS,
    allow_seam_warnings: bool = False,
) -> dict[str, Any]:
    if not retained:
        raise ValueError("missing retained spans")

    parts: list[np.ndarray] = []
    previous_source = 0.0
    monotonic_source = True
    target = 0.0
    tail_adjustments: list[dict[str, Any]] = []

    for span_index, span in enumerate(retained):
        a = float(span["sourceStart"])
        b = float(span["sourceEnd"])
        c = float(span["targetStart"])
        d = float(span["targetEnd"])
        if a < 0.0 or b <= a or abs(c - target) > 1e-3 or abs((d - c) - (b - a)) > 1e-3:
            raise ValueError(f"invalid retained source/target mapping at span {span_index}: {span}")
        if a < previous_source - 1e-6:
            monotonic_source = False

        lo = round(a * rate)
        hi = round(b * rate)
        excess = hi - len(source)
        if (
            excess > 0
            and span_index == len(retained) - 1
            and 0 <= lo < len(source)
            and excess <= round(rate / 30.0)
        ):
            tail_adjustments.append(
                {
                    "spanIndex": span_index,
                    "mappedEndSeconds": b,
                    "decodedEndSeconds": len(source) / float(rate),
                    "excludedSamples": excess,
                    "reason": "container_tail_beyond_decoded_audio",
                }
            )
            hi = len(source)
        if hi > len(source) or lo < 0 or lo >= hi:
            raise ValueError(f"retained source samples out of range at span {span_index}: [{lo}, {hi}] vs {len(source)}")

        parts.append(source[lo:hi])
        previous_source = b
        target = d

    expected = np.concatenate(parts)
    alignment = analyze_alignment(
        expected,
        actual,
        rate=rate,
        allowed_offset_ms=allowed_offset_ms,
        allowed_drift_ms=allowed_drift_ms,
    )

    seams: list[dict[str, Any]] = []
    radius = max(1, round(0.02 * rate))
    for idx, span in enumerate(retained[:-1]):
        at = float(span["targetEnd"])
        join_idx = round(at * rate)
        if join_idx <= 0 or join_idx >= len(actual):
            raise ValueError(f"actual audio missing seam-{idx} join at {at:.4f}s")
        w_lo = max(0, join_idx - radius)
        w_hi = min(len(actual), join_idx + radius + 1)
        chunk = actual[w_lo:w_hi]
        join_jump = float(abs(actual[join_idx] - actual[join_idx - 1]))
        join_slice = actual[max(0, join_idx - 2) : min(len(actual), join_idx + 3)]
        abs_jump = float(np.max(np.abs(np.diff(join_slice)))) if join_slice.size >= 2 else join_jump
        local_peak = float(np.max(np.abs(chunk)))
        near_clip = int(np.sum(np.abs(chunk) >= 0.999))
        flags: list[str] = []
        if abs_jump > 0.25:
            flags.append("large_sample_jump")
        if near_clip >= 3:
            flags.append("possible_clipping")
        seams.append(
            {
                "id": f"seam-{idx}",
                "at": at,
                "leftSourceEnd": float(span["sourceEnd"]),
                "rightSourceStart": float(retained[idx + 1]["sourceStart"]),
                "joinSampleJump": join_jump,
                "absoluteSampleJump": abs_jump,
                "localPeak": local_peak,
                "nearClipSamples": near_clip,
                "listeningRequired": True,
                "flags": flags,
            }
        )

    flagged_seams = [seam for seam in seams if seam["flags"]]
    status = alignment["status"]
    if status != "fail" and flagged_seams and not allow_seam_warnings:
        status = "fail"

    return {
        "version": 1,
        "scope": "retained speech waveform alignment and seam discontinuity check only; never substitutes human listening",
        "status": status,
        "monotonicSource": monotonic_source,
        "seamFlagsCount": len(flagged_seams),
        "allowSeamWarnings": allow_seam_warnings,
        "alignment": alignment,
        "seams": seams,
        "listened": False,
        "wholeVideoAccepted": False,
        "expectedSeconds": len(expected) / float(rate),
        "actualSeconds": len(actual) / float(rate),
        "audioTailAdjustments": tail_adjustments,
    }


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def exit_code_for_report(report: dict[str, Any], allow_seam_warnings: bool = False) -> int:
    has_seam_flags = any(bool(seam.get("flags")) for seam in report.get("seams", []))
    if report["status"] == "fail" or (has_seam_flags and not allow_seam_warnings):
        return 2
    if report["status"] == "pending":
        return 3
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Unedited source media (mp4/wav)")
    parser.add_argument("--actual", type=Path, required=True, help="Edited/rendered media (mp4/wav)")
    parser.add_argument("--mapping", type=Path, required=True, help="Retained mapping JSON or lov-talk edl.json")
    parser.add_argument("--output", type=Path, required=True, help="Output JSON report path")
    parser.add_argument("--ffmpeg", type=str, default="ffmpeg", help="ffmpeg executable name or path")
    parser.add_argument(
        "--allowed-offset-ms",
        type=float,
        default=DEFAULT_OFFSET_LIMIT_MS,
        help="Maximum absolute voice-band lag in milliseconds (default: 33.34)",
    )
    parser.add_argument(
        "--allowed-drift-ms",
        type=float,
        default=DEFAULT_DRIFT_LIMIT_MS,
        help="Maximum lag spread across windows in milliseconds (default: 33.34)",
    )
    parser.add_argument(
        "--allow-seam-warnings",
        action="store_true",
        help="Do not fail exit code solely on seam jump/clipping flags when waveform alignment passes",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    source_path = args.source.expanduser().resolve()
    actual_path = args.actual.expanduser().resolve()
    mapping_path = args.mapping.expanduser().resolve()
    output_path = args.output.expanduser().resolve()

    for label, candidate in (("source", source_path), ("actual", actual_path), ("mapping", mapping_path)):
        if not candidate.is_file():
            print(f"error: {label} file does not exist: {candidate}", file=sys.stderr)
            return 2

    raw_mapping = json.loads(mapping_path.read_text(encoding="utf-8-sig"))
    retained = normalize_retained_mapping(raw_mapping)

    source_sha = sha256(source_path)
    actual_sha = sha256(actual_path)
    mapping_sha = sha256(mapping_path)
    ffmpeg_resolved = resolve_ffmpeg(args.ffmpeg)

    source_pcm = decode_audio(source_path, ffmpeg_bin=ffmpeg_resolved, rate=16000)
    actual_pcm = decode_audio(actual_path, ffmpeg_bin=ffmpeg_resolved, rate=16000)

    if source_sha != sha256(source_path) or actual_sha != sha256(actual_path):
        raise RuntimeError("input media changed during speech cut audit")

    report = audit_cuts(
        source=source_pcm,
        actual=actual_pcm,
        retained=retained,
        rate=16000,
        allowed_offset_ms=args.allowed_offset_ms,
        allowed_drift_ms=args.allowed_drift_ms,
        allow_seam_warnings=args.allow_seam_warnings,
    )
    report["inputs"] = {
        "sourcePath": str(source_path),
        "sourceSha256": source_sha,
        "actualPath": str(actual_path),
        "actualSha256": actual_sha,
        "mappingPath": str(mapping_path),
        "mappingSha256": mapping_sha,
    }
    report["decode"] = {
        "sampleRate": 16000,
        "format": "f32le",
        "mono": True,
        "ffmpeg": ffmpeg_resolved,
        "bandHz": [VOICE_LOW_HZ, VOICE_HIGH_HZ],
        "taperHz": TAPER_HZ,
    }

    atomic_write_json(output_path, report)
    summary = {
        "status": report["status"],
        "seamCount": len(report["seams"]),
        "seamFlagsCount": report["seamFlagsCount"],
        "reliableWindows": report["alignment"].get("reliableWindows", 0),
        "offsetRangeMs": report["alignment"].get("offsetRangeMs"),
        "durationDifferenceSeconds": report["alignment"].get("durationDifferenceSeconds"),
        "listened": False,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return exit_code_for_report(report, allow_seam_warnings=args.allow_seam_warnings)


if __name__ == "__main__":
    raise SystemExit(main())
