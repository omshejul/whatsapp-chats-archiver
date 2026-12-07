"""Recover scoped Desktop cache records and build a provenance-labelled view."""

import base64
import json
import mimetypes
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .collector import load_json, write_json

APPLE_EPOCH = 978307200
MEDIA_COLUMNS = {"Z_PK", "Z_ENT", "Z_OPT", "ZFILESIZE", "ZMOVIEDURATION", "ZMEDIAORIGIN", "ZLATITUDE", "ZLONGITUDE", "ZHACCURACY", "ZASPECTRATIO", "ZMEDIALOCALPATH", "ZTHUMBNAILLOCALPATH", "ZMEDIAURL", "ZTITLE", "ZVCARDNAME", "ZVCARDSTRING", "ZAUTHORNAME", "ZCOLLECTIONNAME"}


def json_value(value):
    if isinstance(value, bytes):
        return {"encoding": "base64", "value": base64.b64encode(value).decode()}
    return value


def timestamp(value):
    if value is None:
        return None
    return datetime.fromtimestamp(float(value) + APPLE_EPOCH, timezone.utc).isoformat().replace("+00:00", "Z")


def row_key(row):
    return row.get("ZSTANZAID") or f"desktop-row:{row['Z_PK']}"


class DesktopHistory:
    def __init__(self, database: Path | None = None):
        self.database = database or Path.home() / "Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite"

    def originals(self, jid, snapshot):
        document = load_json(snapshot, {})
        if document.get("chat_jid") != jid:
            return {}
        data = document["data"]
        items = {row["Z_PK"]: row for row in data["media_items"]}
        message_dir = self.database.parent / "Message"
        group_dir = message_dir / "Media" / jid
        originals = {}
        for row in data["messages"]:
            item = items.get(row.get("ZMEDIAITEM"), {})
            rel = Path(item.get("ZMEDIALOCALPATH") or "")
            size = item.get("ZFILESIZE")
            if rel.parts[:2] != ("Media", jid) or ".." in rel.parts or not isinstance(size, int) or size <= 0:
                continue
            path = message_dir / rel
            try:
                if path.resolve().is_relative_to(group_dir) and not path.is_symlink():
                    originals[row_key(row)] = path, size
            except (OSError, RuntimeError):
                continue
        return originals

    def read_group(self, jid):
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            messages = db.execute("SELECT m.* FROM ZWAMESSAGE m JOIN ZWACHATSESSION c ON c.Z_PK=m.ZCHATSESSION WHERE c.ZCONTACTJID=? ORDER BY m.ZMESSAGEDATE,m.Z_PK", (jid,)).fetchall()
            members = db.execute("SELECT g.* FROM ZWAGROUPMEMBER g JOIN ZWACHATSESSION c ON c.Z_PK=g.ZCHATSESSION WHERE c.ZCONTACTJID=?", (jid,)).fetchall()
            columns = [r[1] for r in db.execute("PRAGMA table_info(ZWAMEDIAITEM)") if r[1] in MEDIA_COLUMNS]
            media = db.execute("SELECT DISTINCT " + ",".join('i."' + c + '"' for c in columns) + " FROM ZWAMEDIAITEM i JOIN ZWAMESSAGE m ON m.ZMEDIAITEM=i.Z_PK JOIN ZWACHATSESSION c ON c.Z_PK=m.ZCHATSESSION WHERE c.ZCONTACTJID=?", (jid,)).fetchall()
            return {"messages": [{k: json_value(r[k]) for k in r.keys()} for r in messages],
                    "members": [{k: json_value(r[k]) for k in r.keys()} for r in members],
                    "media_items": [{k: json_value(r[k]) for k in r.keys()} for r in media]}

    def capture(self, jid, path):
        previous = load_json(path, {})
        try:
            current = self.read_group(jid)
        except (OSError, sqlite3.Error):
            if not previous or not previous.get("data", {}).get("messages"):
                document = {"source": "whatsapp_desktop_cache", "database": "ChatStorage.sqlite", "chat_jid": jid,
                            "capture_status": "unavailable_no_retained_history", "current_cache_record_count": None,
                            "retained_records_not_in_current_cache": 0,
                            "data": {"messages": [], "members": [], "media_items": []}}
                write_json(path, document)
                return document, "unavailable_no_retained_history", 0
            return previous, "unavailable_using_retained_history", previous.get("retained_records_not_in_current_cache", 0)
        retained = {}
        for table in ("messages", "members", "media_items"):
            key = row_key if table == "messages" else lambda row: row["Z_PK"]
            old = {key(row): row for row in previous.get("data", {}).get(table, [])}
            new = {key(row): row for row in current[table]}
            if table == "messages":
                missing = len(old.keys() - new.keys())
            old.update(new)
            retained[table] = sorted(old.values(), key=lambda row: (row.get("ZMESSAGEDATE") or 0, row["Z_PK"]))
        document = {"source": "whatsapp_desktop_cache", "database": "ChatStorage.sqlite", "chat_jid": jid,
                    "current_cache_record_count": len(current["messages"]),
                    "retained_records_not_in_current_cache": missing, "data": retained}
        write_json(path, document)
        return document, "readable", missing


