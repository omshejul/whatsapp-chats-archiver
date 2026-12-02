"""Resolve scoped identities and conversation links without changing source rows."""

import re

from .collector import CollectionError, keep_raw, load_json, write_json

PERSON = re.compile(r"^[0-9]+@(s\.whatsapp\.net|lid)$")
REFERENCE = re.compile(r"(?<![\w@])@([0-9]+)(?![\w@]|\.\w)")
TEXT_FIELDS = ("Text", "DisplayText", "MediaCaption")


def valid_name(value):
    value = (value or "").strip()
    return value if value and value.casefold() not in {"you", "unknown"} and not re.fullmatch(r"\+?[0-9]+", value) and "@" not in value else None


class ReadableBuilder:
    def __init__(self, cli, config):
        self.cli = cli
        self.owner = config["owner_jid"]
        self.name_evidence = config.get("identity_name_evidence", {})

    def build(self, base, messages):
        participants = load_json(base / "participants.json", {}).get("data") or []
        members = (load_json(base / "desktop-messages.json", {}).get("data") or {}).get("members", [])
        known = {p.get("user_jid") for p in participants}
        known.update(m.get("ZMEMBERJID") for m in members)
        for m in messages:
            known.update((m.get("SenderJID"), m.get("quoted_sender_jid")))
            if m.get("FromMe"):
                known.add(self.owner)
        known = {j for j in known if j and PERSON.fullmatch(j)}
        tokens = {token for m in messages for field in TEXT_FIELDS for token in REFERENCE.findall(m.get(field) or "")}
        requested = sorted(known | {token + suffix for token in tokens for suffix in ("@lid", "@s.whatsapp.net")})

        # Previous exact responses retain verified mappings if a source lookup fails.
        responses = {}
        for path in (base / "identity-resolutions").glob("*.json"):
            for row in load_json(path).get("data") or []:
                if row.get("input") in requested:
                    responses[row["input"]] = row
        failed = 0
        for index, offset in enumerate(range(0, len(requested), 200)):
            batch = requested[offset:offset + 200]
            try:
                raw, response = self.cli("contacts", "resolve", *batch)
                rows = response.get("data")
                if not isinstance(rows, list) or any(row.get("input") not in batch for row in rows):
                    raise CollectionError("Identity response scope mismatch")
                if {row["input"] for row in rows} != set(batch):
                    raise CollectionError("Incomplete identity response")
                keep_raw(base / "identity-resolutions" / f"{index:04d}.json", raw, response)
                responses.update({row["input"]: row for row in rows})
            except CollectionError:
                failed += 1

        parent = {}

        def find(jid):
            parent.setdefault(jid, jid)
            if parent[jid] != jid:
                parent[jid] = find(parent[jid])
            return parent[jid]

        def join(ids):
            ids = sorted(j for j in ids if j and PERSON.fullmatch(j))
            known.update(ids)
            for jid in ids[1:]:
                parent[find(jid)] = find(ids[0])

        names = []
        evidence = {}

        def name(jid, value, priority, source, stamp=""):
            label = valid_name(value)
            if jid and PERSON.fullmatch(jid) and label:
                known.add(jid)
                names.append((priority, stamp, jid, label, source))

        for row in responses.values():
            source = row["input"]
            if row.get("resolved"):
                ids = {source, row.get("jid"), row.get("lid")}
                join(ids)
                for jid in ids - {None}:
                    evidence.setdefault(jid, set()).add("contacts_resolve")
            name(source, row.get("name"), 3, "contacts_resolve")
        for member in members:
            name(member.get("ZMEMBERJID"), member.get("ZCONTACTNAME") or member.get("ZFIRSTNAME"), 2, "desktop_group_member")
        for m in messages:
            jid = m.get("SenderJID")
            if m.get("FromMe"):
                join({self.owner, jid})
                for alias in (self.owner, jid):
                    if alias and PERSON.fullmatch(alias):
                        evidence.setdefault(alias, set()).add("message_from_me")
            name(jid, m.get("SenderName"), 1, "message_sender_name", m.get("Timestamp") or "")
        for jid, entry in self.name_evidence.items():
            if jid in known and entry.get("evidence"):
                name(jid, entry.get("name"), 0, "reviewed_identity_evidence")

        components = {}
        for jid in sorted(known):
            components.setdefault(find(jid), []).append(jid)
        labels = {}
        for priority, stamp, jid, label, source in sorted(names, reverse=True):
            labels.setdefault(find(jid), (label, source))
        people = {}
        for root, aliases in components.items():
            phones = [j for j in aliases if j.endswith("@s.whatsapp.net")]
            ambiguous = len(phones) > 1
            label, source = labels.get(root, (None, None))
            entry = {"canonical_jid": phones[0] if len(phones) == 1 else aliases[0], "aliases": aliases,
                     "name": None if ambiguous else label, "name_source": None if ambiguous else source,
                     "status": "ambiguous" if ambiguous else "resolved" if label else "unnamed",
                     "identity_evidence": sorted({s for j in aliases for s in evidence.get(j, set())})}
            if not ambiguous and source == "reviewed_identity_evidence":
                entry["name_evidence"] = next(self.name_evidence[j]["evidence"] for j in aliases if j in self.name_evidence and self.name_evidence[j].get("evidence") and valid_name(self.name_evidence[j].get("name")) == label)
            for jid in aliases:
                people[jid] = entry

        def person(jid):
            entry = people.get(jid)
            return {"jid": jid, **({k: entry[k] for k in ("canonical_jid", "name", "name_source", "status")} if entry else {"name": None, "status": "unresolved"})}

        def sender(m):
            value = person(self.owner if self.owner and m.get("FromMe") else m.get("SenderJID"))
            if not value.get("name") and valid_name(m.get("SenderName")):
                value.update(name=valid_name(m["SenderName"]), name_source="message_sender_name", status="source_name_only")
            if m.get("FromMe") and not value.get("name"):
                value.update(name="Archive owner", name_source="from_me", status="source_name_only")
            return value

        def mention(token):
            candidates = {people[j]["canonical_jid"]: person(j) for j in (token + "@lid", token + "@s.whatsapp.net") if j in people}
            if len(candidates) == 1:
                result = next(iter(candidates.values()))
            else:
                result = {"jid": None, "name": None, "status": "ambiguous" if candidates else "unresolved"}
            return {"token": "@" + token, "kind": "numeric_text_reference", **result}

        def resolve_text(text):
            def replace(match):
                value = mention(match[1])
                return "@" + value["name"] if value["status"] == "resolved" else match[0]
            return REFERENCE.sub(replace, text or "")

        by_id = {m["MsgID"]: m for m in messages}

        def target(message_id, quoted_sender=None):
            message = by_id.get(message_id)
            value = {"message_id": message_id, "available": message is not None,
                     "sender": sender(message) if message else person(quoted_sender),
                     "text": resolve_text(message.get("Text") or message.get("DisplayText")) if message else None}
            if quoted_sender:
                value["quoted_sender"] = person(quoted_sender)
                actual = value["sender"].get("canonical_jid")
                declared = value["quoted_sender"].get("canonical_jid")
                value["sender_matches_quote"] = actual == declared if actual and declared else None
            return value

        readable = []
        stats = {"messages": len(messages), "numeric_references": 0, "named_references": 0, "unresolved_references": 0,
                 "replies": 0, "missing_reply_targets": 0, "reactions": 0, "missing_reaction_targets": 0,
                 "reply_sender_conflicts": 0, "identity_lookup_failures": failed}
        for message in messages:
            refs = sorted({t for f in TEXT_FIELDS for t in REFERENCE.findall(message.get(f) or "")})
            mentions = [mention(token) for token in refs]
            reader = {"Sender": sender(message), "Mentions": mentions,
                      **{field: resolve_text(message.get(field)) for field in TEXT_FIELDS}}
            stats["numeric_references"] += len(mentions)
            stats["named_references"] += sum(m["status"] == "resolved" for m in mentions)
            stats["unresolved_references"] += sum(m["status"] != "resolved" for m in mentions)
            for field, destination, counter in (("quoted_msg_id", "ReplyTo", "replies"), ("ReactionToID", "ReactionTo", "reactions")):
                if message.get(field):
                    reader[destination] = target(message[field], message.get("quoted_sender_jid") if destination == "ReplyTo" else None)
                    stats[counter] += 1
                    if not reader[destination]["available"]:
                        stats["missing_reply_targets" if destination == "ReplyTo" else "missing_reaction_targets"] += 1
                    if reader[destination].get("sender_matches_quote") is False:
                        stats["reply_sender_conflicts"] += 1
            readable.append({**message, "Reader": reader})
        write_json(base / "people.json", {"schema_version": 1, "lookup_status": "unavailable_using_retained_evidence" if failed else "readable", "people": people})
        write_json(base / "readable-messages.json", {"success": True, "data": {"messages": readable, "source": {"scope": "readable_view", "messages": "messages.json", "people": "people.json"}, "readability": stats}, "error": None})
        return stats
