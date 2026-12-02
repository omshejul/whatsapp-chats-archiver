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
