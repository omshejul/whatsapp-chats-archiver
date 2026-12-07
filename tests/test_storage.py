import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import boto3
from moto import mock_aws

from whatsapp_archive.backup import sync
from whatsapp_archive.config import load

FIXTURE = Path(__file__).with_name("fictional_wacli.py").resolve()


class StorageTests(unittest.TestCase):
    @mock_aws
    def test_live_upload_failure_recovers_in_full_sync_after_source_expires(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            config = root / "settings.toml"
            config.write_text(f'output="{output}"\nwacli="{FIXTURE}"\n[groups]\nids=["1001@g.us"]\n'
                              '[capture]\nattachments="object"\n[storage]\nbucket="orchard-backup"\nsnapshots=true\n')
            cfg = load(config)
            client = boto3.client("s3", region_name="us-east-1")
            client.create_bucket(Bucket="orchard-backup")
            updates = root / "updates.json"
            def read_object(key):
                return client.get_object(Bucket="orchard-backup", Key=key)["Body"].read()
            with patch("whatsapp_archive.backup.object_client", return_value=client), patch.dict(
                os.environ, {"FICTIONAL_UPDATES": str(updates)}
            ):
                sync(cfg)
                updates.write_text(json.dumps([{"MsgID": "harvest", "MediaType": "document"}]))
                with patch.object(client, "upload_file", side_effect=OSError("bucket unavailable")):
                    live = sync(cfg, "1001@g.us")
                self.assertEqual(live["attachment_failures"], 1)
                self.assertEqual(json.loads((output / "archive/sync-status.json").read_bytes())["attachment_failures"], 1)
                with patch.dict(os.environ, {"FICTIONAL_EXPIRED": "harvest"}):
                    full = sync(cfg)
                self.assertEqual(full["attachment_failures"], 0)
                commit = json.loads(read_object("reader/current.json"))["commit"]
                self.assertEqual(commit, full["commit"])
                files = json.loads(read_object(f"reader/manifests/{commit}.json"))["files"]
                manifest = json.loads(read_object(files["groups/1001@g.us/attachments.json"]["key"]))
                self.assertEqual(read_object(manifest["harvest"]["key"]), b"Ready for harvest.\n")
                self.assertFalse(any("attachment-cache" in path for path in files))

    @mock_aws
    def test_private_git_and_bucket_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "output"
            remote = root / "data.git"
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
            cfg_file = root / "config.toml"
            cfg_file.write_text(f'output="{output}"\nwacli="{FIXTURE}"\n[groups]\nnames=["Orchard Planning"]\n'
                                '[git]\ngithub_repo="fixture/backup"\n[capture]\nattachments="both"\n'
                                '[storage]\nbucket="orchard-backup"\nregion="us-east-1"\nsnapshots=true\n')
            cfg = load(cfg_file)
            client = boto3.client("s3", region_name="us-east-1")
            client.create_bucket(Bucket=cfg["storage"]["bucket"])
            gh = root / "gh"
            gh.write_text("#!/bin/sh\nprintf '%s\\n' '{\"visibility\":\"private\",\"full_name\":\"fixture/backup\"}'\n")
            gh.chmod(0o700)
            env = {"PATH":str(root) + os.pathsep + os.environ["PATH"], "GIT_CONFIG_COUNT":"1",
                   "GIT_CONFIG_KEY_0":f"url.{remote.as_uri()}.insteadOf",
                   "GIT_CONFIG_VALUE_0":"https://github.com/fixture/backup.git"}
            with patch.dict(os.environ, env):
                result = sync(cfg)
                self.assertEqual(result["attachment_failures"], 0)
                def get(key):
                    return client.get_object(Bucket="orchard-backup", Key=key)["Body"].read()
                commit = json.loads(get("reader/current.json"))["commit"]
                self.assertEqual(commit, result["commit"])
                tree = json.loads(get(f"reader/manifests/{commit}.json"))["files"]
                self.assertIn("README.md", tree)
                self.assertIn("archive.tar.gz", tree)
                key = "groups/1001@g.us/attachments.json"
                manifest = json.loads(get(tree[key]["key"]))
                entry = manifest["reply"]
                self.assertEqual(get(entry["key"]), (output / "media" / entry["key"]).read_bytes())
                remote_json = subprocess.check_output(["git","--git-dir",str(remote),"show",f"main:{key}"])
                self.assertEqual(json.loads(remote_json), manifest)
                (output / "media" / entry["key"]).unlink()
                self.assertEqual(sync(cfg)["attachment_failures"], 0)
                self.assertTrue((output / "media" / entry["key"]).exists())
