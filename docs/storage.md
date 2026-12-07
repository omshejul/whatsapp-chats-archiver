# Choose backup destinations

Every installation creates a dedicated local Git repository at `OUTPUT/archive`. Local originals live under `OUTPUT/media`, outside Git. You can use GitHub, object storage, both, or neither. Keep a second copy on a different machine or provider if you need disaster recovery.

## Create a distinct private GitHub repository

1. Choose a **new empty data repository** in the operator's own account. Give it a different name from the public archiver. Keep using the public checkout only to install and update the software. Run `gh auth login` and `gh auth setup-git` as the service user.
2. Create the destination without a README, license, .gitignore or initial commit. For example, run `gh repo create YOUR-ACCOUNT/team-chat-backups --private`. Check it with `gh repo view YOUR-ACCOUNT/team-chat-backups --json nameWithOwner,visibility`.
3. In the private config set `[git]` → `github_repo = "YOUR-ACCOUNT/team-chat-backups"`. Run a full sync. The archiver checks the destination is private via the GitHub API before pushing. It writes archive JSON and the generated reader README on `main`. It uses ordinary fast-forward pushes. Give one machine responsibility for writing to this repo.
4. Open the new private repo with reader credentials. Verify `README.md`, `index.json`, and a selected group's files. A GitHub-only backup contains attachment metadata; arrange a second copy of local original files or turn on object uploads as well.

The writer needs Contents read/write on this data repo and metadata read for visibility checks. Reader agents need Contents read or a read-only deploy key on the **data repo**. The source repo is publicly readable. Any authenticated GitHub CLI or venv paths must be available to the scheduled service.

## Private object storage (recommended)

1. Create a **dedicated private bucket per archive** in Cloudflare R2, AWS S3, or an S3-compatible service. Keep public bucket access off. Create credentials scoped to this bucket. The archiver reads, checks and writes objects. Give download-only agents separate read credentials. [R2 setup](https://developers.cloudflare.com/r2/get-started/s3/) · [R2 permissions](https://developers.cloudflare.com/r2/api/tokens/)
2. From the source checkout install the extra with `python -m pip install '.[s3]'` in the archiver's venv. Provide credentials via the ordinary boto3 credential chain, such as an AWS profile or service role. For R2 use your bucket-scoped access key, secret and endpoint. Configure the same environment for background jobs. Keep credentials outside source, archive, README and shell history.
3. Select the outputs independently. Set `capture.attachments = "both"` for local and bucket originals or `"object"` for bucket-only originals. Set `storage.snapshots = true` to upload archive JSON and a compressed snapshot. Either can run without GitHub.

```toml
[storage]
bucket = "your-private-backup-bucket"
endpoint = "https://YOUR-ACCOUNT-ID.r2.cloudflarestorage.com"
region = "auto"
snapshots = true
```

For AWS S3, omit `endpoint` and use the bucket region. For another provider, supply its S3 endpoint and region. Read-only agents need object reads plus listing if they browse. R2's bucket-scoped Object Read & Write and Object Read Only presets cover writer and reader roles respectively.

## Verify and recover a copy

Use a disposable private folder for the drill. Clone the private data repo and open its index. Recover an original using the manifest's `key` from local `OUTPUT/media/<key>` or from the bucket. Verify its length or SHA-256 against the manifest.

For a bucket-only backup, fetch `reader/current.json`, then `reader/manifests/<commit>.json`. In `files["archive.tar.gz"].key` find the bundle object key, download it and extract it in an empty folder. Originals are separate bucket objects at the keys in each group's `attachments.json`. The bundle restores the snapshot files; a Git clone also preserves commit ancestry. Keep the linked device session and private operator config backed up separately if you need to resume collection. To resume from a private Git clone, initialize a fresh private output with `wa-archive init-key`, clone your existing data repo into its empty `archive/` path on branch `main`, restore local media if needed, and run a full sync. Use a fresh bucket for a new, unrelated Git history.

A failed Git push leaves the local commit available for retry. A failed object snapshot leaves the preceding reader pointer in place. Fix access and rerun sync. Inspect `attachment_failures` separately; missing originals can coexist with a successful message backup.

Live and scheduled syncs keep verified originals under private `OUTPUT/attachment-cache` through upload failures, including in object-only mode. The next full sync retries the upload. Once the configured destinations verify, the archiver removes the cached bytes and keeps a small receipt outside Git.

If a failed manifest entry lists `expected_sha256` and `expected_bytes`, you can put the original at `OUTPUT/originals/<expected_sha256>` and run a full sync. When `capture.desktop_database` is set, the archiver also checks the Desktop file for the same group and message. Desktop URL previews stay in conversation history and are excluded from the attachment manifest.
