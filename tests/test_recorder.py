# -*- coding: utf-8 -*-
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import windows_course_recorder as rec  # noqa: E402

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
