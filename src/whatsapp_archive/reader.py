"""Publish committed repository bytes behind the read-only sharing gateway."""

import hashlib
import json
import mimetypes
import subprocess
from pathlib import Path

from botocore.exceptions import ClientError

from .collector import CollectionError, now, write_json


class ReaderPublisher:
    def __init__(self, s3, bucket: str):
        self.s3, self.bucket = s3, bucket

    def _object(self, body: bytes, content_type: str) -> dict:
        digest = hashlib.sha256(body).hexdigest()
        key = f"reader/objects/{digest}"
        try:
            current = self.s3.head_object(Bucket=self.bucket, Key=key)
        except Exception:
            current = {}
        if current.get("ContentLength") != len(body) or current.get("Metadata", {}).get("sha256") != digest:
            self.s3.put_object(Bucket=self.bucket, Key=key, Body=body,
                               ContentType=content_type, Metadata={"sha256": digest})
            current = self.s3.head_object(Bucket=self.bucket, Key=key)
            if current.get("ContentLength") != len(body) or current.get("Metadata", {}).get("sha256") != digest:
                raise CollectionError("Reader object verification failed")
        return {"key": key, "sha256": digest, "bytes": len(body), "content_type": content_type}

    def _json(self, key: str):
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404", "NotFound"):
                return None
            raise
        with obj["Body"] as body:
            return json.load(body)

    def publish(self, repo: Path, cache: Path) -> dict:
        def git_bytes(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args], timeout=120)

        commit = git_bytes("rev-parse", "HEAD").decode().strip()
        current = self._json("reader/current.json")
        previous_files = {}
        changed = set()
        if current:
            previous = current["commit"]
            ancestry = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", previous, commit],
                                      capture_output=True, timeout=120)
            if ancestry.returncode != 0:
                raise CollectionError("Reader snapshot is not an ancestor of the archive commit")
            prior = self._json(f"reader/manifests/{previous}.json")
            if prior and prior.get("commit") == previous:
                previous_files = prior["files"]
                if previous == commit:
                    result = {"commit": commit, "published_at": prior["published_at"], "files": len(previous_files)}
                    write_json(cache / "reader-published.json", result)
                    return result
                changed = set(git_bytes("diff", "--name-only", "--no-renames", "-z", previous, commit).decode().split("\0"))

        paths = git_bytes("ls-tree", "-r", "--name-only", "-z", commit).decode().split("\0")
        files = {}
        for path in filter(None, paths):
            if path in previous_files and path not in changed:
                files[path] = previous_files[path]
                continue
            body = git_bytes("show", f"{commit}:{path}")
            content_type = "text/plain; charset=utf-8" if path.endswith((".md", ".py", ".mjs", ".toml", ".lock")) else mimetypes.guess_type(path)[0] or "application/octet-stream"
            files[path] = self._object(body, content_type)
        files["archive.tar.gz"] = self._object(git_bytes("archive", "--format=tar.gz", commit), "application/gzip")
        manifest = {"schema_version": 1, "commit": commit, "published_at": now(), "files": files}
        manifest_key = f"reader/manifests/{commit}.json"
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False) + "\n").encode()
        self.s3.put_object(Bucket=self.bucket, Key=manifest_key, Body=manifest_bytes, ContentType="application/json")
        # The pointer moves only after every referenced object is present.
        self.s3.put_object(Bucket=self.bucket, Key="reader/current.json",
                           Body=json.dumps({"commit": commit}).encode(), ContentType="application/json")
        result = {"commit": commit, "published_at": manifest["published_at"], "files": len(files)}
        write_json(cache / "reader-published.json", result)
        return result
