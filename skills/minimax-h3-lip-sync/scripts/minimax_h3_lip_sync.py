#!/usr/bin/env python3
"""Generate MiniMax H3 Max lip-sync (talking-head) videos through an asynchronous video API."""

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
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_RESPONSE_BYTES = 256 * 1024 * 1024
DEFAULT_BASE_URL = "https://newapi.1234bot.com/v1"
SUCCESS_STATES = {"success", "succeeded", "completed"}
FAILURE_STATES = {"failure", "failed", "expired", "cancelled", "canceled"}
# fal contract: audio must be at least 5 s; longer audio is clipped to its first 14.8 s.
MIN_AUDIO_SECONDS = 5
AUDIO_CLIP_SECONDS = 14.8

LIP_SYNC_MODEL = "minimax/h3-max/lip-sync/image-to-video"
LIP_SYNC_FAL_MODEL = "fal-ai/minimax/h3-max/lip-sync/image-to-video"

MODEL_ALIASES = {
    "lip-sync": LIP_SYNC_MODEL,
    "h3-lip-sync": LIP_SYNC_MODEL,
    "minimax-h3-lip-sync": LIP_SYNC_MODEL,
    LIP_SYNC_MODEL: LIP_SYNC_MODEL,
    "fal-ai/lip-sync": LIP_SYNC_FAL_MODEL,
    LIP_SYNC_FAL_MODEL: LIP_SYNC_FAL_MODEL,
}

MODEL_PROFILES = {
    LIP_SYNC_MODEL: {
        "durations": range(5, 16),
        "default_duration": 5,
        "aspect_ratios": (),
        "resolutions": ("480P", "768P", "1080P", "2K"),
        "default_resolution": "768P",
        "supports_images": True,
        "duration_as_string": False,
        "supports_sound": False,
        "supports_mode": False,
        "requires_images": True,
        "requires_audio": True,
        "max_images": 1,
        "uses_aspect_ratio": False,
        "max_references": 1,
    },
    LIP_SYNC_FAL_MODEL: {
        "durations": range(5, 16),
        "default_duration": 5,
        "aspect_ratios": (),
        "resolutions": ("480P", "768P", "1080P", "2K"),
        "default_resolution": "768P",
        "supports_images": True,
        "duration_as_string": False,
        "supports_sound": False,
        "supports_mode": False,
        "requires_images": True,
        "requires_audio": True,
        "max_images": 1,
        "uses_aspect_ratio": False,
        "max_references": 1,
    },
}


class VideoGenerationError(RuntimeError):
    pass


def _load_akasha_recharge() -> Any:
    """Process-level path-verified singleton for shared/akasha_recharge.py."""
    import importlib.util

    cache_attr = "_akasha_recharge_singleton"
    cached = globals().get(cache_attr)
    here = Path(__file__).resolve().parent
    candidates = [
        here / "akasha_recharge.py",
        here.parents[3] / "shared" / "akasha_recharge.py",
        here.parents[2] / "shared" / "akasha_recharge.py",
    ]
    path: Path | None = None
    for candidate in candidates:
        try:
            if candidate.is_file():
                path = candidate.resolve()
                break
        except OSError:
            continue
    if path is None:
        raise VideoGenerationError(
            "shared akasha_recharge helper not found; install from monorepo so "
            "shared/akasha_recharge.py resolves via symlink"
        )

    def _matches(module: Any) -> bool:
        try:
            file_value = getattr(module, "__file__", None)
            return bool(file_value) and Path(file_value).resolve() == path
        except (OSError, RuntimeError, TypeError, ValueError):
            return False

    if cached is not None and _matches(cached) and hasattr(cached, "RechargeController"):
        return cached

    for existing in list(sys.modules.values()):
        if existing is None or not hasattr(existing, "RechargeController"):
            continue
        if _matches(existing):
            globals()[cache_attr] = existing
            return existing

    for existing in list(sys.modules.values()):
        loader = getattr(existing, "load_akasha_recharge_module", None)
        if callable(loader) and _matches(existing):
            module = loader(Path(__file__))
            globals()[cache_attr] = module
            return module

    stable_name = "akasha_grimoire_shared_akasha_recharge"
    stable = sys.modules.get(stable_name)
    if stable is not None and _matches(stable):
        globals()[cache_attr] = stable
        return stable
    module_name = stable_name
    if stable is not None and not _matches(stable):
        module_name = f"{stable_name}_{abs(hash(str(path))) & 0xFFFFFFFF:x}"

    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise VideoGenerationError(
            "shared akasha_recharge helper not found; install from monorepo so "
            "shared/akasha_recharge.py resolves via symlink"
        )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    loader = getattr(module, "load_akasha_recharge_module", None)
    if callable(loader):
        module = loader(Path(__file__))
    globals()[cache_attr] = module
    return module


