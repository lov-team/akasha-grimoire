#!/usr/bin/env python3
"""Behavioral unit tests for validate_card_plan.py and cover_workflow.py."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import cover_workflow  # noqa: E402
import validate_card_plan as card_validator  # noqa: E402


def _make_png(path: Path, size: tuple[int, int], color: tuple[int, int, int], marker_text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    if marker_text:
        draw = ImageDraw.Draw(img)
        font = cover_workflow._load_font(64)
        draw.rectangle((100, 420, size[0] - 100, 620), fill=(15, 15, 20))
        draw.text((130, 470), marker_text, font=font, fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0))
    img.save(path, format="PNG")
    return path


def _make_synthetic_video(path: Path, duration: float = 2.0, with_subtitles: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if with_subtitles:
        srt_path = path.with_suffix(".srt")
        srt_path.write_text("1\n00:00:00,100 --> 00:00:01,500\nburned or muxed subtitle\n", encoding="utf-8")
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=360x640:rate=15:duration={duration}",
            "-i",
            str(srt_path),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:s",
            "mov_text",
            str(path),
        ]
    else:
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=360x640:rate=15:duration={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    assert proc.returncode == 0
    return path


def _valid_observations() -> dict[str, str]:
    return {
        "full": "1024x1536 全图人物面部清晰，主标题笔画无粘连。",
        "thumbnail": "缩小至手机列表尺寸后主标题一秒可读。",
        "reference": "与认可母版的字重、描边层级和留白比例一致。",
        "centerSquareCrop": "中心 1:1 裁切框内完整保留人脸与两行主标题。",
    }


def _all_checks(value: bool = True) -> dict[str, bool]:
    return {
        "text": value,
        "identity": value,
        "template": value,
        "composition": value,
        "safeZone": value,
    }


class ValidateCardPlanTests(unittest.TestCase):
    def test_near_fullscreen_1000x1640_card_passes_geometry_and_reading_budget(self) -> None:
        plan = {
            "canvas": {"width": 1080, "height": 1920},
            "overlays": [
                {
                    "id": "card-01",
                    "kind": "data",
                    "start": 2.0,
                    "end": 5.5,
                    "layout": {"x": 40, "y": 100, "width": 1000, "height": 1640},
                    "fade_in": 0.25,
                    "fade_out": 0.30,
                    "captionsOnTop": True,
                    "text": "数学结构与AI推理链对比：保留率 95%",
                    "nextUnrelatedCueStartSec": 5.6,
                }
            ],
        }
        result = card_validator.validate_card_plan(plan, fps=30.0)
        self.assertTrue(result.valid, msg=f"unexpected issues: {result.issues}")
        self.assertEqual(len(result.cards), 1)
        card = result.cards[0]
        self.assertEqual((card.x, card.y, card.width, card.height), (40, 100, 1000, 1640))
        self.assertGreaterEqual(card.opaque_frames, card.required_opaque_frames)

    def test_corner_badge_420x600_fails_without_explicit_reason_and_passes_with_reason(self) -> None:
        bad_plan = {
            "canvas": {"width": 1080, "height": 1920},
            "overlays": [
                {
                    "id": "badge-01",
                    "start": 1.0,
                    "end": 3.5,
                    "layout": {"x": 620, "y": 140, "width": 420, "height": 600},
                    "fade_in": 0.25,
                    "fade_out": 0.30,
                    "captionsOnTop": True,
                    "text": "关键指标",
                }
            ],
        }
        bad_res = card_validator.validate_card_plan(bad_plan, fps=30.0)
        self.assertFalse(bad_res.valid)
        codes = {issue.code for issue in bad_res.issues}
        self.assertIn("CORNER_BADGE_FORBIDDEN", codes)

        allowed_plan = json.loads(json.dumps(bad_plan))
        allowed_plan["overlays"][0]["allowSmallPipReason"] = "讲话者双手比划空间坐标，需同时保留完整手势"
        ok_res = card_validator.validate_card_plan(allowed_plan, fps=30.0)
        self.assertTrue(ok_res.valid, msg=f"unexpected issues: {ok_res.issues}")

    def test_reading_rate_formula_catches_under_budget_data_card_and_flash_fragment(self) -> None:
        # 24 CJK chars = 24.0 units -> ceil(24 * 30 / 6) = 120 opaque frames (4.0s) required.
        dense_text = "这是一张包含二十四个中文字符的高密度实测数据解释"
        self.assertEqual(card_validator.count_reading_units(dense_text), 24.0)
        self.assertEqual(card_validator.required_reading_frames(24.0, fps=30.0, kind="data"), 120)

        # Units check with mixed CJK, ASCII, and ignored punctuation/spaces:
        # "AI 50%！" -> 'A'(0.6)+'I'(0.6)+' '(0)+'5'(0.6)+'0'(0.6)+'%' (punct=0)+'！'(0) = 2.4
        self.assertAlmostEqual(card_validator.count_reading_units("AI +50%！"), 3.0)

        under_budget_plan = {
            "canvas": {"width": 1080, "height": 1920},
            "cards": [
                {
                    "id": "dense-short",
                    "kind": "data",
                    "start": 3.0,
                    "end": 5.2,  # 66 total frames - 8 fade_in - 9 fade_out = 49 opaque frames < 120
                    "layout": {"x": 40, "y": 100, "width": 1000, "height": 1640},
                    "fade_in": 0.25,
                    "fade_out": 0.30,
                    "captionsOnTop": True,
                    "text": dense_text,
                },
                {
                    "id": "flash-card",
                    "kind": "title",
                    "start": 6.0,
                    "end": 6.5,  # 15 frames < 24 frame minimum
                    "layout": {"x": 40, "y": 100, "width": 1000, "height": 1640},
                    "fade_in": 0.10,
                    "fade_out": 0.10,
                    "captionsOnTop": True,
                    "text": "短",
                },
            ],
        }
        res = card_validator.validate_card_plan(under_budget_plan, fps=30.0)
        self.assertFalse(res.valid)
        by_card = {(issue.card_id, issue.code) for issue in res.issues}
        self.assertIn(("dense-short", "INSUFFICIENT_READING_TIME"), by_card)
        self.assertIn(("flash-card", "FLASH_FRAGMENT"), by_card)

    def test_anti_drag_rejects_card_extended_past_next_unrelated_cue_via_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            captions_path = root / "captions.json"
            captions_path.write_text(
                json.dumps(
                    {
                        "cues": [
                            {"id": "c1", "startSec": 1.0, "endSec": 3.2, "text": "第一句核心实测数据"},
                            {"id": "c2", "startSec": 3.4, "endSec": 6.0, "text": "接下来聊另一个完全不同的话题"},
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            plan_path = root / "plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "canvas": {"width": 1080, "height": 1920},
                        "overlays": [
                            {
                                "id": "dragged-card",
                                "start": 1.0,
                                "end": 4.2,  # Dragged 0.8s past cue c2's 3.4s start!
                                "layout": {"x": 40, "y": 100, "width": 1000, "height": 1640},
                                "fade_in": 0.25,
                                "fade_out": 0.30,
                                "captionsOnTop": True,
                                "text": "核心对比",
                                "cueIds": ["c1"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            report_path = root / "report.json"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = card_validator.main(
                    ["--plan", str(plan_path), "--fps", "30", "--captions", str(captions_path), "--output", str(report_path)]
                )
            self.assertEqual(rc, 1)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertFalse(report["valid"])
            self.assertTrue(any(i["code"] == "CARD_DRAGGED_PAST_NEXT_CUE" for i in report["issues"]))


class CoverWorkflowTests(unittest.TestCase):
    def test_extract_candidates_verifies_clean_source_caches_and_rejects_edited_or_subtitled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_video = _make_synthetic_video(root / "raw-aroll.mp4", duration=2.0)
            edited_copy = root / "final-edited.mp4"
            shutil.copyfile(raw_video, edited_copy)
            work_dir = root / "work"

            # Rejects when source SHA-256 == edited SHA-256
            with self.assertRaises(cover_workflow.CoverWorkflowError) as ctx_dup:
                cover_workflow.extract_candidates(
                    source_video=raw_video,
                    edited_video=edited_copy,
                    work_dir=work_dir,
                )
            self.assertEqual(ctx_dup.exception.code, "COVER_SOURCE_IS_EDITED")

            # Rejects source video with embedded subtitle stream
            subtitled_video = _make_synthetic_video(root / "with-subs.mp4", duration=2.0, with_subtitles=True)
            with self.assertRaises(cover_workflow.CoverWorkflowError) as ctx_sub:
                cover_workflow.extract_candidates(source_video=subtitled_video, work_dir=work_dir)
            self.assertEqual(ctx_sub.exception.code, "COVER_SOURCE_HAS_SUBTITLES")

            # Extracts 10 valid PNG frames + contact sheet from clean source
            distinct_edited = _make_synthetic_video(root / "distinct-final.mp4", duration=1.2)
            manifest = cover_workflow.extract_candidates(
                source_video=raw_video,
                edited_video=distinct_edited,
                work_dir=work_dir,
            )
            self.assertFalse(manifest["cached"])
            self.assertEqual(len(manifest["frames"]), 10)
            self.assertTrue(Path(manifest["contactSheet"]).is_file())
            for frame in manifest["frames"]:
                raw_bytes = Path(frame["path"]).read_bytes()
                self.assertEqual(int.from_bytes(raw_bytes[:4], "big"), 0x89504E47)
                w, h, _, _ = cover_workflow.parse_png_ihdr(raw_bytes)
                self.assertEqual((w, h), (360, 640))

            # Second run with identical source SHA-256 hits idempotent cache
            cached_manifest = cover_workflow.extract_candidates(
                source_video=raw_video,
                edited_video=distinct_edited,
                work_dir=work_dir,
            )
            self.assertTrue(cached_manifest["cached"])
            self.assertEqual(cached_manifest["sourceSha256"], manifest["sourceSha256"])

    def test_quota_gate_and_started_uncertain_crash_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            portrait = _make_png(root / "inputs" / "portrait.png", (720, 1280), (45, 70, 110))
            scene = _make_png(root / "inputs" / "scene.png", (720, 1280), (30, 50, 60))
            template = _make_png(root / "inputs" / "template.png", (1080, 1440), (20, 20, 25))
            work_dir = root / "work"

            cover_workflow.init_workflow(
                work_dir=work_dir,
                title="为什么AI先突破数学",
                background_regime="original_scene",
                portrait=portrait,
                scene=scene,
                reference_template=template,
            )
            prompt = cover_workflow.build_prompt(cover_workflow.load_state(work_dir))
            self.assertIn("[FIXED TEMPLATE STRUCTURE]", prompt)
            self.assertIn("为什么AI先突破数学", prompt)
            self.assertIn("ORIGINAL SCENE CONSOLIDATION", prompt)

            observed_on_disk_during_call: list[str] = []

            def crashing_runner(cmd: list[str], output_path: Path, attempt: dict[str, Any]) -> int:
                # Verify generate_openai_image.py path and --image edit bindings are wired
                self.assertIn(str(cover_workflow.GENERATE_OPENAI_IMAGE_SCRIPT), cmd)
                self.assertEqual(cmd.count("--image"), 3)
                # Verify started_uncertain was persisted to disk BEFORE runner finished!
                disk_state = json.loads((work_dir / "cover-state.json").read_text(encoding="utf-8"))
                observed_on_disk_during_call.append(disk_state["attempts"][-1]["status"])
                raise RuntimeError("simulated mid-flight network drop")

            with self.assertRaises(cover_workflow.CoverWorkflowError) as crash_ctx:
                cover_workflow.generate_cover(work_dir=work_dir, runner=crashing_runner)
            self.assertEqual(crash_ctx.exception.code, "COVER_UNCERTAIN_ATTEMPT")
            self.assertEqual(observed_on_disk_during_call, ["started_uncertain"])

            # Automatic retry MUST be blocked while started_uncertain is unresolved
            with self.assertRaises(cover_workflow.CoverWorkflowError) as retry_ctx:
                cover_workflow.generate_cover(work_dir=work_dir, dry_run=True)
            self.assertEqual(retry_ctx.exception.code, "COVER_UNCERTAIN_ATTEMPT")

            # Granting a batch is also blocked while uncertain
            with self.assertRaises(cover_workflow.CoverWorkflowError) as grant_ctx:
                cover_workflow.grant_batch(work_dir=work_dir, authorize_additional=True)
            self.assertEqual(grant_ctx.exception.code, "COVER_UNCERTAIN_ATTEMPT")

            # Resolve uncertain as failed (still counts as 1 of 3 authorized calls — no silent free refund)
            cover_workflow.resolve_uncertain(work_dir=work_dir, outcome="failed", reason="confirmed upstream timeout")

            # Use remaining 2 of the initial 3-shot quota
            gen2 = cover_workflow.generate_cover(work_dir=work_dir, dry_run=True)
            self.assertEqual(gen2["usedAttempts"], 2)
            gen3 = cover_workflow.generate_cover(work_dir=work_dir, dry_run=True)
            self.assertEqual(gen3["usedAttempts"], 3)

            # 4th call hits 3-shot quota gate!
            with self.assertRaises(cover_workflow.CoverWorkflowError) as quota_ctx:
                cover_workflow.generate_cover(work_dir=work_dir, dry_run=True)
            self.assertEqual(quota_ctx.exception.code, "COVER_QUOTA_EXCEEDED")

            # Explicit grant-batch --authorize-additional unlocks +3 calls
            granted = cover_workflow.grant_batch(work_dir=work_dir, authorize_additional=True)
            self.assertEqual(granted["authorized"], 6)
            gen4 = cover_workflow.generate_cover(work_dir=work_dir, dry_run=True)
            self.assertEqual(gen4["usedAttempts"], 4)

    def test_byte_binding_lexicographic_rollback_and_stagnant_pause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            portrait = _make_png(root / "portrait.png", (720, 1280), (60, 80, 100))
            template = _make_png(root / "template.png", (1080, 1440), (25, 25, 35))
            work_dir = root / "work"

            cover_workflow.init_workflow(
                work_dir=work_dir,
                title="算力与规律|谁决定上限",
                background_regime="themed_window",
                portrait=portrait,
                reference_template=template,
            )

            call_counter = 0

            def distinct_runner(cmd: list[str], output_path: Path, attempt: dict[str, Any]) -> int:
                nonlocal call_counter
                call_counter += 1
                _make_png(output_path, (1080, 1440), (30 + call_counter * 25, 45, 70), f"cand-{call_counter}")
                return 0

            # Turn 1: Generate candidate 1 & review with [0 critical, 1 major, 1 minor]
            g1 = cover_workflow.generate_cover(work_dir=work_dir, runner=distinct_runner)
            cand1 = g1["candidate"]
            cand1_path = work_dir / cand1["file"]

            # Reject reviewing reference template instead of registered candidate
            with self.assertRaises(cover_workflow.CoverWorkflowError) as bind_tpl_ctx:
                cover_workflow.review_candidate(
                    work_dir=work_dir,
                    review_report={
                        "status": "repair",
                        "reviewedImage": str(template),
                        "checks": _all_checks(False),
                        "observations": _valid_observations(),
                        "issues": [
                            {
                                "key": "bg-clutter",
                                "category": "background",
                                "severity": "major",
                                "target": "upper-right",
                                "reason": "window grid too busy",
                                "fix": "soften background window",
                            }
                        ],
                    },
                )
            self.assertEqual(bind_tpl_ctx.exception.code, "COVER_REVIEW_BINDING")

            # Reject unregistered PIL-edited copy of candidate 1
            pil_tampered = root / "tampered-copy.png"
            with Image.open(cand1_path) as im:
                edited = im.copy()
                edited.putpixel((0, 0), (254, 1, 2))
                edited.save(pil_tampered, format="PNG")
            with self.assertRaises(cover_workflow.CoverWorkflowError) as bind_edit_ctx:
                cover_workflow.review_candidate(
                    work_dir=work_dir,
                    review_report={
                        "status": "repair",
                        "reviewedImage": str(pil_tampered),
                        "checks": _all_checks(False),
                        "observations": _valid_observations(),
                        "issues": [
                            {
                                "key": "bg-clutter",
                                "category": "background",
                                "severity": "major",
                                "target": "upper-right",
                                "reason": "window grid too busy",
                                "fix": "soften background window",
                            }
                        ],
                    },
                )
            self.assertEqual(bind_edit_ctx.exception.code, "COVER_REVIEW_BINDING")

            # Valid review on candidate 1: [0, 1, 1] -> establishes bestId = cand1
            rev1 = cover_workflow.review_candidate(
                work_dir=work_dir,
                review_report={
                    "status": "repair",
                    "reviewedImage": str(cand1_path),
                    "checks": {**_all_checks(True), "composition": False},
                    "observations": _valid_observations(),
                    "issues": [
                        {
                            "key": "bg-clutter",
                            "category": "background",
                            "severity": "major",
                            "target": "upper-right",
                            "reason": "window grid competes with title",
                            "fix": "darken upper-right window",
                        },
                        {
                            "key": "shadow-soft",
                            "category": "text",
                            "severity": "minor",
                            "target": "subtitle",
                            "reason": "stroke slightly thin",
                            "fix": "thicken dark stroke",
                        },
                    ],
                },
            )
            self.assertEqual(rev1["bestId"], cand1["id"])
            self.assertEqual(rev1["severityVector"], [0, 1, 1])
            self.assertEqual(rev1["stagnant"], 0)

            # Turn 2: Generate candidate 2 -> fixes background/stroke, but introduces 1 CRITICAL face drift [1, 0, 0]!
            g2 = cover_workflow.generate_cover(work_dir=work_dir, runner=distinct_runner)
            cand2 = g2["candidate"]
            rev2 = cover_workflow.review_candidate(
                work_dir=work_dir,
                review_report={
                    "status": "repair",
                    "reviewedImage": str(work_dir / cand2["file"]),
                    "checks": {**_all_checks(True), "identity": False},
                    "observations": _valid_observations(),
                    "issues": [
                        {
                            "key": "face-drift",
                            "category": "identity",
                            "severity": "critical",
                            "target": "speaker-face",
                            "reason": "speaker facial structure drifted away from portrait frame",
                            "fix": "re-anchor exact portrait identity from Image 1",
                        }
                    ],
                },
            )
            # Automatic rollback: keeps cand1 as bestId!
            self.assertEqual(rev2["bestId"], cand1["id"])
            self.assertTrue(rev2["rolledBack"])
            self.assertEqual(rev2["stagnant"], 1)

            # Turn 3: Generate candidate 3 -> [0, 1, 2] (still worse than cand1's [0, 1, 1]) -> stagnant == 2 -> paused_no_progress!
            g3 = cover_workflow.generate_cover(work_dir=work_dir, runner=distinct_runner)
            cand3 = g3["candidate"]
            rev3 = cover_workflow.review_candidate(
                work_dir=work_dir,
                review_report={
                    "status": "repair",
                    "reviewedImage": str(work_dir / cand3["file"]),
                    "checks": {**_all_checks(True), "composition": False},
                    "observations": _valid_observations(),
                    "issues": [
                        {
                            "key": "bg-clutter",
                            "category": "background",
                            "severity": "major",
                            "target": "upper-right",
                            "reason": "still busy",
                            "fix": "replace window with dark matte",
                        },
                        {
                            "key": "kerning-1",
                            "category": "text",
                            "severity": "minor",
                            "target": "line-1",
                            "reason": "tight kerning",
                            "fix": "widen spacing",
                        },
                        {
                            "key": "edge-halo",
                            "category": "quality",
                            "severity": "minor",
                            "target": "shoulder",
                            "reason": "slight rim halo",
                            "fix": "clean shoulder edge",
                        },
                    ],
                },
            )
            self.assertEqual(rev3["bestId"], cand1["id"])
            self.assertEqual(rev3["stagnant"], 2)
            self.assertEqual(rev3["status"], "paused_no_progress")
            self.assertEqual(rev3["stopReason"], "no_progress")

            # Even if quota is granted, no_progress blocks generation until revise-strategy is called!
            cover_workflow.grant_batch(work_dir=work_dir, authorize_additional=True)
            with self.assertRaises(cover_workflow.CoverWorkflowError) as paused_ctx:
                cover_workflow.generate_cover(work_dir=work_dir, runner=distinct_runner)
            self.assertEqual(paused_ctx.exception.code, "COVER_NO_PROGRESS_PAUSED")

            # Revise strategy unpauses and allows Turn 4 to complete cleanly
            cover_workflow.revise_strategy(
                work_dir=work_dir,
                strategy="保留 cand1 人像，将右上背景窗口缩小并整体压暗 40%",
            )
            g4 = cover_workflow.generate_cover(work_dir=work_dir, runner=distinct_runner)
            cand4 = g4["candidate"]
            rev4 = cover_workflow.review_candidate(
                work_dir=work_dir,
                review_report={
                    "status": "completed",
                    "reviewedImage": str(work_dir / cand4["file"]),
                    "checks": _all_checks(True),
                    "observations": _valid_observations(),
                    "issues": [],
                },
            )
            self.assertEqual(rev4["status"], "completed")
            self.assertEqual(rev4["bestId"], cand4["id"])
            self.assertTrue((work_dir / "cover-final.png").is_file())

    def test_preflight_outputs_board_and_catches_center_crop_and_ui_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cover_png = _make_png(root / "cover.png", (1080, 1440), (24, 30, 44), "SAFE CENTER TITLE")

            # Safe title box inside central 1:1 crop [180..1260] and clear of UI overlays
            safe_out = root / "preflight-safe"
            with contextlib.redirect_stdout(io.StringIO()):
                rc_safe = cover_workflow.main(
                    [
                        "preflight",
                        "--image",
                        str(cover_png),
                        "--output-dir",
                        str(safe_out),
                        "--aspect-targets",
                        "3:4,9:16,16:9,16:10",
                        "--title-box",
                        "80,380,860,260",
                    ]
                )
            self.assertEqual(rc_safe, 0)
            safe_json = json.loads((safe_out / "preflight.json").read_text(encoding="utf-8"))
            self.assertTrue(safe_json["passed"])
            self.assertTrue(safe_json["checks"]["survivesCenterSquareCrop"])
            self.assertTrue(safe_json["checks"]["survivesPlatformUiOverlays"])
            self.assertTrue((safe_out / "cover-preflight-board.jpg").is_file())
            self.assertTrue((safe_out / "crop-1x1.png").is_file())
            self.assertTrue((safe_out / "thumb-mobile-270x360.png").is_file())
            for slug, expected_size in (
                ("aspect-3x4.png", (1080, 1440)),
                ("aspect-9x16.png", (1080, 1920)),
                ("aspect-16x9.png", (1920, 1080)),
                ("aspect-16x10.png", (1920, 1200)),
            ):
                with Image.open(safe_out / slug) as adapted:
                    self.assertEqual(adapted.size, expected_size)

            # Unsafe title box near bottom edge (y=1180..1380 -> clipped by y=1260 1:1 crop and y=1296 UI bar)
            clip_out = root / "preflight-clipped"
            clip_res = cover_workflow.preflight_cover(
                image_path=cover_png,
                output_dir=clip_out,
                title_box="80,1180,860,200",
            )
            self.assertFalse(clip_res["passed"])
            self.assertFalse(clip_res["checks"]["survivesCenterSquareCrop"])
            self.assertFalse(clip_res["checks"]["survivesPlatformUiOverlays"])

            # Reject JPEG disguised with .png extension
            fake_png = root / "disguised.png"
            Image.new("RGB", (1080, 1440), (10, 20, 30)).save(fake_png, format="JPEG")
            with self.assertRaises(cover_workflow.CoverWorkflowError) as bad_png_ctx:
                cover_workflow.preflight_cover(image_path=fake_png, output_dir=root / "bad-out")
            self.assertEqual(bad_png_ctx.exception.code, "COVER_INVALID_PNG")

            # Auto-detection (no --title-box) detects high-contrast title strokes
            auto_out = root / "preflight-auto"
            auto_res = cover_workflow.preflight_cover(image_path=cover_png, output_dir=auto_out)
            self.assertEqual(auto_res["titleSafeBox"]["source"], "detected")
            self.assertTrue(auto_res["passed"])

    def test_cli_end_to_end_dry_run_and_review_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_video = _make_synthetic_video(root / "source.mp4", duration=1.6)
            work_dir = root / "cli-work"
            prompt_file = root / "prompt.txt"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    cover_workflow.main(["extract-candidates", "--source-video", str(raw_video), "--work-dir", str(work_dir)]),
                    0,
                )
                self.assertEqual(
                    cover_workflow.main(
                        [
                            "init",
                            "--work-dir",
                            str(work_dir),
                            "--title",
                            "规律与结构|AI的下一步",
                            "--background-regime",
                            "fixed_spotlight",
                            "--portrait-index",
                            "1",
                            "--scene-index",
                            "4",
                        ]
                    ),
                    0,
                )
                self.assertEqual(
                    cover_workflow.main(["build-prompt", "--work-dir", str(work_dir), "--output", str(prompt_file)]),
                    0,
                )
                self.assertIn("FIXED SPOTLIGHT DESIGN", prompt_file.read_text(encoding="utf-8"))
                self.assertEqual(
                    cover_workflow.main(["generate", "--work-dir", str(work_dir), "--size", "1024x1536", "--dry-run"]),
                    0,
                )
                state = cover_workflow.load_state(work_dir)
                cand_file = work_dir / state["candidates"][0]["file"]
                review_path = root / "review.json"
                review_path.write_text(
                    json.dumps(
                        {
                            "status": "completed",
                            "reviewedImage": str(cand_file),
                            "checks": _all_checks(True),
                            "observations": _valid_observations(),
                            "issues": [],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(
                    cover_workflow.main(["review", "--work-dir", str(work_dir), "--review-json", str(review_path)]),
                    0,
                )
            self.assertTrue((work_dir / "cover-final.png").is_file())


if __name__ == "__main__":
    unittest.main()
