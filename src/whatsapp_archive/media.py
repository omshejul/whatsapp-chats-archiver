"""Store originals by content hash. A media filename is metadata, never a filesystem path."""
import hashlib
import os
import re
import tempfile
from pathlib import Path

SUPPORTED = {"document", "audio", "video", "image", "sticker", "gif"}


def digest_file(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class Media:
    def __init__(self, root, cli, mode, client=None, bucket=""):
        self.root, self.cli, self.mode = root, cli, mode
        self.client, self.bucket = client, bucket

    def remote_exists(self, key, digest, size):
        from botocore.exceptions import ClientError
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise
        return head["ContentLength"] == size and head["Metadata"].get("sha256") == digest

    def archive(self, group, messages, previous):
        index = dict(previous)
        want_local = self.mode in {"local", "both"}
        want_remote = self.mode in {"object", "both"}
        for message in messages:
            mid, kind = message["MsgID"], message.get("MediaType")
            if not kind:
                continue
            info = {"filename": message.get("Filename") or "", "mime": message.get("MimeType") or "application/octet-stream"}
            prior = index.get(mid, {})
            if kind.lower() not in SUPPORTED:
                index[mid] = {**info, "status": "unsupported"}
                continue
            try:
                if message["ChatJID"] != group:
                    raise ValueError("scope mismatch")
                with tempfile.TemporaryDirectory(dir=self.root) as directory:
                    temp = Path(directory) / "original"
                    digest = prior.get("sha256", "")
                    local = remote = False
                    if re.fullmatch("[a-f0-9]{64}", digest):
                        key = f"sha256/{digest[:2]}/{digest}"
                        path = self.root / "media" / key
                        local = path.is_file() and digest_file(path) == digest
                        size = prior["bytes"]
                        if want_remote or (not local and prior.get("bucket") == self.bucket and self.client):
                            remote = self.remote_exists(key, digest, size)
                    if (want_local and not local) or (want_remote and not remote):
                        if local:
                            source = path
                        else:
                            if remote:
                                self.client.download_file(self.bucket, key, str(temp))
                                if digest_file(temp) != digest:
                                    raise ValueError("object verification failed")
                            else:
                                self.cli("media", "download", "--chat", group, "--id", mid, "--output", str(temp))
                            if temp.is_symlink() or not temp.is_file():
                                raise ValueError("missing original")
                            source = temp
                        digest, size = digest_file(source), source.stat().st_size
                        key = f"sha256/{digest[:2]}/{digest}"
                        path = self.root / "media" / key
                        if want_remote and not remote:
                            self.client.upload_file(str(source), self.bucket, key, ExtraArgs={"ContentType": info["mime"], "Metadata": {"sha256": digest}})
                            if not self.remote_exists(key, digest, size):
                                raise ValueError("object verification failed")
                        if want_local and not local:
                            path.parent.mkdir(parents=True, exist_ok=True)
                            os.replace(temp, path)
                    index[mid] = {**info, "key": key, "bytes": size, "sha256": digest, "status": "stored"}
                    if want_local:
                        index[mid]["local"] = True
                    if want_remote:
                        index[mid]["bucket"] = self.bucket
            except Exception:
                index[mid] = {**prior, **info, "status": "failed", "error": "original_unavailable_or_storage_failed"}
        return index
