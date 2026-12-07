"""Stage exports in a disposable worktree and publish only completed snapshots."""
import fcntl
import json
import os
import subprocess
import tempfile
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

from .collector import CollectionError, Wacli, active_group, collect, collect_group, discover, load_json, now
from .history import DesktopHistory
from .media import Media
from .readable import ReadableBuilder


def call(argv):
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=180)
    if proc.returncode:
        raise CollectionError(f"{argv[0]} operation failed")
    return proc.stdout.strip()


def git(repo, *args):
    return call(["git", "-C", str(repo), "-c", "user.name=WhatsApp Chats Archiver", "-c",
                 "user.email=archiver@localhost", "-c", "commit.gpgsign=false", *args])


def source(cfg):
    options = []
    for key in ("account", "store"):
        if cfg[key]:
            options += ["--" + key, cfg[key]]
    return Wacli(cfg["wacli"], options=options, phone_retry=cfg["capture"]["phone_retry"],
                 retry_dir=Path(cfg["output"]) / "phone-retries")


def destination(cfg):
    root = Path(cfg["output"])
    # A dedicated empty destination prevents publishing the source project or other user files.
    if any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise CollectionError("Choose an output folder outside every Git checkout")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_mode & 0o077:
        raise CollectionError("Make the dedicated output folder owner-only (chmod 700)")
    marker = root / ".group-archiver-v1"
    if not marker.exists():
        if any(root.iterdir()):
            raise CollectionError("Choose an empty output folder")
        marker.touch(mode=0o600)
    return root


def private_remote(slug):
    details = json.loads(call(["gh", "api", "--hostname", "github.com", f"repos/{slug}"]))
    if details.get("visibility") != "private" or details["full_name"].lower() != slug.lower():
        raise CollectionError("Git destination must be a separate private GitHub repository")
    return f"https://github.com/{slug}.git"


def object_client(cfg):
    try:
        import boto3
    except ImportError as exc:
        raise CollectionError("Install the optional s3 extra for object storage") from exc
    storage = cfg["storage"]
    return boto3.client("s3", endpoint_url=storage["endpoint"] or None, region_name=storage["region"] or None)


def reader_guide(cfg):
    template = files("whatsapp_archive").joinpath("archive-readme.md").read_text()
    if cfg["reader"]["template_file"]:
        template = Path(cfg["reader"]["template_file"]).read_text()
    url_file = cfg["reader"]["url_file"]
    if url_file:
        path = Path(url_file)
        if path.stat().st_mode & 0o077:
            raise CollectionError("Reader URL file must be owner-only")
        url = path.read_text().strip()
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment
                or parts.username or parts.password or not parts.path.strip("/")
                or any(char.isspace() or char in "'`\\<>" for char in url)):
            raise CollectionError("Reader URL must be a private HTTPS base URL with its access key")
        access = "This link grants read access to the whole archive. Keep it private.\n\n```sh\nexport ARCHIVE_BASE='" + url.rstrip("/") + "/'\n```"
    else:
        access = "Use your private archive checkout or a read-only copy of the local snapshot. If your operator deployed a reader, obtain its private base URL separately and set `ARCHIVE_BASE` with a trailing slash."
    return template.replace("{{ACCESS}}", access)


def sync(cfg, jid=None):
    root = destination(cfg)
    repo = root / "archive"
    with (root / "writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (repo / ".git").exists():
            repo.mkdir(exist_ok=True)
            git(repo, "init", "-b", "main")
        if git(repo, "rev-list", "--all", "--count") == "0":
            git(repo, "commit", "--allow-empty", "-m", "Initialize private archive")
        if git(repo, "status", "--porcelain") or git(repo, "branch", "--show-current") != "main":
            raise CollectionError("Archive checkout must be clean on main")
        slug = cfg["git"]["github_repo"]
        cap = cfg["capture"]
        cli = source(cfg)
        if jid and (not active_group(load_json(repo / "index.json", {"groups": []}), jid)
                    or not discover(cli, cfg, only=jid)[0]):
            return {"status": "untracked"}
        mode = cap["attachments"]
        needs_s3 = cfg["storage"]["snapshots"] or mode in {"both", "object"}
        client = object_client(cfg) if needs_s3 else None
        desktop = DesktopHistory(Path(cap["desktop_database"])) if cap["desktop_database"] else None
        readable = ReadableBuilder(cli, cfg) if cap["readable"] else None
        media = Media(root, cli, mode, client, cfg["storage"]["bucket"], desktop=desktop) if mode != "off" else None
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp) / "snapshot"
            git(repo, "worktree", "add", "--quiet", "--detach", str(stage), "HEAD")
            try:
                if jid:
                    summary = collect_group(stage, cli, jid, desktop, readable, media)
                else:
                    summary = collect(stage, cli, cfg, media=media, desktop=desktop, readable=readable)
                (stage / "README.md").write_text(reader_guide(cfg))
                git(stage, "add", "-A")
                if git(stage, "diff", "--cached", "--name-only"):
                    git(stage, "commit", "-m", "Refresh selected group" if jid else "Refresh archive")
                commit = git(stage, "rev-parse", "HEAD")
                git(repo, "merge", "--ff-only", commit)
            finally:
                git(repo, "worktree", "remove", "--force", str(stage))
        if slug:
            remote = private_remote(slug)
            git(repo, "push", remote, "HEAD:refs/heads/main")
        if cfg["storage"]["snapshots"]:
            from .reader import ReaderPublisher
            ReaderPublisher(client, cfg["storage"]["bucket"]).publish(repo, root)
        return {"status": "published", "finished_at": now(), "commit": commit, **summary}
