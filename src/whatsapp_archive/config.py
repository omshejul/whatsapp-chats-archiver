"""Private settings. Relative paths are relative to the settings file."""
import json
import re
import tomllib
from pathlib import Path

from .collector import CollectionError, GROUP_ID

DEFAULTS = {
    "output": "~/WhatsAppArchive", "wacli": "wacli", "store": "", "account": "", "owner_jid": "",
    "groups": {"ids": [], "names": [], "patterns": [], "members": [], "exclude_ids": [],
               "exclude_patterns": [], "all": False},
    "capture": {"readable": True, "participants": True, "calls": True, "polls": True,
                "changes": True, "attachments": "local", "desktop_database": "", "phone_retry": False},
    "schedule": {"mode": "manual", "interval_minutes": 60, "port": 8739, "receiver": "managed"},
    "storage": {"bucket": "", "endpoint": "", "region": "", "snapshots": False},
    "git": {"github_repo": ""},
    "reader": {"url_file": "", "template_file": "", "name_evidence_file": ""},
}

def settings(values, defaults, prefix=""):
    if not isinstance(values, dict) or values.keys() - defaults.keys():
        raise CollectionError(f"Unknown option or invalid table in {prefix or 'configuration'}")
    result = {}
    for key, default in defaults.items():
        value = values.get(key, default)
        if isinstance(default, dict):
            result[key] = settings(value, default, prefix + key + ".")
            continue
        if type(value) is not type(default) or isinstance(value, list) and not all(isinstance(x, str) and x.strip() for x in value):
            raise CollectionError(f"Invalid value for {prefix}{key}")
        result[key] = value
    return result


def load(path):
    path = path.expanduser().resolve()
    with path.open("rb") as file:
        config = settings(tomllib.load(file), DEFAULTS)
    def absolute(value):
        return str((path.parent / Path(value).expanduser()).resolve())
    for key in ("output", "store"):
        if config[key]:
            config[key] = absolute(config[key])
    if not config["output"] or not config["wacli"]:
        raise CollectionError("Set output and wacli to nonempty paths")
    if "/" in config["wacli"]:
        config["wacli"] = absolute(config["wacli"])
    desktop = config["capture"]["desktop_database"]
    if desktop:
        config["capture"]["desktop_database"] = absolute(desktop)
    for key in ("url_file", "template_file", "name_evidence_file"):
        if config["reader"][key]:
            config["reader"][key] = absolute(config["reader"][key])
    groups, capture, schedule, storage = (config[k] for k in ("groups", "capture", "schedule", "storage"))
    if not any(groups[k] for k in ("ids", "names", "patterns", "members", "all")):
        raise CollectionError("Select groups by ID, name, pattern or member, or set groups.all explicitly")
    if not all(GROUP_ID.fullmatch(x) for x in groups["ids"] + groups["exclude_ids"]):
        raise CollectionError("Use group IDs from wacli groups list")
    people = groups["members"] + ([config["owner_jid"]] if config["owner_jid"] else [])
    if any(not re.fullmatch(r"[0-9]+@(lid|s\.whatsapp\.net)", x) for x in people):
        raise CollectionError("Use verified member IDs ending in @lid or @s.whatsapp.net")
    if config["account"] and config["store"]:
        raise CollectionError("Choose either store or account")
    if schedule["mode"] not in {"manual", "scheduled", "live", "both"} or schedule["receiver"] not in {"managed", "external"}:
        raise CollectionError("Invalid schedule mode or receiver")
    if schedule["interval_minutes"] < 1 or not 1 <= schedule["port"] <= 65535:
        raise CollectionError("Invalid interval or port")
    if capture["attachments"] not in {"off", "local", "object", "both"}:
        raise CollectionError("Invalid attachment mode")
    if (storage["snapshots"] or capture["attachments"] in {"object", "both"}) and not storage["bucket"]:
        raise CollectionError("Set storage.bucket for object uploads")
    remote = config["git"]["github_repo"]
    if remote and not re.fullmatch(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*", remote):
        raise CollectionError("Set github_repo to owner/repository")
    evidence_path = config["reader"]["name_evidence_file"]
    if evidence_path:
        evidence = json.loads(Path(evidence_path).read_text())
        if not isinstance(evidence, dict) or any(
            not re.fullmatch(r"[0-9]+@(lid|s\.whatsapp\.net)", jid) or not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str) or not entry.get("evidence")
            for jid, entry in evidence.items()
        ):
            raise CollectionError("Expected identity IDs with a name and evidence")
        config["identity_name_evidence"] = evidence
    return config
