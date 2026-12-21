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

## Private service integration

See the [deployment and recovery guide](PRIVATE_DEPLOYMENT.md) for the service entry point, TLS configuration, grants and restore checks.

The isolated adapter uses PostgreSQL migration `0002_publications`, FastAPI and a private local directory as an immutable object store. It has no public bucket or file route. Use `make test-compose` and the [services gate](../README.md#postgresql-catalog-tests) with synthetic fixtures. Existing C1 rows survive upgrade. Downgrade refuses to discard publication receipts. Keep a matching catalog and object backup before migration.

The [service factory](../apps/backend/autopodcast/storage/api.py) takes a SQLAlchemy engine, a dedicated owner-only object directory, the exact HTTPS origin and expiring owner grants keyed by SHA-256 of high-entropy bearer tokens. Publisher and reader grants are separate. Configure each token for a single origin and role. Terminate TLS privately, disable request logging and prevent public access to the object directory. No provider, public route, managed credentials or TLS deployment ships with this test setup.

After separate deployment approval, an operator can submit one reviewed action with a destination-specific credential at the terminal. The example domain is reserved. Never enter a real token for the example.

```sh
uv run --locked --offline podcast-ai publication sync ./publication-private EPISODE https://library.invalid --workspace ./data/episode-01
```

Omit the workspace for a pending withdrawal or to reconcile a lost receipt. The operator must explicitly retry. A missing receipt permits up to three additional attempts while consent remains valid and source bytes match. Uncertain uploads are recorded before network I/O. Resolve withdrawals first, then unknown deliveries. Expired uncertain delivery requires reconciliation or explicit whole-episode withdrawal. A rejected first upload cancels the plan. Never use a fresh registration to bypass recovery. No provider jobs run during publication.

The writer checks owner, scope, limits, byte hashes and available evidence, verifies private objects, then commits the publication and summary projection together. Earlier published versions remain readable until whole-episode withdrawal. Summary-only and transcript-linked versions have distinct summary IDs. Summary-only evidence is verified locally and only structurally checked remotely. On withdrawal the service clears visibility, labels and projections and keeps a tombstone. Object reclamation is separate. Run `collect` only on the matching dedicated store after verifying backup retention and the catalog. Unreferenced objects from failed writes are also eligible. Never point cleanup at a shared bucket or restored partial database.

## Read-only library

Build with `npm --prefix apps/web run build:reader` using the pinned Node environment. Pass the resulting `dist/reader` directory to the service factory as `reader`. Only the login shell and its two assets are public. Open the service root on the approved private HTTPS origin and enter a short-lived reader token. The publisher credential cannot read the library. Tokens stay in page memory. Sign out on a shared device, close the page and revoke compromised grants at the service. Signing out clears the local view. Existing copies and already loaded text cannot be recalled.

Search title or show and page through 20 episodes at a time. Choose a published version by date and ID. The latest version opens first. Select a citation time to focus its exact transcript segment. Summary-only publications have no transcript links. The reader never plays audio or sends processing commands. Missing files, changed hashes or inconsistent projections block reading. Withdrawal takes effect on subsequent service reads.

Reader GET routes use the same origin and require the reader role. Disable access and proxy query logging because searches can be private. The list uses an opaque episode UUID cursor and version history uses a descending publication position. The read API returns a private projection with no object addresses. Production authentication, grant distribution and browser session policies still require operator review.
