#!/usr/bin/env python3
"""Offline unit and real-artifact tests for fish_align.py and fish_audio.py align."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPTS_DIR = Path(__file__).resolve().parent
FISH_ALIGN_PATH = SCRIPTS_DIR / "fish_align.py"
FISH_AUDIO_PATH = SCRIPTS_DIR / "fish_audio.py"

CASE_20261130_DIR = Path(
    "/Volumes/外接硬盘/Users/yesone/project/lov-talk/cases/20261130_从反脆弱看AI扩散/subtitles"
)
CASE_20261204_DIR = Path(
    "/Volumes/外接硬盘/Users/yesone/project/lov-talk/cases/20261204_GitHub对V100深度优化与老显卡潜力口播/subtitles"
)

sys.dont_write_bytecode = True


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fish_align = _load_module("test_target_fish_align", FISH_ALIGN_PATH)
fish_audio = _load_module("test_target_fish_audio", FISH_AUDIO_PATH)


def _sample_chunked_stt() -> dict:
    return {
        "text": "大家好，今天看苹果、谷歌、微软三大平台。增长9.4%，收入1,000.5万。",
        "asr_text": "大家好，今天看苹果、谷歌、微软三大平台。增长9.4%，收入1,000.5万。",
        "duration": 6.0,
        "provider": "fish-audio",
        "model": "fish-transcribe-1",
        "words": [],
        "segments": [
            {"start": 0.20, "end": 0.40, "text": "大"},
            {"start": 0.40, "end": 0.40, "text": "家"},
            {"start": 0.40, "end": 0.65, "text": "好"},
        ],
        "raw_responses": [
            {
                "index": 0,
                "start": 0.0,
                "end": 3.2,
                "response": {
                    "duration": 3.2,
                    "language_code": "zh",
                    "segments": [
                        {"start": 0.20, "end": 0.40, "text": "大"},
                        {"start": 0.40, "end": 0.40, "text": "家"},
                        {"start": 0.40, "end": 0.65, "text": "好"},
                        {"start": 1.00, "end": 1.25, "text": "今"},
                        {"start": 1.25, "end": 1.50, "text": "天"},
                        {"start": 1.50, "end": 1.75, "text": "看"},
                        {"start": 1.75, "end": 2.10, "text": "苹果"},
                        {"start": 2.15, "end": 2.50, "text": "谷歌"},
                        {"start": 2.55, "end": 2.95, "text": "微软"},
                    ],
                },
            },
            {
                "index": 1,
                "start": 2.2,
                "end": 6.0,
                "response": {
                    "duration": 3.8,
                    "language_code": "zh",
                    "segments": [
                        {"start": 0.00, "end": 0.30, "text": "谷歌"},
                        {"start": 0.35, "end": 0.75, "text": "微软"},
                        {"start": 0.85, "end": 1.15, "text": "三"},
                        {"start": 1.15, "end": 1.35, "text": "大"},
                        {"start": 1.35, "end": 1.75, "text": "平台"},
                        {"start": 2.10, "end": 2.50, "text": "增长"},
                        {"start": 2.50, "end": 2.95, "text": "9.4%"},
                        {"start": 3.05, "end": 3.35, "text": "收入"},
                        {"start": 3.35, "end": 3.70, "text": "1000.5万"},
                    ],
                },
            },
        ],
        "skipped_chunks": [],
        "failures": [],
    }


class ProvenanceAndRebaseTests(unittest.TestCase):
    def test_rejects_whisper_keys_at_all_nesting_levels(self) -> None:
        for marker in ("tokens", "avg_logprob", "compression_ratio", "no_speech_prob"):
            top = _sample_chunked_stt()
            top[marker] = [1, 2]
            with self.assertRaises(ValueError):
                fish_align.build_absolute_segments(top)

            top_seg = _sample_chunked_stt()
            top_seg["segments"][0][marker] = -0.2
            with self.assertRaises(ValueError):
                fish_align.build_absolute_segments(top_seg)

            nested_resp = _sample_chunked_stt()
            nested_resp["raw_responses"][0]["response"][marker] = 1.1
            with self.assertRaises(ValueError):
                fish_align.build_absolute_segments(nested_resp)

            nested_seg = _sample_chunked_stt()
            nested_seg["raw_responses"][1]["response"]["segments"][0][marker] = 0.01
            with self.assertRaises(ValueError):
                fish_align.build_absolute_segments(nested_seg)

    def test_cli_exits_with_code_2_on_whisper_contamination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_stt = _sample_chunked_stt()
            bad_stt["raw_responses"][0]["response"]["segments"][0]["avg_logprob"] = -0.31
            stt_file = Path(tmp, "bad_stt.json")
            script_file = Path(tmp, "lines.txt")
            out_srt = Path(tmp, "out.srt")
            stt_file.write_text(json.dumps(bad_stt), encoding="utf-8")
            script_file.write_text("大家好\n", encoding="utf-8")

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as ctx:
                fish_audio.main(
                    ["align", str(stt_file), "--script", str(script_file), "--srt-output", str(out_srt)]
                )
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("avg_logprob", stderr.getvalue())
            self.assertFalse(out_srt.exists())

    def test_model_failures_and_skipped_chunks_gates(self) -> None:
        wrong_model = _sample_chunked_stt()
        wrong_model["model"] = "grok-stt"
        with self.assertRaises(ValueError):
            fish_align.validate_fish_stt_payload(wrong_model)

        overridden = fish_align.validate_fish_stt_payload(wrong_model, allow_model="grok-stt")
        self.assertEqual(overridden.model, "grok-stt")

        with_failure = _sample_chunked_stt()
        with_failure["failures"] = ["chunk 1 timeout"]
        with self.assertRaises(ValueError):
            fish_align.validate_fish_stt_payload(with_failure)

        with_skipped = _sample_chunked_stt()
        with_skipped["skipped_chunks"] = [{"index": 1, "start": 2.2, "end": 6.0, "reason": "low_energy"}]
        with self.assertRaises(ValueError):
            fish_align.validate_fish_stt_payload(with_skipped)

    def test_chunk_overlap_rebasing_and_zero_length_token_preservation(self) -> None:
        rebased = fish_align.build_absolute_segments(_sample_chunked_stt())
        texts = [seg["text"] for seg in rebased]
        self.assertEqual(
            texts,
            ["大", "家", "好", "今", "天", "看", "苹果", "谷歌", "微软", "三", "大", "平台", "增长", "9.4%", "收入", "1000.5万"],
        )
        starts = [seg["start"] for seg in rebased]
        self.assertEqual(starts, sorted(starts))
        self.assertAlmostEqual(rebased[1]["start"], 0.40)
        self.assertGreater(rebased[1]["end"], rebased[1]["start"])
        self.assertAlmostEqual(rebased[2]["start"], 0.40)
        self.assertAlmostEqual(rebased[9]["start"], 3.05)

    def test_supports_unchunked_single_response_fish_json(self) -> None:
        single = {
            "duration": 2.5,
            "language_code": "zh",
            "segments": [
                {"start": 0.10, "end": 0.45, "text": "你好"},
                {"start": 0.50, "end": 1.10, "text": "世界"},
            ],
        }
        validated = fish_align.validate_fish_stt_payload(single)
        self.assertEqual(validated.model, "fish-transcribe-1")
        self.assertEqual([s["text"] for s in validated.segments], ["你好", "世界"])

        missing_lang = {"duration": 2.5, "segments": [{"start": 0.1, "end": 0.4, "text": "你好"}]}
        with self.assertRaises(ValueError):
            fish_align.validate_fish_stt_payload(missing_lang)


class PunctuationPolicyTests(unittest.TestCase):
    def test_protects_numbers_abbreviations_urls_domains_and_english_lists(self) -> None:
        self.assertEqual(
            fish_align.clean_chinese_caption("增长 9.4%，收入 1,000.5 万，耗时 .5 秒，版本 5.6。"),
            "增长 9.4%收入 1,000.5 万耗时 .5 秒版本 5.6",
        )
        self.assertEqual(
            fish_align.clean_chinese_caption("在U.S.市场，Apple Inc.、Foo Ltd.、Bar Corp.、Baz Co. 均已上线。"),
            "在U.S.市场Apple Inc.、Foo Ltd.、Bar Corp.、Baz Co. 均已上线",
        )
        self.assertEqual(
            fish_align.clean_chinese_caption("详见 https://fish.audio/v1/models?ver=2.1, 或 api.fish.audio/v1/stt.json。"),
            "详见 https://fish.audio/v1/models?ver=2.1 或 api.fish.audio/v1/stt.json",
        )
        self.assertEqual(
            fish_align.clean_chinese_caption("batch 512,32768，支持 OpenAI, Anthropic, Google，但不支持旧版。"),
            "batch 51232768支持 OpenAI, Anthropic, Google但不支持旧版",
        )

    def test_preserves_enumeration_and_semantic_marks(self) -> None:
        raw = "《反脆弱》（2012）：“苹果、谷歌、微软”——真的能防住吗？！：能。"
        self.assertEqual(
            fish_align.clean_chinese_caption(raw),
            "《反脆弱》（2012）：“苹果、谷歌、微软”——真的能防住吗？！：能",
        )

    def test_rejects_dangling_doubled_or_dropped_enumeration_marks(self) -> None:
        for bad in ("、苹果、谷歌", "苹果、谷歌、", "苹果、谷歌、。", "苹果、、谷歌", "苹果、 、谷歌"):
            with self.assertRaises(ValueError, msg=bad):
                fish_align.clean_chinese_caption(bad)

        transcript = "今天我们重点对比苹果、谷歌、微软三大平台的推理延迟。"
        with self.assertRaises(ValueError):
            fish_align.clean_chinese_caption("重点对比苹果 谷歌 微软三大平台", reference_text=transcript)

        self.assertEqual(
            fish_align.clean_chinese_caption("重点对比苹果、谷歌、微软三大平台。", reference_text=transcript),
            "重点对比苹果、谷歌、微软三大平台",
        )


class AlignmentModesAndCliTests(unittest.TestCase):
    def test_fish_audio_align_runs_completely_offline_without_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stt_file = Path(tmp, "stt.json")
            script_file = Path(tmp, "lines.txt")
            audio_file = Path(tmp, "voice.wav")
            srt_file = Path(tmp, "captions.srt")
            json_file = Path(tmp, "captions.json")
            tsv_file = Path(tmp, "review.tsv")

            stt_bytes = json.dumps(_sample_chunked_stt(), ensure_ascii=False).encode("utf-8")
            stt_file.write_bytes(stt_bytes)
            audio_bytes = b"RIFF-fake-locked-voiceover"
            audio_file.write_bytes(audio_bytes)
            script_file.write_text(
                "大家好，今天看苹果、谷歌、微软三大平台。\n增长 9.4%，收入 1,000.5 万。\n",
                encoding="utf-8",
            )

            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(fish_audio, "_api_key", side_effect=AssertionError("_api_key called")),
                mock.patch.object(fish_audio, "_base_url", side_effect=AssertionError("_base_url called")),
                mock.patch.object(fish_audio, "_open_api_request", side_effect=AssertionError("network called")),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = fish_audio.main(
                    [
                        "align",
                        str(stt_file),
                        "--script",
                        str(script_file),
                        "--audio",
                        str(audio_file),
                        "--srt-output",
                        str(srt_file),
                        "--json-output",
                        str(json_file),
                        "--review-tsv",
                        str(tsv_file),
                    ]
                )
            self.assertEqual(rc, 0)

            doc = json.loads(json_file.read_text(encoding="utf-8"))
            self.assertEqual(doc["version"], 1)
            self.assertEqual(doc["provider"], "fish.audio")
            self.assertEqual(doc["model"], "fish-transcribe-1")
            self.assertEqual(doc["fps"], 30)
            self.assertEqual(doc["inputSttSha256"], hashlib.sha256(stt_bytes).hexdigest())
            self.assertEqual(doc["audioSha256"], hashlib.sha256(audio_bytes).hexdigest())
            self.assertEqual(len(doc["cues"]), 2)
            self.assertEqual(doc["cues"][0]["text"], "大家好今天看苹果、谷歌、微软三大平台")
            self.assertEqual(doc["cues"][0]["rawText"], "大家好，今天看苹果、谷歌、微软三大平台。")
            self.assertEqual(doc["cues"][1]["text"], "增长 9.4%收入 1,000.5 万")
            self.assertLessEqual(doc["cues"][0]["endSec"], doc["cues"][1]["startSec"])
            self.assertLess(doc["cues"][0]["endFrame"], doc["cues"][1]["startFrame"])

            tsv_rows = [line.split("\t") for line in tsv_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(
                tsv_rows[0],
                ["index", "id", "startSec", "endSec", "text", "sttExcerpt", "status"],
            )
            self.assertEqual(len(tsv_rows), 3)
            self.assertEqual(tsv_rows[1][6], "PENDING")

            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as dup_err:
                fish_audio.main(
                    ["align", str(stt_file), "--script", str(script_file), "--srt-output", str(srt_file)]
                )
            self.assertEqual(dup_err.exception.code, 2)

            with contextlib.redirect_stdout(io.StringIO()):
                rc_overwrite = fish_audio.main(
                    [
                        "--overwrite",
                        "align",
                        str(stt_file),
                        "--script",
                        str(script_file),
                        "--no-clean-punctuation",
                        "--json-output",
                        str(json_file),
                    ]
                )
            self.assertEqual(rc_overwrite, 0)
            raw_doc = json.loads(json_file.read_text(encoding="utf-8"))
            self.assertEqual(raw_doc["cues"][0]["text"], "大家好，今天看苹果、谷歌、微软三大平台。")

    def test_draft_timeline_shapes_overlap_postpone_and_max_delta_gate(self) -> None:
        stt = {
            "duration": 5.0,
            "language_code": "zh",
            "segments": [
                {"start": 0.50, "end": 1.20, "text": "第一句"},
                {"start": 1.24, "end": 2.30, "text": "紧接第二句"},
                {"start": 2.60, "end": 3.80, "text": "第三句"},
            ],
        }
        validated = fish_align.validate_fish_stt_payload(stt)

        flat_list = [
            {"id": "C1", "text": "第一句。", "audioStartSec": 0.52, "audioEndSec": 1.19},
            {"id": "C2", "caption": "紧接第二句，", "audioStartSec": 1.25, "audioEndSec": 2.28},
            {"id": "C3", "caption": "第三句。", "audioStartSec": 2.62, "audioEndSec": 3.79},
        ]
        cues_list, _, delta_list = fish_align.align_draft_timeline(
            flat_list,
            validated,
            fps=30,
            lead_sec=0.12,
            tail_sec=0.10,
        )
        cues_dict, _, delta_dict = fish_align.align_draft_timeline(
            {"lines": flat_list},
            validated,
            fps=30,
            lead_sec=0.12,
            tail_sec=0.10,
        )
        self.assertEqual(cues_list, cues_dict)
        self.assertAlmostEqual(delta_list, delta_dict)

        self.assertGreaterEqual(cues_list[0]["endSec"], 1.20)
        self.assertEqual(cues_list[0]["endFrame"], 39)
        self.assertGreaterEqual(cues_list[1]["startFrame"], cues_list[0]["endFrame"] + 1)
        self.assertLessEqual(cues_list[0]["endSec"], cues_list[1]["startSec"])

        drifted = [
            {"id": "C1", "caption": "第一句", "audioStartSec": 0.95, "audioEndSec": 1.20},
        ]
        with self.assertRaises(ValueError):
            fish_align.align_draft_timeline(drifted, validated, snap_window_sec=0.9, max_snap_delta_sec=0.30)


class RealCaseIntegrationTests(unittest.TestCase):
    def _assert_frozen_contract(self, doc: dict, expected_cues: int) -> None:
        required_top = {
            "version",
            "provider",
            "model",
            "fps",
            "duration",
            "inputSttSha256",
            "audioSha256",
            "maxSnapDeltaSec",
            "cues",
        }
        self.assertEqual(set(doc.keys()), required_top)
        self.assertEqual(doc["version"], 1)
        self.assertEqual(doc["provider"], "fish.audio")
        self.assertEqual(doc["model"], "fish-transcribe-1")
        self.assertEqual(len(doc["inputSttSha256"]), 64)
        cues = doc["cues"]
        self.assertEqual(len(cues), expected_cues)

        required_cue_keys = {
            "id",
            "index",
            "text",
            "rawText",
            "startSec",
            "endSec",
            "startFrame",
            "endFrame",
            "sttStartSec",
            "sttEndSec",
            "sttStartToken",
            "sttEndToken",
        }
        for idx, cue in enumerate(cues):
            self.assertEqual(set(cue.keys()), required_cue_keys)
            self.assertEqual(cue["index"], idx + 1)
            self.assertLess(cue["startSec"], cue["endSec"])
            self.assertLessEqual(cue["startFrame"], cue["endFrame"])
            if idx > 0:
                self.assertLessEqual(cues[idx - 1]["endSec"], cue["startSec"])
                self.assertLess(cues[idx - 1]["endFrame"], cue["startFrame"])

    @unittest.skipUnless(
        (CASE_20261130_DIR / "fish-locked.json").is_file() and (CASE_20261130_DIR / "字幕行.txt").is_file(),
        "real case 20261130 files unavailable",
    )
    def test_cli_script_mode_on_real_20261130_case(self) -> None:
        stt_src = CASE_20261130_DIR / "fish-locked.json"
        script_src = CASE_20261130_DIR / "字幕行.txt"
        before_stt_sha = hashlib.sha256(stt_src.read_bytes()).hexdigest()
        before_script_sha = hashlib.sha256(script_src.read_bytes()).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            srt_out = Path(tmp, "20261130.srt")
            json_out = Path(tmp, "20261130.captions.json")
            tsv_out = Path(tmp, "20261130.review.tsv")

            completed = subprocess.run(
                [
                    sys.executable,
                    str(FISH_AUDIO_PATH),
                    "align",
                    str(stt_src),
                    "--script",
                    str(script_src),
                    "--srt-output",
                    str(srt_out),
                    "--json-output",
                    str(json_out),
                    "--review-tsv",
                    str(tsv_out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, msg=completed.stderr)
            doc = json.loads(json_out.read_text(encoding="utf-8"))
            self._assert_frozen_contract(doc, expected_cues=91)
            self.assertEqual(doc["inputSttSha256"], before_stt_sha)
            self.assertTrue(any("TL1、TL2" in cue["text"] for cue in doc["cues"]))
            self.assertTrue(srt_out.read_text(encoding="utf-8").startswith("1\n"))
            self.assertEqual(len(tsv_out.read_text(encoding="utf-8").splitlines()), 92)

        self.assertEqual(hashlib.sha256(stt_src.read_bytes()).hexdigest(), before_stt_sha)
        self.assertEqual(hashlib.sha256(script_src.read_bytes()).hexdigest(), before_script_sha)

    @unittest.skipUnless(
        (CASE_20261204_DIR / "fish_stt_raw.json").is_file() and (CASE_20261204_DIR / "timeline.json").is_file(),
        "real case 20261204 files unavailable",
    )
    def test_cli_draft_timeline_mode_on_real_20261204_case(self) -> None:
        stt_src = CASE_20261204_DIR / "fish_stt_raw.json"
        timeline_src = CASE_20261204_DIR / "timeline.json"
        before_stt_sha = hashlib.sha256(stt_src.read_bytes()).hexdigest()
        before_timeline_sha = hashlib.sha256(timeline_src.read_bytes()).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            srt_out = Path(tmp, "20261204.srt")
            json_out = Path(tmp, "20261204.captions.json")
            tsv_out = Path(tmp, "20261204.review.tsv")

            completed = subprocess.run(
                [
                    sys.executable,
                    str(FISH_AUDIO_PATH),
                    "align",
                    "--stt-json",
                    str(stt_src),
                    "--draft-timeline",
                    str(timeline_src),
                    "--srt-output",
                    str(srt_out),
                    "--json-output",
                    str(json_out),
                    "--review-tsv",
                    str(tsv_out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, msg=completed.stderr)
            doc = json.loads(json_out.read_text(encoding="utf-8"))
            self._assert_frozen_contract(doc, expected_cues=38)
            self.assertEqual(doc["inputSttSha256"], before_stt_sha)
            self.assertLessEqual(doc["maxSnapDeltaSec"], 0.55)
            cue_l05 = next(c for c in doc["cues"] if c["id"] == "L05")
            self.assertEqual(cue_l05["text"], "实测结果：2.35x、2.97x、4.2x没有增加一件新硬件")
            self.assertEqual(len(tsv_out.read_text(encoding="utf-8").splitlines()), 39)

        self.assertEqual(hashlib.sha256(stt_src.read_bytes()).hexdigest(), before_stt_sha)
        self.assertEqual(hashlib.sha256(timeline_src.read_bytes()).hexdigest(), before_timeline_sha)


if __name__ == "__main__":
    unittest.main()
