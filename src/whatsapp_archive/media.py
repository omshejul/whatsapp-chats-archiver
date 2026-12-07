"""Store originals by content hash. A media filename is metadata, never a filesystem path."""
import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

from .collector import GROUP_ID, MediaUnavailable, load_json, write_json

SUPPORTED = {"document", "audio", "video", "image", "sticker", "gif"}


def digest_file(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def identity(digest, size):
    if isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest) and type(size) is int and size > 0:
        return digest, size


def verified(path, expected):
    return (expected and not path.is_symlink() and path.is_file()
            and path.stat().st_size == expected[1] and digest_file(path) == expected[0])


def object_key(digest):
    return f"sha256/{digest[:2]}/{digest}"


def remove_link_previews(previous, messages, group):
    index = dict(previous)
    for row in messages:
        if (row.get("DesktopLinkPreview") and row.get("ArchiveSource") == "whatsapp_desktop_cache"
                and row.get("ChatJID") == group and not row.get("MediaType")
                and index.get(row["MsgID"], {}).get("status") in {"failed", "unsupported"}):
            del index[row["MsgID"]]
    return index


class Media:
    def __init__(self, root, cli, mode, client=None, bucket="", *, desktop=None):
        self.root, self.cli, self.mode = root, cli, mode
        self.client, self.bucket, self.desktop = client, bucket, desktop
        self.lookup = getattr(cli, "media_identity", None)

    def remote_exists(self, key, digest, size):
        from botocore.exceptions import ClientError
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise
        return head["ContentLength"] == size and head["Metadata"].get("sha256") == digest

    def capture(self, group, mid, cache, temp, expected, desktop):
        """Save verified bytes before touching the remote destination."""
        pending = cache / "original"
        if verified(pending, expected):
            return pending, expected
        candidates = []
        if expected:
            candidates.append((self.root / "originals" / expected[0], expected[1]))
        if desktop:
            candidates.append(desktop)
        for path, size in candidates:
            try:
                if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
                    continue
                shutil.copyfile(path, temp)
                found = digest_file(temp), temp.stat().st_size
                if found[1] == size and (expected is None or found == expected):
                    break
            except OSError:
                continue
        else:
            temp.unlink(missing_ok=True)
            self.cli("media", "download", "--chat", group, "--id", mid, "--output", str(temp))
            if temp.is_symlink() or not temp.is_file():
                raise MediaUnavailable("download_failed")
            found = digest_file(temp), temp.stat().st_size
            if not found[1] or (expected and found != expected):
                raise MediaUnavailable("source_integrity_failed")
        cache.mkdir(parents=True, exist_ok=True)
        # Keep the receipt after upload so a process restart before Git commit
        # can still locate an object if WhatsApp has dropped the original.
        write_json(cache / "identity.tmp", {"sha256": found[0], "bytes": found[1]})
        (cache / "identity.tmp").replace(cache / "identity.json")
        temp.replace(pending)
        return pending, found

    def store(self, group, mid, entry, desktop):
        want_local = self.mode in {"local", "both"}
        want_remote = self.mode in {"both", "object"}
        cache_id = hashlib.sha256((group + "\0" + mid).encode()).hexdigest()
        cache = self.root / "attachment-cache" / cache_id
        receipt = load_json(cache / "identity.json", {})
        expected = ((self.lookup(group, mid) if self.lookup else None)
                    or identity(entry.get("expected_sha256"), entry.get("expected_bytes"))
                    or identity(entry.get("sha256"), entry.get("bytes"))
                    or identity(receipt.get("sha256"), receipt.get("bytes")))

        local = remote = False
        if expected:
            entry.update(expected_sha256=expected[0], expected_bytes=expected[1])
            key = object_key(expected[0])
            path = self.root / "media" / key
            local = verified(path, expected)
            if entry.get("status") == "stored" and self.client and entry.get("bucket") == self.bucket:
                try:
                    remote = self.remote_exists(key, *expected)
                except Exception:
                    # A bucket outage must not prevent local capture.
                    pass

        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            temp = Path(directory) / "original"
            if (want_remote and not remote) or (want_local and not local):
                source = path if local else None
                if not local and not remote:
                    try:
                        source, expected = self.capture(group, mid, cache, temp, expected, desktop)
                    except Exception:
                        # A different message may already have archived the exact same original.
                        if not expected or not self.client or not (want_remote or entry.get("bucket") == self.bucket):
                            raise
                        if not self.remote_exists(key, *expected):
                            raise
                        remote = True
                digest, size = expected
                entry.update(expected_sha256=digest, expected_bytes=size)
                key = object_key(digest)
                path = self.root / "media" / key
                if want_local and not local:
                    if source:
                        shutil.copyfile(source, temp)
                    else:
                        self.client.download_file(self.bucket, key, str(temp))
                        if not verified(temp, expected):
                            raise MediaUnavailable("object_integrity_failed")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(temp, path)
                    source = path
                if want_remote and not remote:
                    try:
                        if not self.remote_exists(key, digest, size):
                            self.client.upload_file(str(source), self.bucket, key,
                                                    ExtraArgs={"ContentType": entry["mime"], "Metadata": {"sha256": digest}})
                            if not self.remote_exists(key, digest, size):
                                raise MediaUnavailable("object_integrity_failed")
                    except MediaUnavailable:
                        raise
                    except Exception as exc:
                        raise MediaUnavailable("upload_failed") from exc

        (cache / "original").unlink(missing_ok=True)
        stored = {"key": key, "bytes": expected[1], "sha256": expected[0], "status": "stored"}
        if want_local:
            stored["local"] = True
        if want_remote:
            stored["bucket"] = self.bucket
        return stored

    def archive(self, group, messages, previous, base=None):
        if not GROUP_ID.fullmatch(group):
            raise ValueError("invalid group")
        index = dict(previous)
        desktop = self.desktop.originals(group, base / "desktop-messages.json") if self.desktop and base else {}
        for message in messages:
            mid, kind = message["MsgID"], message.get("MediaType")
            if not kind:
                continue
            info = {"filename": message.get("Filename") or "", "mime": message.get("MimeType") or "application/octet-stream"}
            if message.get("ChatJID") != group:
                raise ValueError("scope mismatch")
            if kind.lower() not in SUPPORTED and not (kind == "desktop_media" and message.get("ArchiveSource") == "whatsapp_desktop_cache"):
                index[mid] = {**info, "status": "unsupported"}
                continue
            entry = {**index.get(mid, {}), **info}
            try:
                index[mid] = {**info, **self.store(group, mid, entry, desktop.get(mid))}
            except Exception as exc:
                entry["status"] = "failed"
                entry["error"] = str(exc) if isinstance(exc, MediaUnavailable) else "original_unavailable_or_storage_failed"
                index[mid] = entry
        return index