def normalize_base_url(raw: str) -> str:
    value = raw.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise VideoGenerationError("base URL must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise VideoGenerationError("base URL must not contain userinfo, query, or fragment")
    path = parsed.path.rstrip("/")
    if path.rsplit("/", 1)[-1] != "v1":
        path += "/v1"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def resolve_base_url(explicit: str | None) -> str:
    credentials = _load_akasha_recharge().load_akasha_credentials_module(Path(__file__))
    raw = credentials.resolve_base_url(
        ("MINIMAX_H3_LIP_SYNC_BASE_URL",), explicit=explicit, default=DEFAULT_BASE_URL
    )
    return normalize_base_url(raw)


def read_api_key(explicit_base_url: str | None = None, timeout: float = 10) -> str:
    credentials = _load_akasha_recharge().load_akasha_credentials_module(Path(__file__))
    try:
        found = credentials.select_credential(
            explicit_base_url=explicit_base_url,
            timeout=timeout,
        )
    except credentials.CredentialError as exc:
        raise VideoGenerationError(str(exc)) from exc
    return found.api_key


def read_response(response: object) -> tuple[bytes, str]:
    data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise VideoGenerationError("endpoint response exceeds 256 MiB")
    return data, response.headers.get("Content-Type", "")


def request(
    base_url: str,
    api_key: str,
    path: str,
    timeout: float,
    payload: dict | None = None,
    *,
    controller: Any | None = None,
) -> tuple[bytes, str]:
    recharge = _load_akasha_recharge()
    body = None
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "akasha-minimax-h3-lip-sync/1.0",
    }
    if payload is not None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        headers["Content-Type"] = "application/json"
    http_request = urllib.request.Request(
        base_url + path,
        data=body,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )

    def once() -> tuple[bytes, str]:
        try:
            with urllib.request.urlopen(http_request, timeout=timeout) as response:
                return read_response(response)
        except urllib.error.HTTPError as exc:
            raw = exc.read(64 * 1024)
            try:
                exc.close()
            except Exception:
                pass
            recharge.raise_quota_if_applicable(exc.code, raw, base_url=base_url)
            message = ""
            try:
                parsed = json.loads(raw)
                error = parsed.get("error")
                if isinstance(error, dict):
                    message = str(error.get("message") or "")
                message = message or str(parsed.get("message") or "")
            except (json.JSONDecodeError, AttributeError):
                pass
            raise VideoGenerationError(f"HTTP {exc.code}: {message or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise VideoGenerationError(f"request failed: {exc.reason}") from exc

    if controller is None:
        controller = recharge.RechargeController(
            api_key=api_key,
            base_url=base_url,
            request_timeout=timeout,
        )
    try:
        return controller.run(once)
    except recharge.AkashaRechargeError as exc:
        raise VideoGenerationError(str(exc)) from exc


def parse_json(raw: bytes) -> dict:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VideoGenerationError("endpoint returned non-JSON data") from exc
    if not isinstance(value, dict):
        raise VideoGenerationError("endpoint returned an unexpected JSON shape")
    return value


def task_id_from(response: dict) -> str:
    data = response.get("data")
    nested = data if isinstance(data, dict) else {}
    value = response.get("task_id") or response.get("id") or response.get("request_id") or nested.get("task_id")
    if not isinstance(value, str) or not value.strip():
        raise VideoGenerationError("task submission returned no task ID")
    return value.strip()


def task_state(response: dict) -> tuple[str, str]:
    data = response.get("data")
    nested = data if isinstance(data, dict) else {}
    state = str(nested.get("status") or response.get("status") or "").strip().lower()
    error = response.get("error")
    message = nested.get("fail_reason") or response.get("message") or ""
    if isinstance(error, dict):
        message = error.get("message") or message
    return state, str(message)


def wait_for_task(
    base_url: str,
    api_key: str,
    task_id: str,
    request_timeout: float,
    poll_timeout: float,
    poll_interval: float,
    controller: Any,
) -> dict:
    """Poll until the task succeeds and return the final task response."""
    deadline = time.monotonic() + poll_timeout
    quoted_id = urllib.parse.quote(task_id, safe="")
    while True:
        response = parse_json(
            request(
                base_url,
                api_key,
                f"/video/generations/{quoted_id}",
                request_timeout,
                controller=controller,
            )[0]
        )
        state, message = task_state(response)
        if state in SUCCESS_STATES:
            return response
        if state in FAILURE_STATES:
            raise VideoGenerationError(f"video task {state}: {message or 'upstream returned no reason'}")
        if time.monotonic() >= deadline:
            raise VideoGenerationError(f"video task did not finish within {poll_timeout:g} seconds")
        time.sleep(poll_interval)


def validate_public_https_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise argparse.ArgumentTypeError("reference media must use an absolute public HTTPS URL without userinfo")
    return value


def validate_mp4(data: bytes, content_type: str) -> None:
    if len(data) < 12 or data[4:8] != b"ftyp":
        raise VideoGenerationError(f"video result is not an MP4 (content-type={content_type or 'unknown'})")


def write_output(path: Path, data: bytes, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise VideoGenerationError(f"output already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def parse_rate(value: object) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    numerator, _, denominator = value.partition("/")
    try:
        rate = float(numerator) / float(denominator or 1)
    except (ValueError, ZeroDivisionError):
        return None
    return round(rate, 3) if rate > 0 else None


def _int_or_zero(value: object) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def summarize_probe(probe: object) -> dict[str, Any] | None:
    if not isinstance(probe, dict):
        return None
    streams = [stream for stream in probe.get("streams") or () if isinstance(stream, dict)]
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    if video is None:
        return None
    format_info = probe.get("format") if isinstance(probe.get("format"), dict) else {}
    try:
        duration = round(float(format_info.get("duration")), 3)
    except (TypeError, ValueError):
        duration = None
    return {
        "codec": str(video.get("codec_name") or "unknown"),
        "width": _int_or_zero(video.get("width")),
        "height": _int_or_zero(video.get("height")),
        "fps": parse_rate(video.get("avg_frame_rate")),
        "duration": duration,
        "audio_streams": sum(1 for stream in streams if stream.get("codec_type") == "audio"),
    }


def probe_media(path: Path) -> dict[str, Any] | None:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate",
        "-of",
        "json",
        str(path),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        return summarize_probe(json.loads(completed.stdout))
    except json.JSONDecodeError:
        return None


def report_media(path: Path) -> dict[str, Any] | None:
    media = probe_media(path)
    if media is None:
        print("MEDIA unavailable (ffprobe not found or failed)")
        return None
    fps = f"{media['fps']:g}" if media["fps"] else "unknown"
    duration = f"{media['duration']:.2f}" if media["duration"] is not None else "unknown"
    print(
        f"MEDIA codec={media['codec']} pixels={media['width']}x{media['height']} fps={fps} "
        f"duration={duration} audio_streams={media['audio_streams']}"
    )
    if media["audio_streams"] == 0:
        print("WARNING: the result has no audio stream; lip-sync output should carry the supplied audio", file=sys.stderr)
    return media


SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
SILENCE_END_RE = re.compile(r"silence_end:\s*(-?\d+(?:\.\d+)?)")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def require_ffmpeg_tools() -> tuple[str, str]:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffmpeg is None or ffprobe is None:
        raise VideoGenerationError("ffmpeg and ffprobe are required")
    return ffmpeg, ffprobe


def probe_audio_stream(path: Path, ffprobe: str) -> tuple[float, int, int]:
    completed = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,sample_rate,channels,duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise VideoGenerationError(f"ffprobe could not read audio: {path}")
    try:
        parsed = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise VideoGenerationError(f"ffprobe returned invalid JSON for {path}") from exc
    streams = [item for item in parsed.get("streams") or () if isinstance(item, dict)]
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    if audio is None:
        raise VideoGenerationError(f"input has no audio stream: {path}")
    format_info = parsed.get("format") if isinstance(parsed.get("format"), dict) else {}
    raw_duration = format_info.get("duration") or audio.get("duration")
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError) as exc:
        raise VideoGenerationError(f"could not determine audio duration: {path}") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise VideoGenerationError(f"audio duration must be positive: {path}")
    sample_rate = _int_or_zero(audio.get("sample_rate")) or 48000
    channels = _int_or_zero(audio.get("channels")) or 1
    return duration, sample_rate, max(1, min(channels, 2))


def detect_silence_midpoints(
    ffmpeg: str,
    audio_path: Path,
    noise_db: float,
    min_silence_sec: float,
    total_duration: float,
) -> list[float]:
    completed = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            str(audio_path),
            "-af",
            f"silencedetect=noise={noise_db:g}dB:d={min_silence_sec:g}",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or f"exit code {completed.returncode}"
        raise VideoGenerationError(f"ffmpeg silencedetect failed: {detail}")
    intervals: list[tuple[float, float]] = []
    pending_start: float | None = None
    for line in completed.stderr.splitlines():
        start_match = SILENCE_START_RE.search(line)
        if start_match:
            pending_start = max(0.0, float(start_match.group(1)))
        end_match = SILENCE_END_RE.search(line)
        if end_match:
            end_val = min(total_duration, max(0.0, float(end_match.group(1))))
            start_val = pending_start if pending_start is not None else max(0.0, end_val - min_silence_sec)
            if end_val > start_val:
                intervals.append((start_val, end_val))
            pending_start = None
    if pending_start is not None and total_duration > pending_start:
        intervals.append((pending_start, total_duration))
    midpoints: list[float] = []
    for start_val, end_val in intervals:
        midpoint = round((start_val + end_val) / 2.0, 4)
        if 0.25 < midpoint < total_duration - 0.25:
            if not midpoints or abs(midpoint - midpoints[-1]) > 1e-4:
                midpoints.append(midpoint)
    return sorted(midpoints)


def plan_audio_chunks(
    total_duration: float,
    midpoints: list[float],
    min_seconds: float,
    max_seconds: float,
) -> list[tuple[float, float]]:
    if not math.isfinite(total_duration) or total_duration <= 0:
        raise VideoGenerationError("total audio duration must be > 0")
    if not math.isfinite(min_seconds) or min_seconds <= 0:
        raise VideoGenerationError("--min-seconds must be > 0")
    if not math.isfinite(max_seconds) or max_seconds < min_seconds:
        raise VideoGenerationError("--max-seconds must be >= --min-seconds")
    if total_duration <= max_seconds + 1e-6:
        return [(0.0, round(total_duration, 4))]

    spans: list[tuple[float, float]] = []
    cursor = 0.0
    while True:
        remaining = total_duration - cursor
        if remaining <= max_seconds + 1e-6:
            spans.append((round(cursor, 4), round(total_duration, 4)))
            break
        candidates = [point for point in midpoints if cursor + 0.5 <= point <= cursor + max_seconds + 1e-6]
        if candidates:
            no_padding_pair = [
                point
                for point in candidates
                if point - cursor >= min_seconds - 1e-6 and total_duration - point >= min_seconds - 1e-6
            ]
            no_sliver = [point for point in candidates if total_duration - point >= 1.0]
            if no_padding_pair:
                cut = no_padding_pair[-1]
            elif no_sliver:
                cut = no_sliver[-1]
            else:
                cut = candidates[-1]
        else:
            if remaining - max_seconds < 1.0 and remaining / 2.0 <= max_seconds:
                cut = round(cursor + remaining / 2.0, 4)
            else:
                cut = round(cursor + max_seconds, 4)
        spans.append((round(cursor, 4), round(cut, 4)))
        cursor = cut
    return spans


def run_chunk_audio(args: argparse.Namespace) -> None:
    if not math.isfinite(args.min_seconds) or args.min_seconds <= 0:
        raise VideoGenerationError("--min-seconds must be > 0")
    if not math.isfinite(args.max_seconds) or args.max_seconds < args.min_seconds:
        raise VideoGenerationError("--max-seconds must be >= --min-seconds")
    if not math.isfinite(args.silence_noise_db):
        raise VideoGenerationError("--silence-noise-db must be finite")
    if not math.isfinite(args.silence_min_sec) or args.silence_min_sec <= 0:
        raise VideoGenerationError("--silence-min-sec must be > 0")

    source = Path(args.audio).expanduser().resolve()
    if not source.is_file():
        raise VideoGenerationError(f"audio file not found: {source}")
    output_dir = Path(args.output_dir).expanduser().resolve()
    manifest_path = output_dir / "chunks.json"
    if manifest_path.exists() and not args.overwrite:
        raise VideoGenerationError(f"manifest already exists: {manifest_path} (pass --overwrite to replace it)")

    ffmpeg, ffprobe = require_ffmpeg_tools()
    source_duration, sample_rate, channels = probe_audio_stream(source, ffprobe)
    source_sha = sha256_file(source)
    midpoints = detect_silence_midpoints(
        ffmpeg,
        source,
        args.silence_noise_db,
        args.silence_min_sec,
        source_duration,
    )
    spans = plan_audio_chunks(source_duration, midpoints, args.min_seconds, args.max_seconds)

    output_dir.mkdir(parents=True, exist_ok=True)
    chunks: list[dict[str, Any]] = []
    for index, (start_sec, end_sec) in enumerate(spans):
        chunk_id = f"chunk_{index:03d}"
        chunk_wav = output_dir / f"{chunk_id}.wav"
        if chunk_wav.exists() and not args.overwrite:
            raise VideoGenerationError(f"chunk file already exists: {chunk_wav} (pass --overwrite to replace it)")
        usable = round(max(0.001, end_sec - start_sec), 4)
        padded = usable < args.min_seconds - 1e-4
        target_dur = round(args.min_seconds, 4) if padded else usable

        fd, temp_name = tempfile.mkstemp(prefix=f".{chunk_id}.", suffix=".wav", dir=output_dir)
        os.close(fd)
        temp_wav = Path(temp_name)
        try:
            command = [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-ss",
                f"{start_sec:.6f}",
                "-t",
                f"{usable:.6f}",
                "-i",
                str(source),
                "-vn",
            ]
            if padded:
                command.extend(["-af", f"apad=whole_dur={args.min_seconds:.6f}"])
            command.extend(
                [
                    "-c:a",
                    "pcm_s16le",
                    "-ar",
                    str(sample_rate),
                    "-ac",
                    str(channels),
                    str(temp_wav),
                ]
            )
            completed = subprocess.run(
                command,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if completed.returncode != 0:
                detail = completed.stderr.strip() or f"exit code {completed.returncode}"
                raise VideoGenerationError(f"ffmpeg failed exporting {chunk_id}: {detail}")
            actual_dur, _, _ = probe_audio_stream(temp_wav, ffprobe)
            os.replace(temp_wav, chunk_wav)
        except BaseException:
            try:
                temp_wav.unlink()
            except FileNotFoundError:
                pass
            raise

        chunks.append(
            {
                "index": index,
                "id": chunk_id,
                "audioPath": str(chunk_wav),
                "audioSha256": sha256_file(chunk_wav),
                "startSec": round(start_sec, 4),
                "endSec": round(end_sec, 4),
                "usableDurationSec": usable,
                "paddedDurationSec": round(actual_dur if padded else target_dur, 4),
                "padded": padded,
                "videoPath": None,
            }
        )

    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sourceAudio": str(source),
        "sourceSha256": source_sha,
        "sourceDurationSec": round(source_duration, 4),
        "minSeconds": args.min_seconds,
        "maxSeconds": args.max_seconds,
        "silenceNoiseDb": args.silence_noise_db,
        "silenceMinSec": args.silence_min_sec,
        "chunks": chunks,
    }
    write_output(manifest_path, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode(), True)
    print(f"OK chunks={len(chunks)} duration={source_duration:.3f} manifest={manifest_path}")


def resolve_chunk_videos(
    manifest_path: Path,
    chunks: list[dict[str, Any]],
    videos_dir_raw: str | None,
    explicit_videos: list[str],
) -> list[Path]:
    if explicit_videos:
        if len(explicit_videos) != len(chunks):
            raise VideoGenerationError(
                f"--video count ({len(explicit_videos)}) must match manifest chunk count ({len(chunks)})"
            )
        resolved = [Path(item).expanduser().resolve() for item in explicit_videos]
    else:
        base_dir = Path(videos_dir_raw).expanduser().resolve() if videos_dir_raw else manifest_path.parent
        resolved = []
        for chunk in chunks:
            recorded = chunk.get("videoPath")
            if isinstance(recorded, str) and recorded.strip():
                candidate = Path(recorded).expanduser()
                if not candidate.is_absolute():
                    candidate = (manifest_path.parent / candidate).resolve()
                else:
                    candidate = candidate.resolve()
            else:
                chunk_id = str(chunk.get("id") or f"chunk_{int(chunk['index']):03d}")
                candidate = (base_dir / f"{chunk_id}.mp4").resolve()
            resolved.append(candidate)

    for path in resolved:
        if not path.is_file():
            raise VideoGenerationError(f"chunk video not found: {path}")
    return resolved


def run_stitch_chunks(args: argparse.Namespace) -> None:
    if not math.isfinite(args.fade_ms) or args.fade_ms < 0:
        raise VideoGenerationError("--fade-ms must be >= 0")

    manifest_path = Path(args.manifest).expanduser().resolve()
    if not manifest_path.is_file():
        raise VideoGenerationError(f"manifest not found: {manifest_path}")
    output = Path(args.output).expanduser().resolve()
    if output.exists() and not args.overwrite:
        raise VideoGenerationError(f"output already exists: {output} (pass --overwrite to replace it)")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise VideoGenerationError(f"manifest is invalid JSON: {exc.msg}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("chunks"), list) or not manifest["chunks"]:
        raise VideoGenerationError("manifest must contain a non-empty chunks list")

    chunks = manifest["chunks"]
    source_duration = float(manifest.get("sourceDurationSec") or 0.0)
    if source_duration <= 0:
        source_duration = sum(float(item["usableDurationSec"]) for item in chunks)

    ffmpeg, _ = require_ffmpeg_tools()
    video_paths = resolve_chunk_videos(manifest_path, chunks, args.videos_dir, args.video)

    probed_chunks: list[dict[str, Any]] = []
    for chunk, video_path in zip(chunks, video_paths):
        usable = float(chunk["usableDurationSec"])
        if usable <= 0:
            raise VideoGenerationError(f"invalid usableDurationSec in chunk {chunk.get('id')}")
        media = probe_media(video_path)
        if media is None or media["width"] <= 0 or media["height"] <= 0:
            raise VideoGenerationError(f"chunk video has no readable video stream: {video_path}")
        if media["audio_streams"] < 1:
            raise VideoGenerationError(f"chunk video has no audio stream: {video_path}")
        if media["duration"] is not None and media["duration"] + 0.15 < usable:
            raise VideoGenerationError(
                f"chunk video {video_path.name} duration ({media['duration']:.3f}s) is shorter than usableDurationSec ({usable:.3f}s)"
            )
        probed_chunks.append(media)

    target_w = probed_chunks[0]["width"]
    target_h = probed_chunks[0]["height"]
    target_fps = probed_chunks[0]["fps"] or 25.0
    fade_sec = args.fade_ms / 1000.0
    count = len(chunks)

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    seam_timestamps: list[float] = []
    cumulative = 0.0

    for idx, chunk in enumerate(chunks):
        usable = float(chunk["usableDurationSec"])
        cumulative += usable
        if idx < count - 1:
            seam_timestamps.append(round(cumulative, 4))

        filter_parts.append(
            f"[{idx}:v]trim=start=0:duration={usable:.6f},setpts=PTS-STARTPTS,"
            f"scale={target_w}:{target_h}:flags=bicubic,setsar=1,fps={target_fps:g},format=yuv420p[v{idx}]"
        )
        audio_chain = [
            f"[{idx}:a]atrim=start=0:duration={usable:.6f}",
            "asetpts=PTS-STARTPTS",
            "aresample=48000",
            "aformat=sample_fmts=fltp:channel_layouts=stereo",
        ]
        eff_fade = min(fade_sec, usable / 4.0)
        if eff_fade > 0.0005:
            if idx > 0:
                audio_chain.append(f"afade=t=in:st=0:d={eff_fade:.4f}")
            if idx < count - 1:
                fade_start = max(0.0, usable - eff_fade)
                audio_chain.append(f"afade=t=out:st={fade_start:.6f}:d={eff_fade:.4f}")
        filter_parts.append(",".join(audio_chain) + f"[a{idx}]")
        concat_inputs.append(f"[v{idx}][a{idx}]")

    filter_parts.append("".join(concat_inputs) + f"concat=n={count}:v=1:a=1[vout][aout]")
    filter_complex = ";".join(filter_parts)

    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{output.stem}.", suffix=".mp4", dir=output.parent)
    os.close(fd)
    temp_out = Path(temp_name)
    try:
        command = [ffmpeg, "-y", "-v", "error"]
        for video_path in video_paths:
            command.extend(["-i", str(video_path)])
        command.extend(
            [
                "-filter_complex",
                filter_complex,
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(temp_out),
            ]
        )
        completed = subprocess.run(
            command,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if completed.returncode != 0:
            detail = completed.stderr.strip() or f"exit code {completed.returncode}"
            raise VideoGenerationError(f"ffmpeg stitch failed: {detail}")

        final_media = probe_media(temp_out)
        if final_media is None or final_media["duration"] is None or final_media["audio_streams"] < 1:
            raise VideoGenerationError("stitched video failed ffprobe verification")
        if abs(final_media["duration"] - source_duration) > 0.15:
            raise VideoGenerationError(
                f"stitched duration ({final_media['duration']:.3f}s) drifted from source ({source_duration:.3f}s)"
            )
        os.replace(temp_out, output)
    except BaseException:
        try:
            temp_out.unlink()
        except FileNotFoundError:
            pass
        raise

    record = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "command": "stitch-chunks",
        "manifest": str(manifest_path),
        "sourceSha256": manifest.get("sourceSha256"),
        "sourceDurationSec": round(source_duration, 4),
        "outputDurationSec": final_media["duration"],
        "chunkCount": count,
        "seamTimestampsSec": seam_timestamps,
        "output": str(output),
        "media": final_media,
    }
    sidecar = output.with_name(output.name + ".json")
    write_output(sidecar, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode(), True)
    print(f"OK chunks={count} duration={final_media['duration']:.3f} output={output}")
    print(f"SIDECAR {sidecar}")


def find_value(value: object, key: str, depth: int = 0) -> Any:
    """First non-empty value stored under ``key`` in a nested response."""
    if depth > 6:
        return None
    if isinstance(value, dict):
        found = value.get(key)
        if found is not None and found != "" and found != [] and found != {}:
            return found
        children = list(value.values())
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        found = find_value(child, key, depth + 1)
        if found is not None:
            return found
    return None


def without_urls(value: Any) -> Any:
    """Copy of a request value with media URLs replaced, for the sidecar."""
    if isinstance(value, dict):
        return {key: without_urls(item) for key, item in value.items()}
    if isinstance(value, list):
        return [without_urls(item) for item in value]
    if isinstance(value, str) and value.lower().startswith(("http:", "https:", "data:")):
        return "<url omitted>"
    return value


def resolve_model(args: argparse.Namespace) -> tuple[str, dict]:
    raw_model = args.model.strip()
    model = MODEL_ALIASES.get(raw_model.lower(), raw_model)
    metadata_refs: dict[str, Any] = {}
    if args.metadata_json:
        try:
            loaded_metadata = json.loads(args.metadata_json)
        except json.JSONDecodeError:
            loaded_metadata = {}
        if isinstance(loaded_metadata, dict):
            metadata_refs = loaded_metadata
    metadata_audio = metadata_refs.get("audio_url")
    profile = MODEL_PROFILES.get(model)
    if profile is None:
        supported = ", ".join(MODEL_PROFILES)
        raise VideoGenerationError(f"unsupported video model: {raw_model}; choose one of: {supported}")

    if profile["requires_images"] and not args.image:
        raise VideoGenerationError(f"{model} requires a --image reference frame")
    if len(args.image) > profile["max_images"]:
        raise VideoGenerationError(
            f"{model} accepts at most {profile['max_images']} --image value (one talking-head portrait)"
        )
    if profile.get("requires_audio") and not (args.audio or metadata_audio):
        raise VideoGenerationError(f"{model} requires --audio or metadata.audio_url")
    if args.resolution and args.resolution not in profile["resolutions"]:
        allowed = ", ".join(profile["resolutions"]) or "not configurable"
        raise VideoGenerationError(f"{model} resolution must be one of: {allowed}")
    return model, profile


def metadata_from(args: argparse.Namespace, model: str, profile: dict) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if args.metadata_json:
        try:
            loaded = json.loads(args.metadata_json)
        except json.JSONDecodeError as exc:
            raise VideoGenerationError(f"--metadata-json is invalid JSON: {exc.msg}") from exc
        if not isinstance(loaded, dict):
            raise VideoGenerationError("--metadata-json must decode to an object")
        metadata.update(loaded)

    resolution = args.resolution or profile["default_resolution"]
    if resolution:
        metadata["resolution"] = resolution
    if args.seed is not None:
        metadata["seed"] = args.seed
    if args.no_transcription:
        metadata["enable_transcription"] = False
    if args.no_safety_checker:
        metadata["enable_safety_checker"] = False
    if args.image:
        metadata["image_url"] = args.image[0]
    if args.audio:
        metadata["audio_url"] = args.audio
        # Lets the server resolve the real audio duration for billing
        # estimates; the upstream call itself uses audio_url only.
        metadata["reference_audio_urls"] = [args.audio]
    return metadata


def run_generate(args: argparse.Namespace) -> None:
    model, profile = resolve_model(args)
    metadata = metadata_from(args, model, profile)
    payload = {
        "model": model,
        "metadata": metadata,
        "images": args.image,
        "audio_url": args.audio,
    }
    output = Path(args.output).expanduser().resolve()
    if output.exists() and not args.overwrite:
        raise VideoGenerationError(f"output already exists: {output} (pass --overwrite to replace it)")
    base_url = resolve_base_url(args.base_url)
    api_key = read_api_key(base_url, args.timeout)
    recharge = _load_akasha_recharge()
    recharge.validate_cli_recharge_usd(getattr(args, "recharge_usd", None))
    controller = recharge.RechargeController(
        api_key=api_key,
        base_url=base_url,
        cli_recharge_usd=getattr(args, "recharge_usd", None),
        request_timeout=args.timeout,
    )
    response = parse_json(
        request(
            base_url,
            api_key,
            "/video/generations",
            args.timeout,
            payload,
            controller=controller,
        )[0]
    )
    task_id = task_id_from(response)
    final = wait_for_task(
        base_url,
        api_key,
        task_id,
        args.timeout,
        args.poll_timeout,
        args.poll_interval,
        controller,
    )
    raw, content_type = request(
        base_url,
        api_key,
        f"/videos/{urllib.parse.quote(task_id, safe='')}/content",
        args.download_timeout,
        controller=controller,
    )
    validate_mp4(raw, content_type)
    write_output(output, raw, args.overwrite)
    print(f"OK task_id={task_id} output={output} bytes={len(raw)}")

    media = report_media(output)
    result_seed = find_value(final, "seed")
    record = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "task_id": task_id,
        "model": model,
        "output": str(output),
        "request": {"metadata": without_urls(metadata), "images": len(args.image)},
        "seed": result_seed if result_seed is not None else args.seed,
        "media": media,
    }
    sidecar = output.with_name(output.name + ".json")
    try:
        write_output(sidecar, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode(), True)
    except OSError as exc:
        print(f"WARNING: could not write sidecar {sidecar}: {exc}", file=sys.stderr)
        return
    print(f"SIDECAR {sidecar}")


def build_parser() -> argparse.ArgumentParser:
    recharge = _load_akasha_recharge()
    recharge_parent = recharge.recharge_parent_parser()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        help=f"OpenAI-compatible host or /v1 API root (default: {DEFAULT_BASE_URL})",
    )
    parser.add_argument("--timeout", type=float, default=30)
    recharge.add_recharge_argument(parser)
    subparsers = parser.add_subparsers(dest="command", required=True)
    generate = subparsers.add_parser("generate", parents=[recharge_parent])
    generate.add_argument(
        "--model",
        default=LIP_SYNC_MODEL,
        help=f"model ID or alias (default: {LIP_SYNC_MODEL})",
    )
    generate.add_argument("--image", required=True, action="append", default=[], type=validate_public_https_url,
                          help="public HTTPS portrait image (aspect ratio 0.4-2.5)")
    generate.add_argument("--audio", required=True, type=validate_public_https_url,
                          help=f"public HTTPS audio, at least {MIN_AUDIO_SECONDS} s; the output follows the audio length, "
                               f"and audio longer than {AUDIO_CLIP_SECONDS:g} s is clipped to its first {AUDIO_CLIP_SECONDS:g} s")
    generate.add_argument("--resolution", choices=("480P", "768P", "1080P", "2K"), default="768P")
    generate.add_argument("--seed", type=int, help="fixed seed for A/B comparisons (the used seed is saved in the sidecar)")
    generate.add_argument("--no-transcription", action="store_true", help="disable audio transcription guidance")
    generate.add_argument("--no-safety-checker", action="store_true", help="disable content safety checks")
    generate.add_argument(
        "--metadata-json",
        help="advanced model-native input object; validated core fields override duplicates",
    )
    generate.add_argument("--poll-timeout", type=float, default=1800)
    generate.add_argument("--poll-interval", type=float, default=5)
    generate.add_argument("--download-timeout", type=float, default=120)
    generate.add_argument("--output", required=True)
    generate.add_argument("--overwrite", action="store_true")
    generate.set_defaults(handler=run_generate)

    chunk_cmd = subparsers.add_parser("chunk-audio")
    chunk_cmd.add_argument("--audio", required=True, help="local speech audio path")
    chunk_cmd.add_argument("--output-dir", required=True, help="directory for chunk WAV files and chunks.json")
    chunk_cmd.add_argument("--min-seconds", type=float, default=float(MIN_AUDIO_SECONDS))
    chunk_cmd.add_argument("--max-seconds", type=float, default=AUDIO_CLIP_SECONDS)
    chunk_cmd.add_argument("--silence-noise-db", type=float, default=-35.0)
    chunk_cmd.add_argument("--silence-min-sec", type=float, default=0.25)
    chunk_cmd.add_argument("--overwrite", action="store_true")
    chunk_cmd.set_defaults(handler=run_chunk_audio)

    stitch_cmd = subparsers.add_parser("stitch-chunks")
    stitch_cmd.add_argument("--manifest", required=True, help="chunks.json produced by chunk-audio")
    stitch_cmd.add_argument("--videos-dir", help="directory containing chunk_000.mp4 ... files")
    stitch_cmd.add_argument("--video", action="append", default=[], help="explicit chunk MP4 path in chunk order")
    stitch_cmd.add_argument("--fade-ms", type=float, default=20.0, help="audio micro-fade in ms at interior joins")
    stitch_cmd.add_argument("--output", required=True, help="stitched output MP4 path")
    stitch_cmd.add_argument("--overwrite", action="store_true")
    stitch_cmd.set_defaults(handler=run_stitch_chunks)
    return parser


def main() -> int:
    try:
        args = build_parser().parse_args()
        args.handler(args)
        return 0
    except (VideoGenerationError, OSError, ValueError) as exc:
        sys.stdout.flush()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
