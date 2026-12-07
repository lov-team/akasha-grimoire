from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


SCRIPTS_DIR = Path(__file__).resolve().parent


def load_script_module(module_name: str, filename: str):
    path = SCRIPTS_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


timeline_view = load_script_module("timeline_view", "timeline_view.py")
audit_speech_cuts = load_script_module("audit_speech_cuts", "audit_speech_cuts.py")
check_encoded_vision = load_script_module("check_encoded_vision", "check_encoded_vision.py")


def write_pcm_wav(path: Path, samples: np.ndarray, rate: int = 16000) -> None:
    clipped = np.clip(samples, -1.0, 0.999969)
    pcm16 = np.round(clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm16.tobytes())


def synthetic_speech_signal(duration_sec: float, rate: int = 16000, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(round(duration_sec * rate))
    t = np.arange(n, dtype=np.float64) / float(rate)
    # Rich multi-harmonic non-periodic voice-band signal (300-1400 Hz) modulated by aperiodic syllabic envelope
    mod1 = 0.55 + 0.45 * np.sin(2.0 * np.pi * 3.1 * t + 0.4) * np.cos(2.0 * np.pi * 1.37 * t)
    fm = 18.0 * np.sin(2.0 * np.pi * 2.3 * t)
    carrier = (
        0.16 * np.sin(2.0 * np.pi * 310.0 * t + fm)
        + 0.11 * np.sin(2.0 * np.pi * 540.0 * t + 0.7 * fm + 0.3)
        + 0.07 * np.sin(2.0 * np.pi * 890.0 * t + 0.4 * fm + 1.1)
        + 0.04 * np.sin(2.0 * np.pi * 1320.0 * t + 1.7)
    )
    # Smooth low-amplitude broadband voice texture inside speech band
    noise = rng.normal(0.0, 0.015, size=n)
    noise = np.convolve(noise, np.ones(9) / 9.0, mode="same")
    return mod1 * carrier + noise


class RuntimeDependencyBoundaryTests(unittest.TestCase):
    def test_no_scipy_or_cv2_imported(self) -> None:
        self.assertNotIn("scipy", sys.modules)
        self.assertNotIn("cv2", sys.modules)


class AuditSpeechCutsTests(unittest.TestCase):
    def test_correlate_valid_fft_matches_numpy_correlate(self) -> None:
        rng = np.random.default_rng(7)
        y = rng.normal(size=1500)
        x = rng.normal(size=420)
        expected = np.correlate(y, x, mode="valid")
        actual = audit_speech_cuts.correlate_valid_fft(y, x)
        self.assertEqual(actual.shape, expected.shape)
        self.assertTrue(np.allclose(actual, expected, atol=1e-9, rtol=1e-9))

    def test_normalize_retained_mapping_supports_lov_talk_edl_variants(self) -> None:
        tuple_edl = {"fps": 30, "keeps": [[0, 45], [60, 120]]}
        spans = audit_speech_cuts.normalize_retained_mapping(tuple_edl)
        self.assertEqual(len(spans), 2)
        self.assertAlmostEqual(spans[0]["sourceStart"], 0.0)
        self.assertAlmostEqual(spans[0]["sourceEnd"], 1.5)
        self.assertAlmostEqual(spans[1]["sourceStart"], 2.0)
        self.assertAlmostEqual(spans[1]["sourceEnd"], 4.0)
        self.assertAlmostEqual(spans[1]["targetStart"], 1.5)
        self.assertAlmostEqual(spans[1]["targetEnd"], 3.5)

        obj_edl = {
            "fps": 30,
            "keeps": [
                {"first": 30, "stop": 90, "output_first": 0},
                {"first": 120, "stop": 180, "output_first": 60},
            ],
        }
        spans2 = audit_speech_cuts.normalize_retained_mapping(obj_edl)
        self.assertEqual(len(spans2), 2)
        self.assertAlmostEqual(spans2[0]["sourceStart"], 1.0)
        self.assertAlmostEqual(spans2[1]["targetEnd"], 4.0)

    def test_exact_match_passes_shifted_fails_and_seam_jump_flags(self) -> None:
        rate = 16000
        source = synthetic_speech_signal(8.0, rate=rate)
        # Keep [0.5, 3.5] (3.0s) and [4.5, 7.5] (3.0s) -> 6.0s edited audio with seam at 3.0s
        seg1 = source[int(0.5 * rate) : int(3.5 * rate)]
        seg2 = source[int(4.5 * rate) : int(7.5 * rate)]
        # Smooth 5ms cross-fade / taper at cut so baseline seam has no artificial step jump
        fade = np.linspace(0.0, 1.0, 64)
        seg1_clean = seg1.copy()
        seg2_clean = seg2.copy()
        seg1_clean[-64:] *= fade[::-1]
        seg2_clean[:64] *= fade
        edited_clean = np.concatenate([seg1_clean, seg2_clean])

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_wav = tmp_dir / "source.wav"
            clean_wav = tmp_dir / "clean.wav"
            shifted_wav = tmp_dir / "shifted.wav"
            click_wav = tmp_dir / "click.wav"
            mapping_json = tmp_dir / "edl.json"

            write_pcm_wav(src_wav, source, rate=rate)
            write_pcm_wav(clean_wav, edited_clean, rate=rate)
            mapping_json.write_text(
                json.dumps({"fps": 30, "keeps": [[15, 105], [135, 225]]}),
                encoding="utf-8",
            )

            # 1. Exact match passes with exit code 0
            clean_report_path = tmp_dir / "report_clean.json"
            rc_clean = audit_speech_cuts.main(
                [
                    "--source",
                    str(src_wav),
                    "--actual",
                    str(clean_wav),
                    "--mapping",
                    str(mapping_json),
                    "--output",
                    str(clean_report_path),
                ]
            )
            self.assertEqual(rc_clean, 0)
            clean_report = json.loads(clean_report_path.read_text(encoding="utf-8"))
            self.assertEqual(clean_report["status"], "pass")
            self.assertFalse(clean_report["listened"])
            self.assertEqual(clean_report["seams"][0]["flags"], [])
            self.assertTrue(clean_report["inputs"]["sourceSha256"])

            # 2. Seeded +60ms shift fails with speech_offset_exceeds_limit and exit code 2
            shift_samples = int(round(0.060 * rate))
            edited_shifted = np.concatenate([np.zeros(shift_samples), edited_clean[:-shift_samples]])
            write_pcm_wav(shifted_wav, edited_shifted, rate=rate)
            shifted_report_path = tmp_dir / "report_shifted.json"
            rc_shift = audit_speech_cuts.main(
                [
                    "--source",
                    str(src_wav),
                    "--actual",
                    str(shifted_wav),
                    "--mapping",
                    str(mapping_json),
                    "--output",
                    str(shifted_report_path),
                ]
            )
            self.assertEqual(rc_shift, 2)
            shifted_report = json.loads(shifted_report_path.read_text(encoding="utf-8"))
            self.assertEqual(shifted_report["status"], "fail")
            window_reasons = [w["reason"] for w in shifted_report["alignment"]["windows"]]
            self.assertIn("speech_offset_exceeds_limit", window_reasons)

            # 3. Seeded 0.6 step discontinuity at seam (3.0s) flags large_sample_jump and exits 2
            edited_click = edited_clean.copy()
            seam_idx = int(round(3.0 * rate))
            edited_click[seam_idx] = min(0.95, float(edited_click[seam_idx - 1]) + 0.62)
            write_pcm_wav(click_wav, edited_click, rate=rate)
            click_report_path = tmp_dir / "report_click.json"
            rc_click = audit_speech_cuts.main(
                [
                    "--source",
                    str(src_wav),
                    "--actual",
                    str(click_wav),
                    "--mapping",
                    str(mapping_json),
                    "--output",
                    str(click_report_path),
                ]
            )
            self.assertEqual(rc_click, 2)
            click_report = json.loads(click_report_path.read_text(encoding="utf-8"))
            self.assertEqual(click_report["status"], "fail")
            self.assertIn("large_sample_jump", click_report["seams"][0]["flags"])

            # 4. Seeded >=3 near-clip samples (|x| >= 0.999) near seam flags possible_clipping and exits 2
            clip_wav = tmp_dir / "clipped.wav"
            edited_clipped = edited_clean.copy()
            edited_clipped[seam_idx + 2 : seam_idx + 6] = 0.9999
            write_pcm_wav(clip_wav, edited_clipped, rate=rate)
            clip_rep_path = tmp_dir / "report_clipped.json"
            rc_clipped = audit_speech_cuts.main(
                [
                    "--source",
                    str(src_wav),
                    "--actual",
                    str(clip_wav),
                    "--mapping",
                    str(mapping_json),
                    "--output",
                    str(clip_rep_path),
                ]
            )
            self.assertEqual(rc_clipped, 2)
            clip_rep = json.loads(clip_rep_path.read_text(encoding="utf-8"))
            self.assertIn("possible_clipping", clip_rep["seams"][0]["flags"])

            # With --allow-seam-warnings, exit code becomes 0 while preserving seam flags
            warn_report_path = tmp_dir / "report_click_warn.json"
            rc_warn = audit_speech_cuts.main(
                [
                    "--source",
                    str(src_wav),
                    "--actual",
                    str(click_wav),
                    "--mapping",
                    str(mapping_json),
                    "--output",
                    str(warn_report_path),
                    "--allow-seam-warnings",
                ]
            )
            self.assertEqual(rc_warn, 0)
            warn_report = json.loads(warn_report_path.read_text(encoding="utf-8"))
            self.assertIn("large_sample_jump", warn_report["seams"][0]["flags"])


class CheckEncodedVisionTests(unittest.TestCase):
    def test_card_norm_preserves_signs_decimals_percents_and_comparators(self) -> None:
        norm = check_encoded_vision.card_norm
        self.assertEqual(norm("增长 -9.4%"), norm("增长 −9.4%"))
        self.assertEqual(norm("增长 -9.4%"), norm("增长 ﹣9.4%"))
        self.assertNotEqual(norm("增长 -9.4%"), norm("增长 9.4%"))
        self.assertNotEqual(norm("增长 -9.4%"), norm("增长 -9.4"))
        self.assertNotEqual(norm("增长 -9.4%"), norm("增长 -94%"))
        self.assertNotEqual(norm("延迟 ≤ 1.5ms"), norm("延迟 ≥ 1.5ms"))
        self.assertNotEqual(norm("A ≠ B"), norm("A = B"))

    def test_dropped_minus_or_percent_never_passes_silently(self) -> None:
        cues = [{"id": "c1", "startFrame": 0, "endFrame": 30, "text": "增长 -9.4%"}]
        samples_missing_minus = [
            {
                "file": "sample_00000.png",
                "width": 1080,
                "height": 1920,
                "textBoxes": [{"text": "增长 9.4%", "confidence": 0.99, "box": {"x": 200, "y": 1450, "w": 420, "h": 70}}],
                "faces": [],
            }
        ]
        res_minus = check_encoded_vision.inspect_encoded_vision([14], samples_missing_minus, cues=cues)
        self.assertEqual(res_minus["status"], "pending")
        self.assertEqual(len(res_minus["pending"]), 1)
        self.assertEqual(res_minus["pending"][0]["reason"], "unmatched_expected_text")

        samples_missing_pct = [
            {
                "file": "sample_00000.png",
                "width": 1080,
                "height": 1920,
                "textBoxes": [{"text": "增长 -9.4", "confidence": 0.99, "box": {"x": 200, "y": 1450, "w": 420, "h": 70}}],
                "faces": [],
            }
        ]
        res_pct = check_encoded_vision.inspect_encoded_vision([14], samples_missing_pct, cues=cues)
        self.assertEqual(res_pct["status"], "pending")
        self.assertEqual(len(res_pct["pending"]), 1)

    def test_safe_margin_and_face_overlap_respects_covers_speaker(self) -> None:
        cues = [{"id": "c1", "startFrame": 10, "endFrame": 30, "text": "核心结论"}]
        # Out-of-margin box (x=20 < 54) + overlaps face on A-roll frame
        sample = {
            "file": "sample_00000.png",
            "width": 1080,
            "height": 1920,
            "textBoxes": [{"text": "核心结论", "confidence": 0.98, "box": {"x": 20, "y": 900, "w": 360, "h": 80}}],
            "faces": [{"confidence": 0.99, "box": {"x": 250, "y": 760, "w": 320, "h": 380}}],
        }
        res_aroll = check_encoded_vision.inspect_encoded_vision([19], [sample], cues=cues, cards=[])
        self.assertEqual(res_aroll["status"], "fail")
        reasons = {item["reason"] for item in res_aroll["failures"]}
        self.assertIn("text_outside_safe_margin", reasons)
        self.assertIn("caption_overlaps_face", reasons)

        # Now place box inside safe margin [54, 1026], still overlapping face coordinates,
        # while an active 1000x1640 near-fullscreen card (default coversSpeaker=True) hides the A-roll speaker.
        sample_in_margin = {
            "file": "sample_00000.png",
            "width": 1080,
            "height": 1920,
            "textBoxes": [{"text": "核心结论", "confidence": 0.98, "box": {"x": 260, "y": 900, "w": 360, "h": 80}}],
            "faces": [{"confidence": 0.99, "box": {"x": 250, "y": 760, "w": 320, "h": 380}}],
        }
        fullscreen_cards = [
            {
                "id": "v2-card",
                "startFrame": 0,
                "endFrame": 60,
                "box": {"x": 40, "y": 100, "w": 1000, "h": 1640},
                "regions": [],
            }
        ]
        res_covered = check_encoded_vision.inspect_encoded_vision(
            [19],
            [sample_in_margin],
            cues=cues,
            cards=fullscreen_cards,
        )
        self.assertEqual(res_covered["status"], "pass")
        self.assertEqual(res_covered["failures"], [])

    def test_delayed_card_region_premature_leak_and_nearest_neighbor_ownership(self) -> None:
        cards = [
            {
                "id": "card-compare",
                "startFrame": 10,
                "endFrame": 90,
                "box": {"x": 40, "y": 100, "w": 1000, "h": 1640},
                "regions": [
                    {
                        "id": "left-pct",
                        "text": "%",
                        "showStartFrame": 10,
                        "showEndFrame": 90,
                        "bounds": {"x": 0.10, "y": 0.30, "w": 0.20, "h": 0.10},
                    },
                    {
                        "id": "right-pct-delayed",
                        "text": "%",
                        "showStartFrame": 50,
                        "showEndFrame": 90,
                        "bounds": {"x": 0.70, "y": 0.30, "w": 0.20, "h": 0.10},
                    },
                ],
            }
        ]
        left_box = {"x": 180, "y": 640, "w": 45, "h": 55}
        right_box = {"x": 820, "y": 640, "w": 45, "h": 55}

        # Case A: At frame 49 (showStartFrame - 1), ONLY left '%' is visible; at frame 69 both are visible -> PASS!
        samples_clean = [
            {"file": "f49.png", "width": 1080, "height": 1920, "textBoxes": [{"text": "%", "confidence": 0.99, "box": left_box}], "faces": []},
            {
                "file": "f69.png",
                "width": 1080,
                "height": 1920,
                "textBoxes": [
                    {"text": "%", "confidence": 0.99, "box": left_box},
                    {"text": "%", "confidence": 0.99, "box": right_box},
                ],
                "faces": [],
            },
        ]
        res_clean = check_encoded_vision.inspect_encoded_vision([49, 69], samples_clean, cards=cards)
        self.assertEqual(res_clean["status"], "pass")
        self.assertEqual(res_clean["failures"], [])

        # Case B: At frame 49 (showStartFrame - 1), right '%' leaked early -> FAIL premature_card_text_reveal!
        samples_leaked = [
            {
                "file": "f49.png",
                "width": 1080,
                "height": 1920,
                "textBoxes": [
                    {"text": "%", "confidence": 0.99, "box": left_box},
                    {"text": "%", "confidence": 0.99, "box": right_box},
                ],
                "faces": [],
            },
            {
                "file": "f69.png",
                "width": 1080,
                "height": 1920,
                "textBoxes": [
                    {"text": "%", "confidence": 0.99, "box": left_box},
                    {"text": "%", "confidence": 0.99, "box": right_box},
                ],
                "faces": [],
            },
        ]
        res_leak = check_encoded_vision.inspect_encoded_vision([49, 69], samples_leaked, cards=cards)
        self.assertEqual(res_leak["status"], "fail")
        self.assertEqual(len(res_leak["failures"]), 1)
        self.assertEqual(res_leak["failures"][0]["reason"], "premature_card_text_reveal")
        self.assertEqual(res_leak["failures"][0]["regionId"], "right-pct-delayed")

    def test_real_macos_vision_ocr_on_synthetic_chinese_png_and_encoded_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            frames_dir = tmp_dir / "frames"
            frames_dir.mkdir(parents=True, exist_ok=True)
            png_path = frames_dir / "frame_00000.png"

            img = Image.new("RGB", (1080, 1920), (20, 24, 32))
            draw = ImageDraw.Draw(img)
            font = timeline_view.load_font(84)
            target_text = "增长 -9.4%"
            draw_x, draw_y = 240, 1420
            draw.text((draw_x, draw_y), target_text, fill=(255, 255, 255), font=font)
            img.save(png_path, "PNG")

            # Warm compile + first-run AMFI/Vision model load, then verify repeated invocation executes in < 1.0s
            ocr_out = tmp_dir / "ocr.json"
            check_encoded_vision.run_vision_ocr(frames_dir, ocr_out)
            t0 = time.monotonic()
            payload = check_encoded_vision.run_vision_ocr(frames_dir, ocr_out)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.0, f"repeated cached vision_ocr_faces took {elapsed:.3f}s (>= 1.0s)")

            samples = payload["samples"]
            self.assertEqual(len(samples), 1)
            self.assertEqual(samples[0]["width"], 1080)
            self.assertEqual(samples[0]["height"], 1920)
            matched = check_encoded_vision.match_text_boxes(samples[0]["textBoxes"], target_text)
            self.assertIsNotNone(matched, f"Vision did not match {target_text!r} in {samples[0]['textBoxes']}")
            assert matched is not None
            box = matched["box"]
            self.assertGreaterEqual(box["x"], 180)
            self.assertLessEqual(box["x"], 320)
            self.assertGreaterEqual(box["y"], 1370)
            self.assertLessEqual(box["y"], 1490)
            self.assertGreater(box["w"], 220)
            self.assertGreater(box["h"], 50)

            # Encode a real 1-second 30fps MP4 from the PNG and run check_encoded_vision CLI
            mp4_path = tmp_dir / "encoded.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-y",
                    "-loop",
                    "1",
                    "-framerate",
                    "30",
                    "-i",
                    str(png_path),
                    "-t",
                    "1.0",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(mp4_path),
                ],
                check=True,
            )

            captions_ok = tmp_dir / "captions_ok.json"
            captions_ok.write_text(
                json.dumps({"fps": 30, "cues": [{"id": "L1", "startFrame": 0, "endFrame": 30, "text": target_text}]}),
                encoding="utf-8",
            )
            report_ok_path = tmp_dir / "vision_report_ok.json"
            rc_ok = check_encoded_vision.main(
                ["--video", str(mp4_path), "--captions", str(captions_ok), "--output", str(report_ok_path)]
            )
            self.assertEqual(rc_ok, 0)
            rep_ok = json.loads(report_ok_path.read_text(encoding="utf-8"))
            self.assertEqual(rep_ok["status"], "pass")

            # Seeded wrong sign (+9.4% vs -9.4%) must not pass!
            captions_bad = tmp_dir / "captions_bad.json"
            captions_bad.write_text(
                json.dumps({"fps": 30, "cues": [{"id": "L1", "startFrame": 0, "endFrame": 30, "text": "增长 +9.4%"}]}),
                encoding="utf-8",
            )
            report_bad_path = tmp_dir / "vision_report_bad.json"
            rc_bad = check_encoded_vision.main(
                ["--video", str(mp4_path), "--captions", str(captions_bad), "--output", str(report_bad_path)]
            )
            self.assertEqual(rc_bad, 3)
            rep_bad = json.loads(report_bad_path.read_text(encoding="utf-8"))
            self.assertEqual(rep_bad["status"], "pending")


