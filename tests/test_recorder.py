# -*- coding: utf-8 -*-
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import windows_course_recorder as rec  # noqa: E402
import windows_loopback as loop  # noqa: E402

NOW = datetime(2026, 1, 1, 12, 0, 0)


class TimeTests(unittest.TestCase):
    def test_parse_time_parts(self):
        self.assertEqual(rec.parse_time_parts("1", "2", "3"), 3723)
        self.assertEqual(rec.parse_time_parts("", " ", "0"), 0)
        self.assertEqual(rec.parse_time_parts("0", "90", ""), 5400)
        for bad in ("-1", "1.5", "abc", "²"):
            with self.assertRaises(ValueError):
                rec.parse_time_parts("0", "0", bad)
        with self.assertRaises(ValueError):
            rec.parse_time_parts("999", "0", "0")

    def test_resolve_start(self):
        future = NOW + timedelta(hours=1)
        past = NOW - timedelta(hours=1)
        self.assertEqual(rec.resolve_start(NOW, future, 30), future)
        self.assertEqual(rec.resolve_start(NOW, past, 30), NOW + timedelta(seconds=30))
        self.assertEqual(rec.resolve_start(NOW, None, 0), NOW)

    def test_resolve_stop_uses_earliest(self):
        end = NOW + timedelta(minutes=10)
        self.assertIsNone(rec.resolve_stop(NOW, None, 0))
        self.assertEqual(rec.resolve_stop(NOW, end, 0), end)
        self.assertEqual(rec.resolve_stop(NOW, end, 60), NOW + timedelta(seconds=60))
        self.assertEqual(rec.resolve_stop(NOW, end, 3600), end)


class CommandTests(unittest.TestCase):
    def build(self, quality="720p", audio="最佳音質（320k）", device="Mic", duration=0):
        return rec.build_record_command("ffmpeg", quality, audio, device, duration, Path("o.mp4"))

    def test_best_quality_keeps_resolution(self):
        cmd = self.build(rec.BEST_QUALITY)
        self.assertEqual(cmd[cmd.index("-crf") + 1], "17")
        self.assertNotIn("-b:v", cmd)
        self.assertFalse(any("scale" in arg for arg in cmd))

    def test_audio_quality_and_duration(self):
        cmd = self.build(duration=90)
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "320k")
        self.assertEqual(cmd[cmd.index("-t") + 1], "90")
        self.assertEqual(cmd[-1], "o.mp4")
        self.assertNotIn("-t", self.build())

    def test_no_audio(self):
        cmd = self.build(device="")
        self.assertIn("-an", cmd)
        self.assertNotIn("dshow", cmd)


class SystemAudioTests(unittest.TestCase):
    def test_command_uses_loopback_instead_of_dshow(self):
        cmd = rec.build_record_command(
            "ffmpeg", "720p", "高音質（192k）", "", 0, Path("o.mp4"),
            ["-f", "f32le", "-i", "tcp://127.0.0.1:1"],
        )  # fmt: skip
        self.assertIn("tcp://127.0.0.1:1", cmd)
        self.assertNotIn("dshow", cmd)
        self.assertIn("1:a:0", cmd)

    def test_audio_sources_separate_playback_from_microphone(self):
        sources = rec.build_audio_sources(
            [("Headphones (Realtek(R) Audio)", "id1"), ("USB", "id2"), ("USB", "id3")],
            ["Microphone (Realtek(R) Audio)"],
        )
        self.assertEqual(next(iter(sources)), rec.SYSTEM_AUDIO_LABEL)
        self.assertEqual(
            sources[rec.OUTPUT_LABEL_PREFIX + "Headphones (Realtek(R) Audio)"], ("system", "id1")
        )
        self.assertEqual(
            sources[rec.MICROPHONE_LABEL_PREFIX + "Microphone (Realtek(R) Audio)"],
            ("microphone", "Microphone (Realtek(R) Audio)"),
        )
        self.assertEqual({v[1] for v in sources.values()} & {"id2", "id3"}, {"id2", "id3"})

    def test_parse_input_start(self):
        line = "Duration: N/A, start: 1798298659.942855, bitrate: 2211852 kb/s"
        self.assertAlmostEqual(rec.parse_input_start(line), 1798298659.942855, places=5)
        self.assertIsNone(rec.parse_input_start("Duration: N/A, start: 0.000000, bitrate: 1 kb/s"))

    def test_timeline_fills_silence(self):
        timeline = loop.Timeline(100.0)
        data = b"\x01" * (480 * loop.FRAME_BYTES)
        out = timeline.add(101.0, data)
        self.assertEqual(len(out), (loop.RATE + 480) * loop.FRAME_BYTES)
        self.assertEqual(out[-len(data):], data)
        self.assertEqual(out.strip(b"\0"), data)

    def test_timeline_ignores_jitter_and_trims_overlap(self):
        timeline = loop.Timeline(0.0)
        second = bytes(loop.RATE * loop.FRAME_BYTES)
        timeline.add(0.0, second)
        self.assertEqual(len(timeline.add(1.01, second)), len(second))
        timeline.add(1.5, second)  # 重疊 0.5 秒
        self.assertEqual(timeline.frames, round(2.5 * loop.RATE))
        self.assertEqual(timeline.fill_until(2.0), b"")


class ShutdownTests(unittest.TestCase):
    def test_shutdown_is_not_forced(self):
        with mock.patch.object(rec.subprocess, "run") as run:
            run.return_value.returncode = 0
            rec.shutdown_windows()
        self.assertEqual(run.call_args.args[0], ["shutdown", "/s", "/t", "0"])

    def test_shutdown_failure_raises(self):
        with mock.patch.object(rec.subprocess, "run") as run:
            run.return_value.returncode = 5
            run.return_value.stderr = "denied"
            with self.assertRaisesRegex(RuntimeError, "denied"):
                rec.shutdown_windows()


if __name__ == "__main__":
    unittest.main()
