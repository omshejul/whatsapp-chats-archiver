import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import boto3
from moto import mock_aws

from whatsapp_archive.collector import Wacli, collect_attachments
from whatsapp_archive.history import DesktopHistory, desktop_records
from whatsapp_archive.media import Media

GROUP = "1001@g.us"
OTHER = "1002@g.us"
DATA = b"Orchard planting schedule\n"
DIGEST = hashlib.sha256(DATA).hexdigest()
ROW = {"ChatJID": GROUP, "MsgID": "planting", "MediaType": "document"}


class Source:
    def __init__(self, content=DATA, known=True):
        self.content = content
        self.known = known
        self.downloads = 0

    def media_identity(self, group, mid):
        return (DIGEST, len(DATA)) if self.known else None

    def __call__(self, *args):
        self.downloads += 1
        if self.content is None:
            raise OSError("source unavailable")
        Path(args[args.index("--output") + 1]).write_bytes(self.content)


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    @mock_aws
    def test_bucket_outage_keeps_captured_bytes_through_restart(self):
        bucket = "orchard-backup"
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=bucket)
        source = Source(known=False)
        def archiver():
            return Media(self.root, source, "object", client, bucket)
        for error in ("head_object", "upload_file"):
            with self.subTest(error=error):
                row = {**ROW, "MsgID": error}
                with patch.object(client, error, side_effect=OSError("temporary")):
                    failed = archiver().archive(GROUP, [row], {})
                self.assertEqual(failed[error]["error"], "upload_failed")
                self.assertEqual(failed[error]["expected_sha256"], DIGEST)
                pending, = (self.root / "attachment-cache").glob("*/original")
                self.assertEqual(pending.read_bytes(), DATA)
                count = source.downloads
                source.content = None
                # A crash before committing the manifest must also be recoverable.
                stored = archiver().archive(GROUP, [row], {})[error]
                self.assertEqual(source.downloads, count)
                self.assertEqual(stored["status"], "stored")
                self.assertFalse(pending.exists())
                self.assertFalse((self.root / "media").exists())
                self.assertEqual(client.get_object(Bucket=bucket, Key=stored["key"])["Body"].read(), DATA)
                self.assertEqual(archiver().archive(GROUP, [row], {error: stored})[error], stored)
                client.delete_object(Bucket=bucket, Key=stored["key"])
                source.content = DATA

    @mock_aws
    def test_existing_object_can_restore_an_expired_original(self):
        bucket = "orchard-backup"
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=bucket)
        key = f"sha256/{DIGEST[:2]}/{DIGEST}"
        client.put_object(Bucket=bucket, Key=key, Body=DATA, Metadata={"sha256": DIGEST})
        media = Media(self.root, Source(content=None), "both", client, bucket)
        stored = media.archive(GROUP, [ROW], {})["planting"]
        self.assertEqual(stored["status"], "stored")
        self.assertEqual((self.root / "media" / key).read_bytes(), DATA)

    def test_manual_original_requires_matching_hash_and_length(self):
        media = Media(self.root, Source(content=b"x" * len(DATA)), "local")
        path = self.root / "originals" / DIGEST
        path.parent.mkdir()
        path.write_bytes(b"y" * len(DATA))
        failed = media.archive(GROUP, [ROW], {})
        self.assertEqual(failed["planting"]["error"], "source_integrity_failed")
        path.write_bytes(DATA)
        recovered = media.archive(GROUP, [ROW], failed)["planting"]
        self.assertEqual((self.root / "media" / recovered["key"]).read_bytes(), DATA)
        self.assertEqual(media.cli.downloads, 1)

    def test_desktop_original_and_legacy_preview_cleanup(self):
        desktop = DesktopHistory(self.root / "ChatStorage.sqlite")
        base = self.root / "snapshot"
        base.mkdir()
        url = "https://orchard.example/seedlings"
        rel = f"Media/{GROUP}/planting.pdf"
        original = self.root / "Message" / rel
        original.parent.mkdir(parents=True)
        original.write_bytes(DATA)
        doc = {"chat_jid": GROUP, "data": {"members": [], "messages": [
            {"Z_PK": 1, "ZSTANZAID": "link", "ZMESSAGETYPE": 7, "ZTEXT": url, "ZMEDIAITEM": 1},
            {"Z_PK": 2, "ZSTANZAID": "planting", "ZMESSAGETYPE": 7, "ZTEXT": url, "ZMEDIAITEM": 2},
            {"Z_PK": 3, "ZSTANZAID": "elsewhere", "ZMEDIAITEM": 3},
        ], "media_items": [
            {"Z_PK": 1, "ZMEDIAURL": url, "ZFILESIZE": 0},
            {"Z_PK": 2, "ZMEDIAURL": url, "ZMEDIALOCALPATH": rel, "ZFILESIZE": len(DATA)},
            {"Z_PK": 3, "ZMEDIALOCALPATH": f"Media/{OTHER}/planting.pdf", "ZFILESIZE": len(DATA)},
        ]}}
        snapshot = base / "desktop-messages.json"
        snapshot.write_text(json.dumps(doc))
        self.assertEqual(set(desktop.originals(GROUP, snapshot)), {"planting"})
        self.assertEqual(desktop.originals(OTHER, snapshot), {})
        rows = desktop_records(doc, {"JID": GROUP, "Name": "Orchard Planning"})
        self.assertTrue(rows[0]["DesktopLinkPreview"])
        self.assertEqual(rows[1]["MediaType"], "desktop_media")
        media = Media(self.root, Source(content=None), "local", desktop=desktop)
        entry = {"id": GROUP}
        manifest = base / "attachments.json"
        for status in ("failed", "unsupported", "stored"):
            manifest.write_text(json.dumps({"link": {"status": status}}))
            collect_attachments(base, entry, rows[:2], media)
            entries = json.loads(manifest.read_text())
            self.assertEqual("link" in entries, status == "stored")
            self.assertEqual(entries["planting"]["sha256"], DIGEST)
            self.assertEqual(entry["attachments"], len(entries))
        self.assertEqual(media.cli.downloads, 0)
        self.assertEqual(json.loads(snapshot.read_text()), doc)

    def test_original_identity_scoped_to_configured_store_and_chat(self):
        with sqlite3.connect(self.root / "wacli.db") as db:
            db.execute("CREATE TABLE messages(chat_jid, msg_id, file_sha256, file_length)")
            db.execute("INSERT INTO messages VALUES(?,?,?,?)", (GROUP, "planting", bytes.fromhex(DIGEST), len(DATA)))
        cli = Wacli("fixture-cli", options=["--account", "orchard"])
        with patch.object(Wacli, "__call__", return_value=(b"", {"data": {"store_dir": str(self.root)}})):
            self.assertEqual(cli.media_identity(GROUP, "planting"), (DIGEST, len(DATA)))
            self.assertIsNone(cli.media_identity(OTHER, "planting"))
