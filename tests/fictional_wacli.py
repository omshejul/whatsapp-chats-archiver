#!/usr/bin/env python3
"""Offline stand-in for the CLI. Every name, group and attachment is invented."""
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if "--timeout" in args:
    args = args[args.index("--timeout") + 2:]
group = "1001@g.us"
member = "101@lid"
rows = [
    {"MsgID": "seed", "SenderName": "River", "SenderJID": member, "Text": "Bring seedlings", "Timestamp": "2025-12-31T22:00:00Z"},
    {"MsgID": "reply", "SenderName": "Finch", "SenderJID": "102@lid", "Text": "Thanks @101",
     "quoted_msg_id": "seed", "MediaType": "document", "Filename": "planting.txt", "Timestamp": "2025-12-31T22:01:00Z"},
]
updates = os.environ.get("FICTIONAL_UPDATES")
if updates and Path(updates).exists():
    rows += json.loads(Path(updates).read_text())
if args[:2] == ["groups", "list"]:
    data = [{"JID":group, "Name":"Orchard Planning"}, {"JID":"1002@g.us","Name":"Orchard Social"}]
elif args[:2] == ["groups", "participants"]:
    gid = args[args.index("--jid") + 1]
    data = [{"group_jid":gid, "user_jid":member}]
elif args[:2] == ["contacts", "resolve"]:
    data = [{"input":jid, "jid":jid, "resolved":jid in {member,"102@lid"}, "name":{member:"River","102@lid":"Finch"}.get(jid, "")} for jid in args[2:]]
elif args[:2] == ["messages", "export"] and args[args.index("--chat")+1] == group:
    data = {"messages":[{**m,"ChatJID":group} for m in rows]}
elif args[:2] == ["messages", "changes"]:
    data = {"next_checkpoint":"0","changes":[],"has_more":False}
elif args[:2] in (["calls","list"], ["polls","list"]):
    data = {args[0]:[]}
elif args[:2] == ["history","coverage"]:
    data = {"coverage":[]}
elif args[:2] == ["media","download"]:
    mid = args[args.index("--id") + 1]
    if mid == os.environ.get("FICTIONAL_EXPIRED"):
        raise SystemExit("download failed with status code 410")
    text = "Ready for harvest." if mid == "harvest" else "Plant after the last frost."
    Path(args[args.index("--output")+1]).write_text(text + "\n")
    data = {"downloaded":True}
elif args == ["doctor"]:
    data = {"session_revoked":False, "store":{}}
else:
    raise SystemExit(1)
print(json.dumps({"success":True, "data":data, "error":None}))
