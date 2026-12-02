# Give agents a reader README

The public [software README](../README.md) is the installer. The private data repository's README is the agent's entry point for reading conversations. Every sync generates it from [this sanitized template](../src/whatsapp_archive/archive-readme.md). The same guide ships in a bucket snapshot.

For local or private Git access, the generated README works as written. Grant read access only to the selected data repo. Local media requires access to the media directory; bucket media requires a read-only bucket credential or the optional gateway. Give readers their own access via your secret manager.

## Optional HTTPS reader for R2

1. Enable R2 object snapshots and choose `both` or `object` attachments if readers should download originals. Run one successful full sync.
2. Install the Cloudflare Wrangler CLI. Copy [the Worker](../worker/reader.mjs) and [the sample Wrangler config](../worker/wrangler.example.toml) into a separate deployment directory. Rename the config to `wrangler.toml`, set your Worker name and private bucket name, and run `npx wrangler login`. [Wrangler setup](https://developers.cloudflare.com/workers/wrangler/install-and-update/)
3. Generate a private capability file and set **only its hash** as the Worker secret. Run these commands in the deployment directory. The plaintext key grants read access to the entire archive.

```sh
umask 077
mkdir -p ~/.config/wa-archive
KEY_FILE="$HOME/.config/wa-archive/reader.key"
( set -C; openssl rand -hex 32 > "$KEY_FILE" )
# Deploy with the correct private bucket binding. Until the hash is set, requests return 404.
npx wrangler deploy
python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read().strip()).hexdigest())' "$KEY_FILE" |
  npx wrangler secret put READER_KEY_SHA256
```

4. Save `https://YOUR-WORKER-HOST/<key>/` to a private file. To avoid printing the key, set the host and compose the URL locally:
```sh
WORKER_HOST='your-worker.example.org'
{ printf 'https://%s/' "$WORKER_HOST"; tr -d '\n' < "$KEY_FILE"; printf '/\n'; } > ~/.config/wa-archive/reader.url
chmod 600 ~/.config/wa-archive/reader.url
```
5. Either distribute the URL separately or opt in to embedding it by setting `reader.url_file` to that private file. Sync again. Anyone who can read the resulting private README or bundle can use that URL. The public project contains no installation's URL. Check that an unauthenticated request returns 404, then fetch `health.json`, a pinned group file and one stored original using the private URL. The Worker accepts GET and HEAD only. Rotate by replacing the key and hash, updating the private URL file, and re-syncing.

## Customize the data README

Copy the template to a private file outside the data checkout and set `reader.template_file` to its path. Put `{{ACCESS}}` where the generator should insert access instructions. Direct edits to the generated README are overwritten on sync. Keep it short:

- Start with the access method this deployment actually uses. Name the exact environment variable for the reader. Provide read-only credentials through your chosen channel; a writer credential never belongs here.
- Include one real command that finds a named group, fetches the file from the index and searches it. Use fictional examples or operator-approved names. Keep cross-group search, downloads, UTC cutoffs and message citations easy to find.
- Explain what is raw, which identity fields are derived, how to read unresolved mentions, and where to see history or attachment gaps. For operator-verified names, optionally set `reader.name_evidence_file` to a private JSON file. For example, `{"101@lid":{"name":"River","evidence":[{"source":"fictional roster","reference":"row 3"}]}}`. The readable view uses cited names as a fallback for identities already present in the group and includes the citation in `people.json`. Choose references your readers may see.
- Try the README as a reader with only its intended access. Find a message, follow its reply and open a stored attachment. Share the **private data repository README** with those readers.
