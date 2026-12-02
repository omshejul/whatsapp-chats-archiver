# WhatsApp Chats Archiver

Back up selected WhatsApp groups on macOS or Linux. You pair your own [wacli](https://github.com/openclaw/wacli) linked device. The archiver saves raw CLI exports, a searchable view of conversations, and available attachments. A local backup needs Python, Git and wacli. It needs no cloud account or AI model.

**There are two repositories.** This public repository holds the software and setup guides. Each installation writes to a separate private archive on the operator's machine. If you choose GitHub backup, your agent creates a second, **private** GitHub repository for that archive. Its generated README teaches readers how to find messages and download files.

## Give this to your agent

> Set up WhatsApp Chats Archiver for me. Back up groups matching “Project *”, exclude “Project Social”, and show me the matches before the first backup. Save attachments locally. Run hourly and explain my options for an off-device copy and read-only access.

Replace the group description with yours. You can pick exact names, IDs, name patterns, required members, exclusions, or all joined groups.

| Choose | Options |
| --- | --- |
| When | Manual, scheduled at your interval, live on new messages, or live plus scheduled catch-up. **Hourly needs no webhook.** Live uses a signed webhook on localhost. |
| What | Group messages and history coverage, plus optional readable names and replies, participant snapshots, changes, calls, polls, Desktop history and original files. |
| Where | Local disk, optional private GitHub for JSON, optional private R2 or S3-compatible storage for snapshots and/or originals. **An off-device copy is strongly recommended** if you need to recover after losing the machine. |
| Who can read | Local filesystem access, read-only access to your private data repo or bucket, or an optional read-only Cloudflare Worker on your own R2 bucket. |

1. [Install, pair and run the first backup](docs/setup.md). Includes a fictional demo you can run before pairing.
2. [Translate a group description into configuration](docs/configuration.md). Start from the [example config](examples/config.toml).
3. [Set up scheduled or live backups](docs/automation.md).
4. [Create the separate private data repository, configure storage and test recovery](docs/storage.md).
5. [Set up the archive README for reader agents](docs/readers.md). The [reader template](src/whatsapp_archive/archive-readme.md) uses fictional search examples.

History and expired files depend on what WhatsApp makes available to the linked device. Each group records its earliest archived timestamp and whether the creation boundary was observed. [Upstream history guide](https://github.com/openclaw/wacli/blob/main/docs/history.md)

MIT licensed. This is an independent project using wacli.
