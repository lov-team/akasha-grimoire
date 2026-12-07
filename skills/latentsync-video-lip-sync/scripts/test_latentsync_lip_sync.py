#!/usr/bin/env python3

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).with_name("latentsync_lip_sync.py")
MP4 = b"\x00\x00\x00\x18ftypisomfixture"

sys.dont_write_bytecode = True
SPEC = importlib.util.spec_from_file_location("latentsync_under_test", SCRIPT)
assert SPEC and SPEC.loader
VIDEO = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VIDEO)


class Handler(BaseHTTPRequestHandler):
    requests: list[tuple[str, str, bytes, str]] = []
    poll_count: int = 0

    def log_message(self, *_args: object) -> None:
        pass

    def send_json(self, value: dict) -> None:
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        user_agent = self.headers.get("User-Agent", "")
        self.requests.append((self.command, self.path, body, user_agent))
        Handler.poll_count = 0
        self.send_json({"id": "task-latentsync-123", "status": "queued"})

    def do_GET(self) -> None:
        user_agent = self.headers.get("User-Agent", "")
        self.requests.append((self.command, self.path, b"", user_agent))
        if self.path == "/v1/models":
            self.send_json({"object": "list", "data": []})
        elif self.path == "/v1/video/generations/task-latentsync-123":
            Handler.poll_count += 1
            if Handler.poll_count == 1:
                self.send_json({"data": {"task_id": "task-latentsync-123", "status": "in_progress"}})
            else:
                self.send_json(
                    {"data": {"task_id": "task-latentsync-123", "status": "SUCCESS", "data": {"seed": 42}}}
                )
        elif self.path == "/v1/videos/task-latentsync-123/content":
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(MP4)))
            self.end_headers()
            self.wfile.write(MP4)
        else:
            self.send_response(404)
            self.end_headers()


