# Configure the scope

Copy [the full example](../examples/config.toml) into a private settings directory. Settings use TOML. Paths support `~`; relative paths resolve from the config file. Restart the service after changing settings. Run `wa-archive preview --config "$CONFIG"` after each scope change.

| Group rule | Meaning |
| --- | --- |
| `ids`, `names`, `patterns` | Match any listed group ID, exact name or shell glob. Names and globs ignore case. Globs use `*`, `?` or character classes. Use IDs for duplicate names. |
| `members` | Require **every** listed member in the cached roster, in addition to a name or ID rule if present. Use verified WhatsApp IDs. Member-only selection works. |
| `exclude_ids`, `exclude_patterns` | Exclusions always win. Use an exact name as a pattern to exclude it. |
| `all = true` | With no positive name, ID or member filter, select every joined group except exclusions. An empty selection rule is otherwise rejected. |

For “customer groups that include our account manager, except tests”:

```toml
[groups]
patterns = ["Customer *"]
members = ["100@lid"]           # Fictional. Substitute the verified participant ID.
exclude_patterns = ["*test*"]
```

Get a roster with `wacli --read-only --json groups participants list --jid GROUP_ID`. Use `wacli --read-only --json contacts resolve MEMBER_ID` to check an identifier. A display name or numeric mention alone cannot establish that two identifiers belong to one person. If a business category has no reliable name or member rule, have the operator select explicit group IDs. Full syncs discover matching new groups. Previously archived groups that stop matching are marked inactive and retained.

| Setting | Choices and effect |
| --- | --- |
| `output` | Dedicated empty private folder outside any Git checkout. Defaults to `~/WhatsAppArchive`. Contains a data checkout, lock, media and optional webhook secret. |
| `wacli`, `store`, `account`, `owner_jid` | Override binary, choose a store **or** named account, optionally supply the verified owner ID for readable names. |
| `capture.readable`, `participants`, `changes`, `polls`, `calls` | Independent booleans, default true. Exact message exports and basic history coverage are always captured. Changes contain the available source events; participant lists are snapshots. |
| `capture.attachments` | `off`, `local` (default), `object` or `both`. The archiver checks original size and SHA-256 when wacli provides them. Optional `phone_retry = true` tries the paired phone for expired downloads. It waits 24 hours after a missing-file reply or one hour after a timeout before asking the phone again. |
| `capture.desktop_database` | Optional path to your macOS WhatsApp Desktop `ChatStorage.sqlite`, opened read-only. Leave empty to use only wacli. No whole database is copied. |
| `schedule` | Mode, interval, receiver ownership and localhost port. [Automation](automation.md) |
| `storage`, `git` | Independent object and private GitHub destinations. [Storage](storage.md) |
| `reader.url_file`, `reader.template_file` | Optional private reader link and README override. [Reader setup](readers.md) |

Capture changes apply to future exports. Existing files, copies and earlier Git or bucket snapshots are retained. For a narrower archive shared with a different audience, start with a new output, data repository, bucket and reader key. Anyone with archive-wide read access can read all groups it contains.