class TimelineViewTests(unittest.TestCase):
    def test_parse_transcript_tokens_supports_all_fish_and_caption_schemas(self) -> None:
        chunked_fish = {
            "raw_responses": [
                {
                    "index": 0,
                    "start": 0.0,
                    "end": 1.2,
                    "response": {
                        "segments": [
                            {"start": 0.10, "end": 0.25, "text": "显"},
                            {"start": 0.25, "end": 0.45, "text": "卡"},
                        ]
                    },
                },
                {
                    "index": 1,
                    "start": 1.0,
                    "end": 2.0,
                    "response": {
                        "segments": [
                            {"start": 0.30, "end": 0.50, "text": "实"},
                            {"start": 0.50, "end": 0.70, "text": "测"},
                        ]
                    },
                },
            ]
        }
        tokens = timeline_view.parse_transcript_tokens(chunked_fish)
        self.assertEqual([t["text"] for t in tokens], ["显", "卡", "实", "测"])
        self.assertAlmostEqual(tokens[2]["start"], 1.30)

        cues_json = {"fps": 30, "cues": [{"startFrame": 15, "endFrame": 45, "text": "第一句"}]}
        cue_tokens = timeline_view.parse_transcript_tokens(cues_json)
        self.assertEqual(len(cue_tokens), 1)
        self.assertAlmostEqual(cue_tokens[0]["start"], 0.5)
        self.assertAlmostEqual(cue_tokens[0]["end"], 1.5)

    def test_render_timeline_png_from_synthetic_video_and_fish_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wav_path = tmp_dir / "tone.wav"
            mp4_path = tmp_dir / "sample.mp4"
            fish_json = tmp_dir / "fish_stt.json"
            out_png = tmp_dir / "timeline.png"

            rate = 16000
            speech = synthetic_speech_signal(2.0, rate=rate)
            # Zero out [0.7s, 1.35s] to create a 650ms (>= 400ms) silence gap
            speech[int(0.7 * rate) : int(1.35 * rate)] = 0.0
            write_pcm_wav(wav_path, speech, rate=rate)

            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=size=360x640:rate=30:duration=2.0",
                    "-i",
                    str(wav_path),
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-shortest",
                    str(mp4_path),
                ],
                check=True,
            )

            fish_json.write_text(
                json.dumps(
                    {
                        "provider": "fish-audio",
                        "model": "fish-transcribe-1",
                        "words": [],
                        "segments": [
                            {"start": 0.15, "end": 0.35, "text": "实"},
                            {"start": 0.35, "end": 0.60, "text": "测"},
                            {"start": 1.40, "end": 1.65, "text": "通"},
                            {"start": 1.65, "end": 1.88, "text": "过"},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            rc = timeline_view.main(
                [
                    str(mp4_path),
                    "0.0",
                    "2.0",
                    "-o",
                    str(out_png),
                    "--n-frames",
                    "8",
                    "--transcript",
                    str(fish_json),
                    "--seam-sec",
                    "1.0",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_png.is_file())
            self.assertGreater(out_png.stat().st_size, 4096)
            with Image.open(out_png) as rendered:
                self.assertEqual(rendered.format, "PNG")
                self.assertGreaterEqual(rendered.width, 1600)
                self.assertGreaterEqual(rendered.height, 450)


if __name__ == "__main__":
    unittest.main()
