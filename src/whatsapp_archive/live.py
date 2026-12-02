"""Accept signed local wacli notifications and refresh one group at a time."""

import hashlib
import hmac
import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer

from .collector import GROUP_ID, CollectionError, active_group, load_json, now

PORT = 8739
WEBHOOK_PATH = "/wacli"
MAX_BODY = 512 * 1024


class RefreshQueue:
    def __init__(self, refresh, report):
        self.refresh = refresh
        self.report = report
        self.jobs = queue.Queue()
        self.pending = set()
        self.lock = threading.Lock()
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def enqueue(self, jid):
        with self.lock:
            if jid not in self.pending:
                self.pending.add(jid)
                self.jobs.put((jid, now()))

    def run(self):
        while True:
            job = self.jobs.get()
            try:
                if job is None:
                    return
                jid, received = job
                # Leave room for one follow-up as soon as this refresh starts.
                with self.lock:
                    self.pending.remove(jid)
                try:
                    result = self.refresh(jid)
                except Exception as exc:
                    message = str(exc) if isinstance(exc, CollectionError) else type(exc).__name__
                    result = {"status": "failed", "group": jid, "error": message}
                self.report({"received_at": received, "finished_at": now(), **result})
            finally:
                self.jobs.task_done()

    def close(self):
        self.jobs.put(None)
        self.worker.join()


class LoopbackServer(ThreadingHTTPServer):
    def server_bind(self):
        # The receiver always uses a numeric loopback address. Skip reverse DNS at startup.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def listener(index, enqueue, secret: bytes, port=PORT):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *args):
            pass

        def finish_request(self, status):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            if self.path != WEBHOOK_PATH:
                return self.finish_request(404)
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self.finish_request(400)
            if not 0 < length <= MAX_BODY:
                return self.finish_request(413)
            body = self.rfile.read(length)
            signature = ("sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()).encode()
            supplied = self.headers.get("X-Wacli-Signature", "").encode("utf-8")
            if not hmac.compare_digest(signature, supplied):
                return self.finish_request(403)
            try:
                event = json.loads(body)
            except (ValueError, UnicodeError):
                return self.finish_request(400)
            if not isinstance(event, dict):
                return self.finish_request(400)
            jid = event.get("Chat")
            if (event.get("EventType", "message") != "message" or not event.get("ID")
                    or not isinstance(jid, str) or not GROUP_ID.fullmatch(jid)):
                return self.finish_request(204)
            try:
                tracked = active_group(load_json(index, {"groups": []}), jid)
            except (OSError, ValueError):
                return self.finish_request(503)
            if not tracked:
                return self.finish_request(204)
            enqueue(jid)
            return self.finish_request(202)

    return LoopbackServer(("127.0.0.1", port), Handler)