def desktop_records(document, group):
    data = document["data"]
    members = {row["Z_PK"]: row for row in data["members"]}
    media = {row["Z_PK"]: row for row in data["media_items"]}
    result = []
    for row in data["messages"]:
        member = members.get(row.get("ZGROUPMEMBER"), {})
        item = media.get(row.get("ZMEDIAITEM"), {})
        local = item.get("ZMEDIALOCALPATH") or ""
        filename = Path(local).name if local else item.get("ZVCARDNAME") or ""
        mime = mimetypes.guess_type(filename)[0] if filename else None
        media_type = ""
        url = item.get("ZMEDIAURL")
        link_preview = bool(row.get("ZMESSAGETYPE") == 7 and not local and not item.get("ZFILESIZE")
                            and url and url in (row.get("ZTEXT") or ""))
        if local or (url and not link_preview):
            media_type = mime.split("/", 1)[0] if mime and mime.startswith(("image/", "video/", "audio/")) else "desktop_media"
        result.append({"ChatJID": group["JID"], "ChatName": group["Name"], "MsgID": row_key(row),
                       "SenderJID": member.get("ZMEMBERJID") or row.get("ZFROMJID") or "",
                       "SenderName": "You" if row.get("ZISFROMME") else member.get("ZCONTACTNAME") or row.get("ZPUSHNAME") or "",
                       "Timestamp": timestamp(row.get("ZMESSAGEDATE")), "FromMe": bool(row.get("ZISFROMME")),
                       "Text": row.get("ZTEXT") or "", "DisplayText": row.get("ZTEXT") or item.get("ZTITLE") or f"[Desktop record type {row.get('ZMESSAGETYPE')}, group event {row.get('ZGROUPEVENTTYPE')}]",
                       "MediaType": media_type, "MediaCaption": item.get("ZTITLE") or "", "Filename": filename,
                       "MimeType": mime or "", "ArchiveSource": "whatsapp_desktop_cache", "DesktopRowID": row["Z_PK"],
                       "DesktopMessageType": row.get("ZMESSAGETYPE"), "DesktopGroupEventType": row.get("ZGROUPEVENTTYPE"),
                       "IsGroupEvent": bool(row.get("ZGROUPEVENTTYPE"))})
        if link_preview:
            result[-1]["DesktopLinkPreview"] = True
    return result


def merged_history(base, group, cli_messages, desktop):
    rows, status, missing = [], "disabled", 0
    if desktop is not None:
        document, status, missing = desktop.capture(group["JID"], base / "desktop-messages.json")
        rows = desktop_records(document, group)
    previous = load_json(base / "messages.json", {}).get("data") or {}
    combined = {row["MsgID"]: row for row in previous.get("messages") or []}
    provenance = load_json(base / "message-sources.json", {})
    if previous.get("source", {}).get("scope") != "merged_reader_view":
        for message_id in combined:
            provenance.setdefault(message_id, {"sources": ["wacli"]})
    for row in rows:
        entry = provenance.setdefault(row["MsgID"], {"sources": []})
        if row["MsgID"] not in combined or "wacli" not in entry["sources"]:
            combined[row["MsgID"]] = row
        entry["desktop_row_id"] = row["DesktopRowID"]
        if "whatsapp_desktop_cache" not in entry["sources"]:
            entry["sources"].append("whatsapp_desktop_cache")
    for message in cli_messages:
        combined[message["MsgID"]] = message
        entry = provenance.setdefault(message["MsgID"], {"sources": []})
        if "wacli" not in entry["sources"]:
            entry["sources"].append("wacli")
    # Changes are read after the export. Their latest state wins over snapshots.
    for path in (base / "changed-messages").glob("*.json"):
        data = load_json(path).get("data") or {}
        message = data.get("message", data)
        if message.get("MsgID") and (message["MsgID"] not in combined or message.get("Revoked") or message.get("DeletedForMe") or message.get("DeletedAt") or (message.get("EditedAt") or "") > (combined[message["MsgID"]].get("EditedAt") or "")):
            combined[message["MsgID"]] = message
            entry = provenance.setdefault(message["MsgID"], {"sources": []})
            if "wacli_changed_message" not in entry["sources"]:
                entry["sources"].append("wacli_changed_message")
    messages = sorted(combined.values(), key=lambda row: (row.get("Timestamp") or "", row["MsgID"]))
    write_json(base / "message-sources.json", provenance)
    created = group.get("CreatedAt")
    def dt(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    boundary = bool(created and any(row.get("Timestamp") and abs((dt(row["Timestamp"]) - dt(created)).total_seconds()) <= 2 for row in messages))
    coverage = {"group_created_at": created, "earliest_archived_timestamp": next((m["Timestamp"] for m in messages if m.get("Timestamp")), None),
                "creation_boundary_present": boundary, "continuous_history_completeness": "not_certified_by_sources",
                "cli_records": len(cli_messages), "desktop_records": len(rows), "merged_records": len(messages),
                "desktop_status": status, "retained_desktop_records_not_in_current_cache": missing}
    write_json(base / "coverage.json", coverage)
    response = {"success": True, "data": {"messages": messages, "source": {"scope": "merged_reader_view", "raw_cli": "wacli-messages.json", "raw_desktop": "desktop-messages.json" if desktop is not None else None, "provenance": "message-sources.json"}}, "error": None}
    write_json(base / "messages.json", response)
    return messages, coverage
