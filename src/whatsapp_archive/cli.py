"""Command-line interface for a self-hosted WhatsApp group archive."""
import argparse
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path

from .backup import destination, source, sync
from .collector import CollectionError, discover
from .config import load
from .live import RefreshQueue, listener


def report(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def webhook_key(root):
    path = root / "webhook.secret"
    try:
        with path.open("x") as file:
            file.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    if path.stat().st_mode & 0o077 or len(key := path.read_bytes().strip()) < 32:
        raise CollectionError("Webhook key must be private and at least 32 bytes")
    return key


def stop_receiver(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run(cfg):
    opts = cfg["schedule"]
    if opts["mode"] == "manual":
        return sync(cfg)
    root = destination(cfg)
    stopped = threading.Event()
    def stop(*_):
        stopped.set()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    with ExitStack() as stack:
        cli = source(cfg)
        receiver = [cli.binary, *cli.options, "sync", "--follow"]
        live = opts["mode"] in {"live", "both"}
        if live:
            secret = webhook_key(root)
            jobs = RefreshQueue(lambda jid: sync(cfg, jid), report)
            stack.callback(jobs.close)
            server = listener(root / "archive/index.json", jobs.enqueue, secret, opts["port"])
            stack.callback(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            report({"status": "listening", "port": opts["port"]})
            receiver += ["--webhook", f"http://127.0.0.1:{opts['port']}/wacli", "--webhook-allow-private",
                         "--webhook-secret", secret.decode(), "--webhook-events", "message"]
        process = None
        if opts["receiver"] == "managed":
            process = subprocess.Popen(receiver, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            stack.callback(stop_receiver, process)
        interval = opts["interval_minutes"] * 60
        deadline = time.monotonic()
        while not stopped.is_set():
            if process is not None and process.poll() is not None:
                raise CollectionError("Managed receiver exited; check pairing and other store writers")
            if time.monotonic() >= deadline:
                try:
                    report(sync(cfg))
                except Exception as exc:
                    report({"status": "failed", "error": str(exc) if isinstance(exc, CollectionError) else type(exc).__name__})
                    if opts["mode"] == "live":
                        raise
                deadline = time.monotonic() + interval if opts["mode"] != "live" else float("inf")
            stopped.wait(1)
    return {"status": "stopped"}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preview", "sync", "run", "init-key"))
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    try:
        cfg = load(args.config)
        if args.command == "preview":
            groups, stats = discover(source(cfg), cfg)
            result = {"groups": [{"id": g["JID"], "name": g["Name"]} for g, _, _ in groups], **stats}
        elif args.command == "init-key":
            root = destination(cfg)
            webhook_key(root)
            result = {"key_file": str(root / "webhook.secret")}
        else:
            result = run(cfg) if args.command == "run" else sync(cfg)
        report(result)
        if result.get("attachment_failures"):
            sys.exit(2)
    except Exception as exc:
        report({"status": "failed", "error": str(exc) if isinstance(exc, CollectionError) else type(exc).__name__})
        sys.exit(1)


if __name__ == "__main__":
    main()
