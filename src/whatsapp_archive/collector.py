"""Collect scoped raw CLI responses. WhatsApp is never mutated."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import sqlite3
import subprocess
import time
from contextlib import closing
from functools import cached_property
from datetime import datetime, timezone
from pathlib import Path

LIMIT = 100_000
GROUP_ID = re.compile(r"^[0-9]+(?:-[0-9]+)?@g\.us$")


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def load_json(path: Path, default=None):
    return json.loads(path.read_bytes()) if path.exists() else default


class CollectionError(RuntimeError):
    pass


class CheckpointExpired(CollectionError):
    pass


class SourceNotFound(CollectionError):
    pass


class MediaUnavailable(CollectionError):
    """An attachment error that is safe to include in the manifest."""


class Wacli:
    def __init__(self, binary: str, *, options=(), phone_retry=False, retry_dir=None):
        self.binary = binary
        self.options = list(options)
        self.phone_retry = phone_retry
        self.retry_dir = retry_dir

    @cached_property
    def store_database(self):
        _, response = self("doctor")
        directory = (response.get("data") or {}).get("store_dir")
        return Path(directory) / "wacli.db" if directory and Path(directory).is_absolute() else None

    def media_identity(self, jid, mid):
        """Read the original plaintext SHA-256 and byte count omitted by the export."""
        try:
            if self.store_database is None:
                return None
            with closing(sqlite3.connect(self.store_database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                row = db.execute("SELECT file_sha256, file_length FROM messages WHERE chat_jid=? AND msg_id=?",
                                 (jid, mid)).fetchone()
            if row and isinstance(row[0], bytes) and len(row[0]) == 32 and isinstance(row[1], int) and row[1] > 0:
                return row[0].hex(), row[1]
        except (CollectionError, sqlite3.Error, OSError, subprocess.TimeoutExpired):
            pass
        return None

    def retry_expired(self, args):
        receipt = None
        if self.retry_dir is not None:
            group, mid = (args[args.index(flag) + 1] for flag in ("--chat", "--id"))
            receipt = self.retry_dir / hashlib.sha256((group + "\0" + mid).encode()).hexdigest()
            try:
                saved = load_json(receipt, {})
                if saved.get("reason") in {"not_on_phone", "phone_no_response"} and saved["until"] > time.time():
                    raise MediaUnavailable(saved["reason"])
            except (ValueError, KeyError, TypeError):
                pass
        try:
            result = subprocess.run(
                [self.binary, *self.options, "--json", "--timeout", "45s", *args, "--retry-on-phone"],
                capture_output=True, timeout=60,
            )
            if not result.returncode:
                return result
            detail = (result.stdout + result.stderr).lower()
            if b"not_on_phone" in detail:
                reason = "not_on_phone"
            elif b"no_response" in detail:
                reason = "phone_no_response"
            else:
                raise MediaUnavailable("expired_link_recovery_failed")
        except subprocess.TimeoutExpired:
            reason = "phone_no_response"
        if receipt:
            delay = 86400 if reason == "not_on_phone" else 3600
            write_json(receipt, {"reason": reason, "until": time.time() + delay})
        raise MediaUnavailable(reason)

    def __call__(self, *args: str) -> tuple[bytes, dict]:
        result = subprocess.run(
            [self.binary, *self.options, "--read-only", "--json", "--timeout", "45s", *args],
            capture_output=True, timeout=60,
        )
        if self.phone_retry and args[:2] == ("media", "download") and result.returncode:
            # The CLI first checks verified local originals. Expired CDN files
            # can be recovered from the primary phone via the running daemon.
            # This bounded retrieval writes local media state, never a chat send.
            error_output = result.stdout + result.stderr
            if any(f"status code {code}".encode() in error_output for code in (403, 404, 410)):
                result = self.retry_expired(args)
        # Never place command stderr or arbitrary message contents in service logs.
        if result.returncode:
            error_output = (result.stdout + result.stderr).lower()
            if args[:2] == ("messages", "changes") and b"expir" in error_output:
                raise CheckpointExpired("Change-feed checkpoint expired")
            if args[:2] == ("messages", "show") and b"sql: no rows in result set" in error_output:
                raise SourceNotFound("Source message is no longer retained")
            raise CollectionError(f"CLI command failed: {' '.join(args[:2])}")
        try:
            parsed = json.loads(result.stdout)
        except (ValueError, UnicodeError) as exc:
            raise CollectionError("CLI returned invalid JSON") from exc
        if not isinstance(parsed, dict) or parsed.get("success") is not True:
            raise CollectionError("CLI response was not successful")
        return result.stdout, parsed


def payload(response):
    data = response.get("data")
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k not in {"page", "source"}}
    return data


def keep_raw(path: Path, raw: bytes, response: dict) -> None:
    """Keep exact stdout, ignoring freshness-only changes for Git churn."""
    if path.exists() and payload(json.loads(path.read_bytes())) == payload(response):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def checked_rows(response: dict, key: str, group_id: str, *, unlimited=False) -> list:
    data = response.get("data")
    if not isinstance(data, dict) or key not in data:
        raise CollectionError(f"Missing {key} response")
    rows = [] if data[key] is None else data[key]
    if not isinstance(rows, list):
        raise CollectionError(f"Unexpected {key} response")
    page = data.get("page", response.get("page", {})) or {}
    if page.get("has_more") or (not unlimited and len(rows) >= LIMIT):
        raise CollectionError(f"Incomplete {key} export for {group_id}")
    for row in rows:
        if not isinstance(row, dict):
            raise CollectionError(f"Unexpected {key} record")
        scope = row.get("ChatJID", row.get("chat_jid", ""))
        if scope != group_id:
            raise CollectionError(f"Wrong group in {key} export")
    return rows


def identities(cli, jid: str) -> set[str]:
    _, response = cli("contacts", "resolve", jid)
    found = {jid}
    for row in response["data"] or []:
        if row.get("resolved") and row.get("jid") == jid:
            found.update(row[k] for k in ("jid", "lid") if row.get(k))
    return found


def discover(cli, config: dict, only=None):
    rules = config["groups"]
    members_required = [identities(cli, jid) for jid in rules["members"]]
    def matches(name, patterns):
        return any(fnmatch.fnmatchcase(name, pattern.casefold()) for pattern in patterns)
    _, response = cli("groups", "list", "--limit", str(LIMIT))
    groups = response.get("data") or []
    if not isinstance(groups, list) or len(groups) >= LIMIT:
        raise CollectionError("Group discovery may be truncated")
    selected, missing = [], 0
    for group in groups:
        jid = group["JID"]
        if not GROUP_ID.fullmatch(jid):
            raise CollectionError("Unexpected group ID")
        left = group.get("LeftAt", "")
        if left and not left.startswith("0001-"):
            continue
        if only is not None and jid != only:
            continue
        name = group["Name"].casefold()
        if jid in rules["exclude_ids"] or matches(name, rules["exclude_patterns"]):
            continue
        named = rules["ids"] or rules["names"] or rules["patterns"]
        if named and not (jid in rules["ids"] or name in {n.casefold() for n in rules["names"]} or matches(name, rules["patterns"])):
            continue
        raw, participants = cli("groups", "participants", "list", "--jid", jid)
        rows = participants.get("data") or []
        if not isinstance(rows, list):
            raise CollectionError("Unexpected participant response")
        if any(row.get("group_jid") != jid for row in rows):
            raise CollectionError("Wrong group in participant response")
        members = {row["user_jid"] for row in rows}
        missing += not bool(rows)
        if all(members & aliases for aliases in members_required):
            selected.append((group, raw, participants))
    return selected, {"groups_checked": len(groups), "missing_roster_snapshots": missing}


def scoped_changes(cli, checkpoint: str | None, allowed: set[str]):
    """Never publish global change-feed responses or unrelated chat IDs."""
    changes = []
    if checkpoint is None:
        _, response = cli("messages", "changes", "--checkpoint")
        return changes, response["data"]["next_checkpoint"], False
    cursor = checkpoint
    for _ in range(1000):
        try:
            _, response = cli("messages", "changes", "--since", cursor, "--limit", "10000")
        except CheckpointExpired:
            # Full group snapshots still recover current retained content. Do not
            # claim this recovers the expired intermediate change history.
            _, response = cli("messages", "changes", "--checkpoint")
            return [], response["data"]["next_checkpoint"], True
        data = response["data"]
        changes.extend(row for row in data["changes"] if row["chat_jid"] in allowed)
        cursor = data["next_checkpoint"]
        if not data["has_more"]:
            return changes, cursor, False
    raise CollectionError("Change feed exceeded bounded traversal")


def export_group_messages(base: Path, cli, jid: str, *, raw_reader=False) -> list:
    raw, response = cli("messages", "export", "--chat", jid, "--limit", str(LIMIT))
    rows = checked_rows(response, "messages", jid)
    keep_raw(base / "wacli-messages.json", raw, response)
    if raw_reader:
        keep_raw(base / "messages.json", raw, response)
    return rows


def active_group(index: dict, jid: str) -> dict | None:
    return next((g for g in index["groups"] if g["id"] == jid and g["active"]), None)


def collect_attachments(base, entry, messages, media, *, fresh_only=False):
    from .media import remove_link_previews

    previous = load_json(base / "attachments.json", {})
    index = remove_link_previews(previous, messages, entry["id"])
    if media is not None:
        candidates = [m for m in messages if m.get("MediaType") and (not fresh_only or m["MsgID"] not in index)]
        if candidates:
            index = media.archive(entry["id"], candidates, index, base)
    write_json(base / "attachments.json", index)
    entry["attachments"] = len(index)
    failures = sum(item.get("status") == "failed" for item in index.values())
    old_failures = sum(item.get("status") == "failed" for item in previous.values())
    return failures, failures - old_failures


def collect_group(root: Path, cli, jid: str, desktop, readable, media=None) -> dict:
    from .history import merged_history

    index = load_json(root / "index.json")
    entry = active_group(index, jid)
    if entry is None:
        raise CollectionError("Group is no longer tracked")
    base = root / "groups" / jid
    group = load_json(base / "group.json")
    if not group or group["JID"] != jid:
        raise CollectionError("Missing tracked group metadata")
    rows = export_group_messages(base, cli, jid)
    messages, entry["origin_coverage"] = merged_history(base, group, rows, desktop)
    entry["message_count"] = len(messages)
    failures, delta = collect_attachments(base, entry, messages, media, fresh_only=True)
    if delta:
        status = load_json(root / "sync-status.json")
        status["attachment_failures"] += delta
        write_json(root / "sync-status.json", status)
    if readable:
        entry["readability"] = readable.build(base, messages)
        entry["readable_file"] = f"groups/{jid}/readable-messages.json"
        entry["people_file"] = f"groups/{jid}/people.json"
    write_json(root / "index.json", index)
    return {"groups": 1, "group": jid, "messages": len(messages), "attachment_failures": failures}


def collect(root: Path, cli, config: dict, media=None, desktop=None, readable=None) -> dict:
    selected, discovery = discover(cli, config)
    previous = load_json(root / "index.json", {"groups": []})
    previous_state = load_json(root / "archive-state.json", {})
    allowed = {group["JID"] for group, _, _ in selected}
    # Capture an anchor before initial snapshots to cover writes during bootstrap.
    start_checkpoint = previous_state.get("checkpoint")
    if config["capture"]["changes"] and start_checkpoint is None:
        _, start_response = cli("messages", "changes", "--checkpoint")
        start_checkpoint = start_response["data"]["next_checkpoint"]
    observed_at = now()
    groups = []
    failures = 0
    for group, participants_raw, participants in selected:
        jid = group["JID"]
        base = root / "groups" / jid
        write_json(base / "group.json", group)  # original group record, unchanged fields
        if config["capture"]["participants"]:
            keep_raw(base / "participants.json", participants_raw, participants)
        messages = export_group_messages(base, cli, jid, raw_reader=False)
        for command, key, limit in (("calls", "calls", str(LIMIT)), ("polls", "polls", "0")):
            if not config["capture"][command]:
                continue
            raw, response = cli(command, "list", "--chat", jid, "--limit", limit)
            rows = checked_rows(response, key, jid, unlimited=command == "polls")
            keep_raw(base / f"{command}.json", raw, response)
            if command == "polls":
                for poll in rows:
                    poll_id = poll.get("msg_id", poll.get("MsgID"))
                    if not poll_id:
                        raise CollectionError("Poll response missing message ID")
                    poll_raw, detail = cli("poll", "show", "--to", jid, "--id", poll_id)
                    poll_data = detail.get("data") or {}
                    if poll_data.get("chat_jid") != jid or poll_data.get("msg_id") != poll_id:
                        raise CollectionError("Wrong scope in poll detail response")
                    safe_id = hashlib.sha256(poll_id.encode()).hexdigest()
                    keep_raw(base / "poll-details" / f"{safe_id}.json", poll_raw, detail)
        raw, coverage = cli("history", "coverage", "--chat", jid, "--include-blocked")
        coverage_rows = checked_rows(coverage, "coverage", jid, unlimited=True)
        keep_raw(base / "history-coverage.json", raw, coverage)
        groups.append({
            "id": jid, "name": group["Name"], "active": True,
            "path": f"groups/{jid}", "message_count": len(messages),
            "roster_snapshot_at": max((r.get("updated_at", "") for r in (participants["data"] or [])), default=None),
            "coverage": coverage_rows,
            "raw_cli_file": f"groups/{jid}/wacli-messages.json",
            "reader_file": f"groups/{jid}/messages.json",
        })
    for group in previous["groups"]:
        if group["id"] not in allowed:
            groups.append({**group, "active": False})
    changes, checkpoint, replay_gap = scoped_changes(cli, start_checkpoint, allowed) if config["capture"]["changes"] else ([], None, False)
    by_group = {}
    for change in changes:
        by_group.setdefault(change["chat_jid"], []).append(change)
    for jid, rows in by_group.items():
        # Keep each source change record's original fields. The full global
        # envelope stays out of the repository because it includes other chats.
        path = root / "groups" / jid / "changes" / f"{rows[0]['sequence']}-{rows[-1]['sequence']}.json"
        write_json(path, rows)
        for msg_id in {row["msg_id"] for row in rows}:
            try:
                raw, response = cli("messages", "show", "--chat", jid, "--id", msg_id)
            except SourceNotFound:
                continue  # removal reference remains in changes even after local purge
            data = response.get("data") or {}
            message = data.get("message", data)
            if message.get("ChatJID") != jid or message.get("MsgID") != msg_id:
                raise CollectionError("Wrong group in changed-message response")
            safe_id = hashlib.sha256(msg_id.encode()).hexdigest()
            keep_raw(root / "groups" / jid / "changed-messages" / f"{safe_id}.json", raw, response)
    for entry in groups:
        if not entry["active"]:
            continue
        jid = entry["id"]
        base = root / "groups" / jid
        messages = load_json(base / "wacli-messages.json")["data"]["messages"] or []
        from .history import merged_history
        messages, entry["origin_coverage"] = merged_history(base, load_json(base / "group.json"), messages, desktop)
        count, _ = collect_attachments(base, entry, messages, media)
        failures += count
        entry["message_count"] = len(messages)
    if readable is not None:
        for entry in groups:
            base = root / "groups" / entry["id"]
            messages = load_json(base / "messages.json")["data"]["messages"] or []
            entry["readability"] = readable.build(base, messages)
            entry["readable_file"] = entry["path"] + "/readable-messages.json"
            entry["people_file"] = entry["path"] + "/people.json"
    _, health = cli("doctor")
    health_data = health.get("data") or {}
    # Only explicit health fields, never auth/account details or unrelated metadata.
    store = health_data.get("store") or {}
    gaps = previous_state.get("replay_gaps", [])
    if replay_gap:
        gaps.append({"detected_at": observed_at, "reason": "source_checkpoint_expired"})
    status = {
        "schema_version": 1, "collected_at": observed_at,
        "source": "wacli_and_desktop_cache" if desktop is not None else "wacli_local_archive", "source_last_successful_sync_at": store.get("last_sync_at"),
        "source_last_activity_at": store.get("last_activity_at"),
        "source_freshness": {
            "sync_timestamp_meaning": "completed_bootstrap_or_one_shot_sync_or_offline_backlog",
            "sync_timestamp_is_message_cutoff": False,
            "activity_timestamp_meaning": "session_activity_including_keepalives_and_media_recovery",
            "activity_alone_proves_message_receipt": False,
        },
        "session_revoked": health_data.get("session_revoked", False),
        "replay_gap": bool(gaps), "attachment_failures": failures,
        "initial_history": "available linked-device and retained Desktop history; per-group creation coverage in coverage.json" if desktop is not None else "retained local history only; earlier events may be missing",
        "membership": "latest locally cached participant snapshots; not a join/leave audit",
        "intermediate_edits": "CLI change feed references current state; intermediate content may be absent",
        **discovery,
        "groups_at_creation": sum(bool(g.get("origin_coverage", {}).get("creation_boundary_present")) for g in groups if g["active"] and g.get("origin_coverage")),
        "history_completeness": "creation boundary and raw source coverage are explicit; unavailable intermediate/deleted history is not invented",
    }
    write_json(root / "index.json", {"schema_version": 1, "groups": sorted(groups, key=lambda g: g["name"].casefold())})
    write_json(root / "sync-status.json", status)
    write_json(root / "archive-state.json", {"checkpoint": checkpoint, "schema_version": 1, "replay_gaps": gaps})
    return {"groups": len(allowed), "messages": sum(g["message_count"] for g in groups if g["active"]),
            "groups_at_creation": status["groups_at_creation"],
            "attachment_failures": failures, "changes": len(changes), "replay_gap": replay_gap}
