# Install and make the first backup

Ask which group chats the user wants to archive. Use the [configuration guide](configuration.md) to match their description. Ask about any preferences they haven't given for attachments, timing, storage and reader access. Show the matching groups before the first backup.

Use macOS or Linux, Git, and Python 3.11+. Work as the local user who will own the archive. Put the public code, private configuration and private output in three separate locations.

```sh
git clone https://github.com/omshejul/whatsapp-chats-archiver.git
cd whatsapp-chats-archiver
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
umask 077
mkdir -p ~/.config/wa-archive
cp -n examples/config.toml ~/.config/wa-archive/config.toml
```

**Try a fictional backup first.** From the source checkout, run `python -m unittest discover -s tests -p test_example.py -v`. It runs the installed CLI against a fictional group, excludes another, reads a reply, retrieves an attachment and exercises live updates. It uses a temporary directory and needs no WhatsApp login.

## Pair wacli

Install with `brew install openclaw/tap/wacli` or download your platform's release. This collector targets the commands available in wacli 0.22.0. Check `wacli --version` and `wacli sync --help` for webhook support. [wacli installation](https://github.com/openclaw/wacli/blob/main/docs/install.md)

Run `wacli auth`. On the phone open **Settings → Linked devices → Link a device** and scan the terminal QR. Pair once. If an account is already paired, run `wacli --read-only --json auth status` instead. For a new pairing, `wacli auth --full-history` requests additional history. The phone decides what it supplies. If using a custom store or named account, pass the same global `--store PATH` or `--account NAME` to each manual wacli command and set it in the archiver config. Keep the paired store private. [Pairing and history options](https://github.com/openclaw/wacli/blob/main/docs/auth.md)

## Select and verify

1. List group names and IDs with `wacli --read-only --json groups list --limit 1000`. If your cached roster is missing, refresh it with `wacli sync --once --refresh-groups --idle-exit 15s` while there is no other receiver for that store.
2. Edit the private config. Replace the fictional group selection, choose the destination and capture settings, then run the commands below. Preview prints matched group names and IDs without exporting chats. For an ambiguous business description, resolve the actual list with the operator before starting collection.
3. Open the generated README and index in the output. Compare a known recent message to its archived ID. If media is enabled, open a stored original using the reader guide. Then choose a schedule and any off-device destination.

```sh
CONFIG="$HOME/.config/wa-archive/config.toml"
wa-archive preview --config "$CONFIG"
wa-archive sync --config "$CONFIG"
cat ~/WhatsAppArchive/archive/README.md
```

`sync` exports the current local wacli store. To fetch recent traffic first, run `wacli sync --once --idle-exit 15s` or keep a receiver running. A sleeping or disconnected machine can only archive new traffic after it reconnects. The [automation guide](automation.md) covers running the receiver continuously.

Unlinking this device on your phone stops future reception. Existing private backups remain available.
