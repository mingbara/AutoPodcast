# Private publication operations

## Local journal

Use a trusted Linux account and synthetic workspaces while deployment is pending. Keep one private journal per publishing computer on a local filesystem with working locks and atomic rename. Keep it outside the inbox. Back up the entire journal together with the workspace before relocating either directory. The examples use a reserved destination and a synthetic owner.

```sh
mkdir -m 700 ./publication-private
uv run --locked --offline podcast-ai publication plan ./publication-private ./data/episode-01 https://library.invalid aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa summary --register
```

Use `--register` only for a confirmed new episode at that owner and destination. Omit it for a later plan. If a record goes missing, stop and reconcile with the remote catalog, then restore the journal. Never register again as a retry. Use the same absolute inbox path. Renaming an episode directory within that root preserves its identity. A second copy of a task, an unreadable workspace or more than 4096 root entries blocks planning. A separate import of identical audio has its own task and identity.

Choose `transcript`, `summary` or `both`. For a saved edit pass `--revision ID`. Review the entire output privately. The manifest binds owner, HTTPS origin, display labels, exact source and file versions, previous publication and expiry in Unix seconds. File sizes cover the exact saved JSON. The original JSON contains local identifiers, including an audio-derived episode identifier. A summary may include verbatim quotes, source hashes, segment identifiers and times even when the transcript is excluded. Only the owner can read published items. Retention is until withdrawal, subject to separately approved backup and deletion terms before deployment. Use `--hours` to set 1 to 168 hours from planning, default 24.

Replace EPISODE with the manifest episode ID and DIGEST with the exact reviewed digest. Run each command separately according to the intended action.

```sh
uv run --locked --offline podcast-ai publication status ./publication-private EPISODE
uv run --locked --offline podcast-ai publication approve ./publication-private EPISODE ./data/episode-01 --confirm DIGEST
uv run --locked --offline podcast-ai publication cancel ./publication-private EPISODE --confirm DIGEST
uv run --locked --offline podcast-ai publication withdraw ./publication-private EPISODE --confirm DIGEST
```

Approval queues a plan locally. Cancel stops an unsent plan. Withdrawal requires a published or potentially delivered episode and covers the entire remote episode including all summaries and their quotations. The remote copy may remain readable until confirmation. Keep pending withdrawals even after removing local files. Downloaded copies cannot be recalled.

Each private JSON file contains one destination and episode history, stable opaque revision IDs, checksums and the current action. A directory lock serializes changes. Replacement uses a flushed temporary file, atomic rename and directory sync. Ignore incomplete temporary files. On corruption, restore a known good backup and reconcile before resuming. Checksums detect accidental corruption. Protect the journal from other writers and keep it out of version control and logs.
