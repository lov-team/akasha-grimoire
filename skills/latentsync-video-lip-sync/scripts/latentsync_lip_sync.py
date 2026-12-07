#!/usr/bin/env python3
"""Generate full-length LatentSync video lip-sync talking-head videos through LovBrowser new-api."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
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
BASE_URL_ENV_KEYS = ("LATENTSYNC_LIP_SYNC_BASE_URL",)
USER_AGENT = "akasha-latentsync-lip-sync/1.0"
SUCCESS_STATES = {"success", "succeeded", "completed"}
FAILURE_STATES = {"failure", "failed", "expired", "cancelled", "canceled"}

DEFAULT_MODEL = "fal-ai/latentsync"
ALT_MODEL = "latentsync"
LOOP_MODES = ("pingpong", "loop", "none")
MIN_GUIDANCE_SCALE = 1.0
MAX_GUIDANCE_SCALE = 2.0

MODEL_ALIASES = {
    DEFAULT_MODEL: DEFAULT_MODEL,
    ALT_MODEL: ALT_MODEL,
    "latentsync-video-lip-sync": DEFAULT_MODEL,
}


class VideoGenerationError(RuntimeError):
    pass


def _load_akasha_recharge() -> Any:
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
        BASE_URL_ENV_KEYS, explicit=explicit, default=DEFAULT_BASE_URL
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


def read_response(response: Any) -> tuple[bytes, str]:
    data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise VideoGenerationError("endpoint response exceeds 256 MiB")
    return data, response.headers.get("Content-Type", "")


def request(
    base_url: str,
    api_key: str,
    path: str,
    timeout: float,
    payload: dict[str, Any] | None = None,
    *,
    controller: Any | None = None,
) -> tuple[bytes, str]:
    recharge = _load_akasha_recharge()
    body = None
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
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


def parse_json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VideoGenerationError("endpoint returned non-JSON data") from exc
    if not isinstance(value, dict):
        raise VideoGenerationError("endpoint returned an unexpected JSON shape")
    return value


def task_id_from(response: dict[str, Any]) -> str:
    data = response.get("data")
    nested = data if isinstance(data, dict) else {}
    value = response.get("task_id") or response.get("id") or response.get("request_id") or nested.get("task_id")
    if not isinstance(value, str) or not value.strip():
        raise VideoGenerationError("task submission returned no task ID")
    return value.strip()


def task_state(response: dict[str, Any]) -> tuple[str, str]:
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
) -> dict[str, Any]:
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


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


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


def find_value(value: object, key: str, depth: int = 0) -> Any:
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
    if isinstance(value, dict):
        return {key: without_urls(item) for key, item in value.items()}
    if isinstance(value, list):
        return [without_urls(item) for item in value]
    if isinstance(value, str) and value.lower().startswith(("http:", "https:", "data:")):
        return "<url omitted>"
    return value


def resolve_model(raw_value: str) -> str:
    raw_model = raw_value.strip()
    model = MODEL_ALIASES.get(raw_model.lower())
    if model is None:
        raise VideoGenerationError(
            f"unsupported video model: {raw_model}; choose one of: {DEFAULT_MODEL}, {ALT_MODEL}"
        )
    return model


def validate_guidance_scale(value: float) -> float:
    if not math.isfinite(value) or not (MIN_GUIDANCE_SCALE <= value <= MAX_GUIDANCE_SCALE):
        raise VideoGenerationError(
            f"--guidance-scale must be between {MIN_GUIDANCE_SCALE:.1f} and {MAX_GUIDANCE_SCALE:.1f}"
        )
    return value


def parse_metadata_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VideoGenerationError(f"--metadata-json is invalid JSON: {exc.msg}") from exc
    if not isinstance(loaded, dict):
        raise VideoGenerationError("--metadata-json must decode to an object")
    return dict(loaded)


def build_generate_payload(args: argparse.Namespace) -> tuple[str, dict[str, Any], dict[str, Any]]:
    model = resolve_model(args.model)
    guidance_scale = validate_guidance_scale(args.guidance_scale)
    if args.loop_mode not in LOOP_MODES:
        allowed = ", ".join(LOOP_MODES)
        raise VideoGenerationError(f"--loop-mode must be one of: {allowed}")
    metadata = parse_metadata_json(args.metadata_json)
    metadata["video_url"] = args.video
    metadata["audio_url"] = args.audio
    metadata["reference_audio_urls"] = [args.audio]
    metadata["guidance_scale"] = guidance_scale

    payload: dict[str, Any] = {
        "model": model,
        "video_url": args.video,
        "audio_url": args.audio,
        "guidance_scale": guidance_scale,
        "metadata": metadata,
    }
    if args.loop_mode != "none":
        payload["loop_mode"] = args.loop_mode
        metadata["loop_mode"] = args.loop_mode
    else:
        metadata.pop("loop_mode", None)
    if args.seed is not None:
        payload["seed"] = args.seed
        metadata["seed"] = args.seed
    if args.no_safety_checker:
        payload["enable_safety_checker"] = False
        metadata["enable_safety_checker"] = False
    return model, payload, metadata


def run_generate(args: argparse.Namespace) -> None:
    model, payload, metadata = build_generate_payload(args)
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
        "request": {
            "loop_mode": args.loop_mode,
            "guidance_scale": args.guidance_scale,
            "metadata": without_urls(metadata),
        },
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


def run_prepare_backdrop(args: argparse.Namespace) -> None:
    if not math.isfinite(args.start) or args.start < 0:
        raise VideoGenerationError("--start must be >= 0")
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        raise VideoGenerationError("--duration must be > 0")
    if args.fps <= 0:
        raise VideoGenerationError("--fps must be > 0")

    source = Path(args.input).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    if not source.is_file():
        raise VideoGenerationError(f"input video not found: {source}")
    if source == output:
        raise VideoGenerationError("--input and --output must be different paths")
    if output.exists() and not args.overwrite:
        raise VideoGenerationError(f"output already exists: {output} (pass --overwrite to replace it)")

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffmpeg is None or ffprobe is None:
        raise VideoGenerationError("ffmpeg and ffprobe are required for prepare-backdrop")

    source_media = probe_media(source)
    if source_media is None or source_media["width"] <= 0 or source_media["height"] <= 0:
        raise VideoGenerationError(f"input has no readable video stream: {source}")

    source_sha256 = sha256_file(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{output.stem}.", suffix=".mp4", dir=output.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        command = [ffmpeg, "-y", "-v", "error"]
        if args.start > 0:
            command.extend(["-ss", f"{args.start:g}"])
        command.extend(["-i", str(source)])
        if args.duration is not None:
            command.extend(["-t", f"{args.duration:g}"])
        command.extend(
            [
                "-an",
                "-sn",
                "-dn",
                "-vf",
                f"fps={args.fps}",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                "-f",
                "mp4",
                str(temp_path),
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
            raise VideoGenerationError(f"ffmpeg failed to prepare backdrop: {detail}")

        media = probe_media(temp_path)
        if media is None or media["width"] <= 0 or media["height"] <= 0 or not media["duration"]:
            raise VideoGenerationError("prepared backdrop failed ffprobe video verification")
        if media["audio_streams"] != 0:
            raise VideoGenerationError("prepared backdrop unexpectedly retained an audio stream")
        os.replace(temp_path, output)
    except BaseException:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
        raise

    fps = f"{media['fps']:g}" if media["fps"] else "unknown"
    print(
        f"OK output={output} duration={media['duration']:.2f} "
        f"pixels={media['width']}x{media['height']} fps={fps}"
    )
    record = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "command": "prepare-backdrop",
        "source": {
            "path": str(source),
            "sha256": source_sha256,
            "media": source_media,
        },
        "source_sha256": source_sha256,
        "trim": {
            "start": args.start,
            "duration": args.duration,
            "fps": args.fps,
        },
        "output": str(output),
        "media": media,
    }
    sidecar = output.with_name(output.name + ".json")
    write_output(sidecar, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode(), True)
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
        default=DEFAULT_MODEL,
        help=f"model ID or alias (default: {DEFAULT_MODEL})",
    )
    generate.add_argument(
        "--video",
        required=True,
        type=validate_public_https_url,
        help="public HTTPS source talking-head backdrop video URL",
    )
    generate.add_argument(
        "--audio",
        required=True,
        type=validate_public_https_url,
        help="public HTTPS driving speech audio URL",
    )
    generate.add_argument(
        "--loop-mode",
        choices=LOOP_MODES,
        default="pingpong",
        help="backdrop loop behavior when audio is longer than video (default: pingpong)",
    )
    generate.add_argument(
        "--guidance-scale",
        type=float,
        default=1.0,
        help="lip-sync guidance scale between 1.0 and 2.0 (default: 1.0)",
    )
    generate.add_argument("--seed", type=int, help="fixed seed for reproducible runs")
    generate.add_argument("--no-safety-checker", action="store_true", help="disable content safety checks")
    generate.add_argument(
        "--metadata-json",
        help="advanced model-native input object; validated core fields override duplicates",
    )
    generate.add_argument("--poll-timeout", type=float, default=3600)
    generate.add_argument("--poll-interval", type=float, default=5)
    generate.add_argument("--download-timeout", type=float, default=180)
    generate.add_argument("--output", required=True)
    generate.add_argument("--overwrite", action="store_true")
    generate.set_defaults(handler=run_generate)

    prepare = subparsers.add_parser("prepare-backdrop")
    prepare.add_argument("--input", required=True, help="local talking-head source video path")
    prepare.add_argument("--output", required=True, help="output silent CFR H.264 MP4 path")
    prepare.add_argument("--start", type=float, default=0.0, help="trim start offset in seconds (default: 0.0)")
    prepare.add_argument("--duration", type=float, help="optional clip duration in seconds (must be > 0)")
    prepare.add_argument("--fps", type=int, default=25, help="constant output frame rate (default: 25)")
    prepare.add_argument("--overwrite", action="store_true")
    prepare.set_defaults(handler=run_prepare_backdrop)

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