class LatentSyncServerTest(unittest.TestCase):
    VIDEO_URL = "https://media.example/backdrop.mp4"
    AUDIO_URL = "https://media.example/speech.wav"

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self) -> None:
        Handler.requests.clear()
        Handler.poll_count = 0
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def invoke(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["LOVBROWSER_API_KEY"] = "test-key"
        env["AKASHA_ALLOW_TEST_HTTP"] = "1"
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--base-url", self.base_url, "--timeout", "5", *args],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def output(self, name: str) -> str:
        return str(Path(self.temp_dir.name) / name)

    def non_model_requests(self) -> list[tuple[str, str, bytes, str]]:
        return [req for req in Handler.requests if req[1] != "/v1/models"]

    def submit_payload(self) -> dict:
        method, path, body, user_agent = self.non_model_requests()[0]
        self.assertEqual((method, path), ("POST", "/v1/video/generations"))
        self.assertEqual(user_agent, "akasha-latentsync-lip-sync/1.0")
        return json.loads(body)

    def test_base_url_precedence(self) -> None:
        with patch.dict(
            os.environ,
            {
                "OPENAI_BASE_URL": "https://compatible.example/v1",
                "LATENTSYNC_LIP_SYNC_BASE_URL": "https://latentsync.example/v1",
            },
            clear=True,
        ):
            self.assertEqual(VIDEO.resolve_base_url(None), "https://latentsync.example/v1")
            self.assertEqual(VIDEO.resolve_base_url("https://cli.example"), "https://cli.example/v1")

    def test_two_poll_transition_and_default_pingpong_payload(self) -> None:
        output = self.output("default-pingpong.mp4")
        result = self.invoke(
            "generate",
            "--video",
            self.VIDEO_URL,
            "--audio",
            self.AUDIO_URL,
            "--poll-interval",
            "0.01",
            "--output",
            output,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(output).read_bytes(), MP4)

        observed = [(method, path) for method, path, _, _ in self.non_model_requests()]
        self.assertEqual(
            observed,
            [
                ("POST", "/v1/video/generations"),
                ("GET", "/v1/video/generations/task-latentsync-123"),
                ("GET", "/v1/video/generations/task-latentsync-123"),
                ("GET", "/v1/videos/task-latentsync-123/content"),
            ],
        )

        payload = self.submit_payload()
        self.assertEqual(payload["model"], "fal-ai/latentsync")
        self.assertEqual(payload["video_url"], self.VIDEO_URL)
        self.assertEqual(payload["audio_url"], self.AUDIO_URL)
        self.assertEqual(payload["loop_mode"], "pingpong")
        self.assertEqual(payload["guidance_scale"], 1.0)
        self.assertNotIn("seed", payload)
        self.assertNotIn("enable_safety_checker", payload)

        metadata = payload["metadata"]
        self.assertEqual(metadata["video_url"], self.VIDEO_URL)
        self.assertEqual(metadata["audio_url"], self.AUDIO_URL)
        self.assertNotIn("reference_video_urls", metadata)
        self.assertEqual(metadata["reference_audio_urls"], [self.AUDIO_URL])
        self.assertEqual(metadata["loop_mode"], "pingpong")
        self.assertEqual(metadata["guidance_scale"], 1.0)
        self.assertNotIn("seed", metadata)
        self.assertNotIn("enable_safety_checker", metadata)

    def test_loop_mode_none_and_optional_flags_and_model_aliases(self) -> None:
        output = self.output("custom.mp4")
        result = self.invoke(
            "generate",
            "--model",
            "latentsync-video-lip-sync",
            "--video",
            self.VIDEO_URL,
            "--audio",
            self.AUDIO_URL,
            "--loop-mode",
            "none",
            "--guidance-scale",
            "1.75",
            "--seed",
            "19",
            "--no-safety-checker",
            "--metadata-json",
            '{"loop_mode": "loop", "custom_tag": "smoke"}',
            "--poll-interval",
            "0.01",
            "--output",
            output,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = self.submit_payload()
        self.assertEqual(payload["model"], "fal-ai/latentsync")
        self.assertNotIn("loop_mode", payload)
        self.assertEqual(payload["guidance_scale"], 1.75)
        self.assertEqual(payload["seed"], 19)
        self.assertFalse(payload["enable_safety_checker"])

        metadata = payload["metadata"]
        self.assertNotIn("loop_mode", metadata)
        self.assertEqual(metadata["guidance_scale"], 1.75)
        self.assertEqual(metadata["seed"], 19)
        self.assertFalse(metadata["enable_safety_checker"])
        self.assertEqual(metadata["custom_tag"], "smoke")

        Handler.requests.clear()
        short_output = self.output("short-model.mp4")
        short_result = self.invoke(
            "generate",
            "--model",
            "latentsync",
            "--video",
            self.VIDEO_URL,
            "--audio",
            self.AUDIO_URL,
            "--loop-mode",
            "loop",
            "--poll-interval",
            "0.01",
            "--output",
            short_output,
        )
        self.assertEqual(short_result.returncode, 0, short_result.stderr)
        short_payload = self.submit_payload()
        self.assertEqual(short_payload["model"], "latentsync")
        self.assertEqual(short_payload["loop_mode"], "loop")
        self.assertEqual(short_payload["metadata"]["loop_mode"], "loop")


class LatentSyncPreflightAndSidecarTest(unittest.TestCase):
    VIDEO_URL = "https://media.example/backdrop.mp4"
    AUDIO_URL = "https://media.example/speech.wav"

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.output = Path(self.temp_dir.name).resolve() / "talk.mp4"
        self.sidecar = self.output.with_name("talk.mp4.json")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def args(self, *extra: str):
        return VIDEO.build_parser().parse_args(
            [
                "generate",
                "--video",
                self.VIDEO_URL,
                "--audio",
                self.AUDIO_URL,
                "--output",
                str(self.output),
                *extra,
            ]
        )

    def test_preflight_failures_run_before_credential_lookup(self) -> None:
        cases = {
            "guidance-scale-too-high": ("--guidance-scale must be between 1.0 and 2.0", ("--guidance-scale", "2.5")),
            "guidance-scale-too-low": ("--guidance-scale must be between 1.0 and 2.0", ("--guidance-scale", "0.5")),
            "unsupported-model": ("unsupported video model", ("--model", "kling-3")),
            "invalid-metadata-syntax": ("--metadata-json is invalid JSON", ("--metadata-json", "{")),
            "invalid-metadata-shape": ("--metadata-json must decode to an object", ("--metadata-json", "[1, 2]")),
        }
        blocked = AssertionError("no credential lookup or network request expected")
        with (
            patch.object(VIDEO, "resolve_base_url", side_effect=blocked),
            patch.object(VIDEO, "read_api_key", side_effect=blocked),
            patch.object(VIDEO, "request", side_effect=blocked),
        ):
            for label, (fragment, extra) in cases.items():
                with self.subTest(label), self.assertRaises(VIDEO.VideoGenerationError) as caught:
                    VIDEO.run_generate(self.args(*extra))
                self.assertIn(fragment, str(caught.exception))

            self.output.write_bytes(b"existing-video")
            with self.assertRaises(VIDEO.VideoGenerationError) as caught:
                VIDEO.run_generate(self.args())
            self.assertIn("pass --overwrite", str(caught.exception))
            self.assertEqual(self.output.read_bytes(), b"existing-video")

    def test_sidecar_redacts_all_media_urls(self) -> None:
        responses = {
            "/video/generations": (b'{"id": "task-redact-1"}', "application/json"),
            "/video/generations/task-redact-1": (
                b'{"data": {"task_id": "task-redact-1", "status": "SUCCESS", "data": {"seed": 88}}}',
                "application/json",
            ),
            "/videos/task-redact-1/content": (MP4, "video/mp4"),
        }

        def fake_request(_base_url, _api_key, path, _timeout, _payload=None, *, controller=None):
            return responses[path]

        stdout = io.StringIO()
        with (
            patch.object(VIDEO, "resolve_base_url", return_value="https://gateway.example/v1"),
            patch.object(VIDEO, "read_api_key", return_value="test-key"),
            patch.object(VIDEO, "request", side_effect=fake_request),
            patch.object(VIDEO, "probe_media", return_value=None),
            contextlib.redirect_stdout(stdout),
        ):
            VIDEO.run_generate(
                self.args(
                    "--metadata-json",
                    '{"callback_url": "https://media.example/hook", "nested": ["https://media.example/extra.mp4"]}',
                )
            )

        lines = stdout.getvalue().splitlines()
        self.assertEqual(
            lines,
            [
                f"OK task_id=task-redact-1 output={self.output} bytes={len(MP4)}",
                "MEDIA unavailable (ffprobe not found or failed)",
                f"SIDECAR {self.sidecar}",
            ],
        )
        raw_sidecar = self.sidecar.read_text(encoding="utf-8")
        self.assertNotIn("media.example", raw_sidecar)
        record = json.loads(raw_sidecar)
        self.assertEqual(record["task_id"], "task-redact-1")
        self.assertEqual(record["model"], "fal-ai/latentsync")
        self.assertEqual(record["seed"], 88)
        metadata = record["request"]["metadata"]
        self.assertEqual(metadata["video_url"], "<url omitted>")
        self.assertEqual(metadata["audio_url"], "<url omitted>")
        self.assertNotIn("reference_video_urls", metadata)
        self.assertEqual(metadata["reference_audio_urls"], ["<url omitted>"])
        self.assertEqual(metadata["callback_url"], "<url omitted>")
        self.assertEqual(metadata["nested"], ["<url omitted>"])


class PrepareBackdropTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name).resolve()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe are required")
    def test_prepare_backdrop_strips_audio_and_sets_cfr_25fps(self) -> None:
        source = self.root / "source-with-audio.mp4"
        output = self.root / "backdrop-silent.mp4"
        sidecar = output.with_name("backdrop-silent.mp4.json")

        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=320x240:rate=30:duration=3",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=3",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(source),
            ],
            check=True,
            capture_output=True,
        )
        source_probe = VIDEO.probe_media(source)
        self.assertIsNotNone(source_probe)
        self.assertEqual(source_probe["audio_streams"], 1)

        env = os.environ.copy()
        env.pop("LOVBROWSER_API_KEY", None)
        env.pop("OPENAI_API_KEY", None)
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPT),
                "prepare-backdrop",
                "--input",
                str(source),
                "--output",
                str(output),
                "--start",
                "0.2",
                "--duration",
                "1.5",
                "--fps",
                "25",
            ],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"OK output={output}", result.stdout)
        self.assertIn("pixels=320x240 fps=25", result.stdout)

        probed = VIDEO.probe_media(output)
        self.assertIsNotNone(probed)
        self.assertEqual(probed["codec"], "h264")
        self.assertEqual(probed["width"], 320)
        self.assertEqual(probed["height"], 240)
        self.assertEqual(probed["audio_streams"], 0)
        self.assertEqual(probed["fps"], 25.0)
        self.assertAlmostEqual(probed["duration"], 1.5, delta=0.12)

        expected_sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
        record = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(record["source_sha256"], expected_sha256)
        self.assertEqual(record["source"]["sha256"], expected_sha256)
        self.assertEqual(record["media"]["audio_streams"], 0)
        self.assertEqual(record["media"]["fps"], 25.0)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe are required")
    def test_prepare_backdrop_rejects_audio_only_and_bad_duration(self) -> None:
        audio_only = self.root / "only-audio.wav"
        output = self.root / "bad.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                str(audio_only),
            ],
            check=True,
            capture_output=True,
        )
        parser = VIDEO.build_parser()
        with self.assertRaises(VIDEO.VideoGenerationError) as caught:
            VIDEO.run_prepare_backdrop(
                parser.parse_args(["prepare-backdrop", "--input", str(audio_only), "--output", str(output)])
            )
        self.assertIn("no readable video stream", str(caught.exception))

        with self.assertRaises(VIDEO.VideoGenerationError) as caught:
            VIDEO.run_prepare_backdrop(
                parser.parse_args(
                    ["prepare-backdrop", "--input", str(audio_only), "--output", str(output), "--duration", "0"]
                )
            )
        self.assertIn("--duration must be > 0", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
