# Run backups automatically

`wa-archive sync --config "$CONFIG"` exports once. `wa-archive run --config "$CONFIG"` follows the configured mode. Run one instance per output and one wacli receiver per linked store.

| Mode | What runs |
| --- | --- |
| `manual` | One full export and exit. Refresh the wacli store yourself or use an existing receiver. |
| `scheduled` | Full export at startup and every `interval_minutes` (default 60). No webhook setup. |
| `live` | Full export at startup, then a signed message webhook refreshes the affected tracked group and captures new attachments immediately. A full sync discovers groups and retries missed or failed attachments. |
| `both` | Live group refresh plus scheduled full exports. Recommended when readers need recent messages and catch-up after missed notifications. |

For managed scheduled/live modes, the archiver launches `wacli sync --follow`. In live modes it generates an owner-only secret, binds the listener to `127.0.0.1`, and configures the receiver. No public webhook or inbound internet port is needed. Pick a free `schedule.port`. The receiver sends a notification after storing a message. A burst during a refresh queues one follow-up. Live and full publication share a filesystem lock.

For a receiver you already manage, choose `receiver = "external"`. Scheduled exports only need its local store. For live updates, first run `wa-archive init-key --config "$CONFIG"`, then add these flags to that existing receiver, substituting your output path and configured port:

```sh
wacli sync --follow --webhook http://127.0.0.1:8739/wacli --webhook-allow-private \
  --webhook-events message --webhook-secret "$(cat ~/WhatsAppArchive/webhook.secret)"
```

The wacli version used here accepts the secret as a command argument. Keep process listings and service definitions private. Start the archiver listener before restarting the external receiver. Live uses the groups in the most recent full index and rechecks current selection before updating them.

## Keep the process running

Start it once in the foreground. After a successful sync, install the matching service example below. Replace all `/absolute/...` paths with your own, including an absolute `wacli` in the config. A service may have a different PATH and credential environment from your shell. Give it access to the same linked store, private Git credentials and optional storage profile.

- **macOS:** Copy [the LaunchAgent](../examples/archiver.plist) to `~/Library/LaunchAgents/local.whatsapp-chats-archiver.plist`, edit it, then run `launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/local.whatsapp-chats-archiver.plist`. Stop with `launchctl bootout "gui/$(id -u)/local.whatsapp-chats-archiver"`. Create the private log directory in the template first.
- **Linux:** Copy [the user service](../examples/archiver.service) to `~/.config/systemd/user/wa-archive.service`, edit it, and run `systemctl --user daemon-reload && systemctl --user enable --now wa-archive.service`. Inspect with `journalctl --user -u wa-archive`. Stop with `systemctl --user disable --now wa-archive.service`.

For cron or your own scheduler, run the one-shot `sync` command at your preferred interval and keep wacli current separately. After setup, compare the newest source message ID to the private archive, check `sync-status.json` and examine any media failures. Sleep, network outages and expired source history can delay or limit recovery.
