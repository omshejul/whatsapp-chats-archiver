import hashlib
import hmac
import json
import os
import queue
import threading
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from whatsapp_archive.backup import private_remote
from whatsapp_archive.collector import CollectionError
from whatsapp_archive.config import load

SOURCE = Path(__file__).with_name("fictional_wacli.py").resolve()
GROUP = "1001@g.us"


class BackupExample(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.output = self.path / "private"
        self.repo = self.output / "archive"
        self.config = self.path / "settings.toml"
        self.config.write_text(f'output = "{self.output}"\nwacli = "{SOURCE}"\n'
                               '[groups]\npatterns = ["Orchard *"]\nmembers = ["101@lid"]\nexclude_patterns = ["*social"]\n')
        self.env = {**os.environ, "FICTIONAL_UPDATES":str(self.path / "updates.json")}
        self.bin = str(Path(sys.executable).with_name("wa-archive"))

    def cmd(self, operation):
        return [self.bin, operation, "--config", str(self.config)]

    def call(self, operation):
        run = subprocess.run(self.cmd(operation), env=self.env, capture_output=True, text=True, timeout=45)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return json.loads(run.stdout)

    def test_readme_reply_media_and_separate_data_repository(self):
        self.assertEqual(self.call("preview")["groups"], [{"id":GROUP, "name":"Orchard Planning"}])
        self.assertFalse(self.output.exists())
        result = self.call("sync")
        self.assertEqual(result["messages"], 2)
        self.assertEqual(result["attachment_failures"], 0)
        index = json.loads((self.repo / "index.json").read_text())["groups"]
        self.assertEqual([g["id"] for g in index], [GROUP])
        rows = json.loads((self.repo / index[0]["readable_file"]).read_text())["data"]["messages"]
        self.assertEqual(rows[1]["Reader"]["ReplyTo"]["text"], "Bring seedlings")
        self.assertEqual(rows[1]["Reader"]["Mentions"][0]["name"], "River")
        original = json.loads((self.repo / index[0]["path"] / "attachments.json").read_text())["reply"]
        self.assertEqual((self.output / "media" / original["key"]).read_bytes(), b"Plant after the last frost.\n")
        self.assertTrue((self.repo / ".git").is_dir())
        self.assertIn("Find a conversation", (self.repo / "README.md").read_text())
        self.assertFalse((self.repo / "pyproject.toml").exists())
        self.assertEqual(subprocess.check_output(["git","-C",str(self.repo),"remote"]).strip(), b"")
        self.assertEqual(self.call("sync")["messages"], 2)

    def test_signed_live_burst_and_full_sync_keep_one_copy(self):
        self.call("sync")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.config.open("a") as f:
            f.write(f'[schedule]\nmode="both"\nreceiver="external"\nport={port}\n')
        with subprocess.Popen(self.cmd("run"), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            reports = queue.Queue()
            def read_reports():
                for line in proc.stdout:
                    reports.put(json.loads(line))
            threading.Thread(target=read_reports, daemon=True).start()
            try:
                self.assertEqual(reports.get(timeout=60)["status"], "listening")
                self.assertEqual(reports.get(timeout=60)["status"], "published")
                key = (self.output / "webhook.secret").read_bytes().strip()
                update = {"MsgID":"harvest","Text":"The seedlings arrived","MediaType":"document","Filename":"harvest.txt","Timestamp":"2026-01-01T08:00:00Z"}
                Path(self.env["FICTIONAL_UPDATES"]).write_text(json.dumps([update]))
                def event(jid):
                    body = json.dumps({"Chat":jid,"ID":"harvest","EventType":"message"}).encode()
                    signature = "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest()
                    request = urllib.request.Request(f"http://127.0.0.1:{port}/wacli", data=body, headers={"X-Wacli-Signature":signature})
                    with urllib.request.urlopen(request, timeout=10) as response:
                        return response.status
                self.assertEqual(event("1002@g.us"), 204)
                self.assertEqual([event(GROUP) for _ in range(3)], [202, 202, 202])
                live = reports.get(timeout=60)
                self.assertEqual(live["group"], GROUP)
                self.assertEqual(live["messages"], 3)
                manifest = self.repo / "groups" / GROUP / "attachments.json"
                live_entry = json.loads(manifest.read_text())["harvest"]
                self.assertEqual(live_entry["status"], "stored")
                self.assertEqual((self.output / "media" / live_entry["key"]).read_bytes(), b"Ready for harvest.\n")
                self.call("sync")
                self.assertEqual(json.loads(manifest.read_text())["harvest"], live_entry)
                rows = json.loads((self.repo / "groups" / GROUP / "messages.json").read_text())["data"]["messages"]
                self.assertEqual([x["MsgID"] for x in rows].count("harvest"), 1)
            finally:
                proc.terminate()
                proc.wait(timeout=25)

    def test_public_destination_and_empty_rules_are_refused(self):
        with patch("whatsapp_archive.backup.call", return_value='{"visibility":"public","full_name":"demo/backup"}'):
            with self.assertRaises(CollectionError):
                private_remote("demo/backup")
        self.config.write_text("[groups]\n")
        with self.assertRaises(CollectionError):
            load(self.config)
