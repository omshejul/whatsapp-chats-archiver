import tempfile
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from whatsapp_archive.collector import Wacli, CollectionError, MediaUnavailable, SourceNotFound


class WacliTests(unittest.TestCase):
    def test_expired_media_uses_one_bounded_phone_recovery_and_keeps_stdout(self):
        raw = b' {"success":true,"data":{"source":"phone"},"error":null}\n'
        with patch("whatsapp_archive.collector.subprocess.run", side_effect=[
            subprocess.CompletedProcess([], 1, b"", b'download failed with status code 403'),
            subprocess.CompletedProcess([], 0, raw, b""),
        ]) as run:
            actual, parsed = Wacli("wacli", phone_retry=True)("media", "download", "--chat", "1001@g.us", "--id", "abc", "--output", "/safe/cache")
        self.assertEqual(actual, raw)
        self.assertEqual(parsed["data"]["source"], "phone")
        first, second = [call.args[0] for call in run.call_args_list]
        self.assertIn("--read-only", first)
        self.assertNotIn("--read-only", second)
        self.assertIn("--retry-on-phone", second)
        self.assertTrue(all(call.kwargs["timeout"] == 60 for call in run.call_args_list))

    def test_phone_cooldown_is_scoped_and_local_retries_continue(self):
        expired = subprocess.CompletedProcess([], 1, b"", b"status code 410")
        args = ("media", "download", "--chat", "1001@g.us", "--id", "planting", "--output", "fixture")
        for reason, delay in (("not_on_phone", 86400), ("phone_no_response", 3600)):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as folder:
                missing = subprocess.CompletedProcess([], 1, b"", reason.encode())
                cli = Wacli("fixture", options=["--account", "orchard"], phone_retry=True, retry_dir=Path(folder))
                with patch("whatsapp_archive.collector.time.time", return_value=100) as clock, patch(
                    "whatsapp_archive.collector.subprocess.run", side_effect=[expired, missing, expired, expired, missing]
                ) as run:
                    for elapsed in (0, delay - 1, delay):
                        clock.return_value = 100 + elapsed
                        with self.assertRaisesRegex(MediaUnavailable, reason):
                            cli(*args)
                commands = [call.args[0] for call in run.call_args_list]
                self.assertEqual(sum("--retry-on-phone" in cmd for cmd in commands), 2)
                self.assertEqual(sum("--read-only" in cmd for cmd in commands), 3)
                self.assertTrue(all(cmd[1:3] == ["--account", "orchard"] for cmd in commands))

    def test_non_expiry_download_failure_does_not_request_phone(self):
        with patch("whatsapp_archive.collector.subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", b"connection refused")) as run:
            with self.assertRaises(CollectionError):
                Wacli("wacli")("media", "download", "--chat", "1001@g.us")
        self.assertEqual(run.call_count, 1)

    def test_confirmed_missing_message_has_distinct_error(self):
        with patch("whatsapp_archive.collector.subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", b"sql: no rows in result set")):
            with self.assertRaises(SourceNotFound):
                Wacli("wacli")("messages", "show", "--chat", "1001@g.us", "--id", "missing")


if __name__ == "__main__":
    unittest.main()
