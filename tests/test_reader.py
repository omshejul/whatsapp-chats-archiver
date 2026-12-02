import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from botocore.exceptions import ClientError

from whatsapp_archive.reader import ReaderPublisher
from whatsapp_archive.collector import CollectionError


class Store:
    def __init__(self):
        self.objects = {}
        self.puts = []
        self.heads = []
        self.fail = False

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key]["Body"])}

    def head_object(self, *, Bucket, Key):
        self.heads.append(Key)
        item = self.objects[Key]
        return {"ContentLength": len(item["Body"]), "Metadata": item.get("Metadata", {})}

    def put_object(self, *, Bucket, Key, **item):
        if self.fail and Key.startswith("reader/objects/"):
            raise RuntimeError("injected upload failure")
        self.objects[Key] = item
        self.puts.append(Key)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.store = Store()
        self.run_git("init", "-b", "main")
        self.write("README.md", b"Reader instructions\n")
        self.write("groups/1001@g.us/messages.json", b' {"success":true,"data":{"messages":[]}}\n')
        self.run_git("add", ".")
        self.run_git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "initial")
        self.publisher = ReaderPublisher(self.store, "archive")

    def run_git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], stderr=subprocess.DEVNULL).decode().strip()

    def write(self, path, body):
        p = self.repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)

    def test_only_committed_bytes_are_shared_and_pointer_is_last(self):
        self.write("private.env", b"DO_NOT_SHARE=secret")
        original = (self.repo / "README.md").read_bytes()
        self.write("README.md", b"uncommitted secret")
        result = self.publisher.publish(self.repo, self.root / "cache")
        manifest = json.loads(self.store.objects[f"reader/manifests/{result['commit']}.json"]["Body"])
        self.assertNotIn("private.env", manifest["files"])
        entry = manifest["files"]["README.md"]
        self.assertEqual(self.store.objects[entry["key"]]["Body"], original)
        self.assertEqual(entry["sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(self.store.puts[-1], "reader/current.json")
        bundle = manifest["files"]["archive.tar.gz"]
        with tarfile.open(fileobj=io.BytesIO(self.store.objects[bundle["key"]]["Body"]), mode="r:gz") as archive:
            self.assertEqual(archive.extractfile("README.md").read(), original)
            self.assertNotIn("private.env", archive.getnames())

    def test_failed_object_upload_keeps_prior_snapshot_visible(self):
        first = self.publisher.publish(self.repo, self.root / "cache")
        self.write("README.md", b"changed committed instructions")
        self.run_git("add", "README.md")
        self.run_git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "change")
        self.store.fail = True
        with self.assertRaises(RuntimeError):
            self.publisher.publish(self.repo, self.root / "cache")
        pointer = json.loads(self.store.objects["reader/current.json"]["Body"])
        self.assertEqual(pointer["commit"], first["commit"])

    def test_unchanged_objects_are_not_uploaded_again(self):
        first = self.publisher.publish(self.repo, self.root / "cache")
        old_manifest = json.loads(self.store.objects[f"reader/manifests/{first['commit']}.json"]["Body"])
        self.store.puts.clear()
        self.store.heads.clear()
        self.write("groups/1001@g.us/messages.json", b' {"success":true,"data":{"messages":[{"MsgID":"new"}]}}\n')
        self.run_git("add", ".")
        self.run_git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "new message")
        second = self.publisher.publish(self.repo, self.root / "cache")
        manifest = json.loads(self.store.objects[f"reader/manifests/{second['commit']}.json"]["Body"])
        self.assertEqual(manifest["files"]["README.md"], old_manifest["files"]["README.md"])
        self.assertNotIn(old_manifest["files"]["README.md"]["key"], self.store.heads)
        self.assertEqual(sum(key.startswith("reader/objects/") for key in self.store.puts), 2)
        self.run_git("checkout", "--detach", first["commit"])
        with self.assertRaisesRegex(CollectionError, "not an ancestor"):
            self.publisher.publish(self.repo, self.root / "cache")
        self.assertEqual(json.loads(self.store.objects["reader/current.json"]["Body"])["commit"], second["commit"])


if __name__ == "__main__":
    unittest.main()
