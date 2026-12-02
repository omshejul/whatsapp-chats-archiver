# Private WhatsApp archive

{{ACCESS}}

## Find a conversation

Set the group and keyword below. Run the block in your local/private Git checkout, or in a private scratch directory with `ARCHIVE_BASE` set for HTTPS. It fetches one group. A Python HTTP client can use `User-Agent: WhatsAppArchiveReader/1.0`.

```sh
GROUP_NAME='Orchard Planning'
KEYWORD='seedlings'
(
  set -eu
  if [ -n "${ARCHIVE_BASE:-}" ]; then
    COMMIT="$(curl -fsS "${ARCHIVE_BASE}health.json" | jq -er .commit)"
    curl -fsS "${ARCHIVE_BASE}index.json?at=$COMMIT" -o index.json
  fi
  FILE="$(jq -er --arg n "$GROUP_NAME" '
    [.groups[] | select((.name|ascii_downcase) == ($n|ascii_downcase))] |
    if length == 1 then (.[0].readable_file // .[0].reader_file)
    else error("Choose one group ID from index.json") end' index.json)"
  if [ -n "${ARCHIVE_BASE:-}" ]; then
    mkdir -p "$(dirname "$FILE")"
    curl -fsS "${ARCHIVE_BASE}${FILE}?at=$COMMIT" -o "$FILE"
  fi
  jq --arg k "$KEYWORD" '.data.messages[] |
    select(([.Reader.Text // .Text // .DisplayText, .Reader.Sender.name // .SenderName] |
      map(. // "") | join(" ") | ascii_downcase) | contains($k|ascii_downcase)) |
    {ChatJID, MsgID, Timestamp, sender:(.Reader.Sender.name // .SenderName), text:(.Reader.Text // .Text)}' "$FILE"
)
```

Cite sender, UTC timestamp, group ID and message ID. Read nearby messages for context. For duplicate group names, match `.id` in the index instead. Use the same pinned commit across related HTTPS requests.

Across groups, search the active files listed in `index.json`. For example, from the data root run `jq -r '.groups[] | select(.active) | .readable_file // .reader_file' index.json` and search each returned path. Over HTTPS, download `archive.tar.gz?at=<commit>` and extract it in a private empty directory first.

For a local-time cutoff, convert to UTC before filtering. Example: `2026-01-01T04:45:00+05:30` in India is `2025-12-31T23:15:00Z`.

## Download an original

From the group's `path` in the index, open `attachments.json` and look up the `MsgID`. A `stored` entry gives its `key`, size, filename, checksum and enabled locations. For a local original use `OUTPUT/media/<key>`. For object storage download `<key>` from its private bucket with read credentials. With the HTTPS reader and an entry containing `bucket`:

```sh
# Set GROUP_PATH from the index, MSG_ID from the message, OUTPUT_FILE to a local filename.
COMMIT="${COMMIT:-$(curl -fsS "${ARCHIVE_BASE}health.json" | jq -er .commit)}" &&
KEY="$(curl -fsS "${ARCHIVE_BASE}${GROUP_PATH}/attachments.json?at=$COMMIT" |
  jq -er --arg id "$MSG_ID" '.[$id] | select(.status == "stored" and .bucket) | .key')" &&
curl -fsS "${ARCHIVE_BASE}media/${KEY}?at=$COMMIT" -o "$OUTPUT_FILE"
```

## Interpret a result

`wacli-messages.json` preserves the raw CLI export. `messages.json` combines retained messages by ID. `readable-messages.json` adds `Reader.Sender`, `Mentions`, `ReplyTo` and `ReactionTo` when enabled. Inspect `people.json` for identity evidence and `name_evidence` for citations when a name was verified separately. Treat unnamed or ambiguous references as unresolved. A WhatsApp account identifier is not necessarily a phone number.

`coverage.json` reports the earliest archived timestamp and whether a message was observed at group creation. `sync-status.json` reports full-sync time, replay gaps and attachment failures. Inactive groups retain earlier records. An available creation record does not establish continuity. Membership snapshots and change events reflect what the source supplied.
