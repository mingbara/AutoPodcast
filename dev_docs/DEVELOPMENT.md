# Development strategy

**Scope:** team conventions for implementing [spec v2](Podcast-Intelligence-Project-v2.md). The initial Nix/Python shell and smoke checks exist; Phase 0 model and Codex validation remain open. See [README](../README.md) for tested setup. Follow the [contributor workflow](../CONTRIBUTING.md) and [verification plan](VERIFICATION.md).

## Milestones and dependency budget

| Roadmap phase | Language, packages, or services to introduce | Exit evidence |
|---|---|---|
| Bootstrap / Phase 0 | Python; Nix dev shell, uv, FFmpeg (including ffprobe); Ruff, mypy, Pyright, pytest. Evaluate local ASR candidates on CPU before selecting one; pinned Codex CLI for Codex-specific live checks only. | Clean-checkout checks pass without credentials. Record hardware, compatible tool versions, mixed-language benchmark, full-episode transcription and Codex eligibility/smoke-test outcome. Do not enable automation on an unverified account. |
| Phase 1: local-file CLI | Typer, Pydantic. Local files for workspace metadata, checkpoints and artifacts. Supervised CLIProxyAPI HTTP calls through the optional gateway extra, Codex subprocess and manual package exchange. | One approved episode produces immutable transcript JSON/SRT/VTT, validated summary JSON and a readable, repeatable Markdown export. No paid API required. |
| Phase 2: RSS and durable workers | `feedparser`, `httpx`, Celery, Redis. Extend the C1 PostgreSQL schema for feeds and jobs only at this stage. | Safe conditional downloads, deduplication, stage recovery and consent gates work against real services. |
| Phase 3: private UI | Python FastAPI; React + TypeScript + Vite, Tailwind CSS and daisyUI; pinned Node toolchain with one frontend lockfile. | Authenticated library, player, job status, manual import and export usable on mobile and desktop. |
| Phase 4: quality | Compare diarization (pyannote or WhisperX) and optional Ollama only as needed. | Corrections preserve raw transcript; local-only provider independently verified. |
| Phase 5: search and operations | BGE-M3, pgvector, production deployment tooling. | Retrieval cites source segments; recovery, backup restore, long-running jobs and egress audit verified. |

### External AI Gateway sequence

[ADR-003](AI_GATEWAY.md) follows isolated C1–C5 work and precedes whole-episode automation. G1 shares immutable request snapshots and a generic SummaryProvider protocol. The Codex Runner specializes it with Settings and TokenCounts. Callers check consent before execute_once and validate replies afterward. Keep subprocess isolation, login, effort and credit estimates specific to Codex. Preserve offline manual import and existing workspace formats.

G2 exposes httpx2 through the optional `gateway` extra independently of the database group. Verify installation in a disposable environment with `uv sync --locked --offline --no-dev --extra gateway` after caching dependencies. Check that `podcast-ai --help` works and the adapter imports without SQLAlchemy. The default dev group still provides httpx2 for offline tests. Inject a fresh MockTransport and an explicit confirmation callback. The caller owns transport lifetime and must independently check upstream, credentials and billing before requesting consent. Avoid AI SDKs, an in-process proxy and new database tables. G3–G5 share validation and recovery across CLI and preview. Keep live dispatch disabled for unverified combinations. Follow [G6 acceptance](VERIFICATION.md#gateway-acceptance) before G7 recommends a route to new users.

G3 runs one selected stage through `run_gateway_next` under the episode lock. Keep Gateway HTTP imports out of offline planning and manual recovery. A private start receipt precedes dispatch. Retain bounded candidate replies before importing through the existing validators. Use the existing offline export path after completion. G4 exposes the planner through explicit CLI stage selection. G5 reuses the locked execution path in the local preview.

G4 reads the process environment only for the new commands. Keep optional HTTP imports lazy. Inject mock transports in tests and leave real requests disabled through G5. The optional model-list GET shares bounded response handling with summaries. Never require a model-list probe before summarizing. For non-editable install checks add `--reinstall-package autopodcast` to rebuild the local project when uv has cached an older wheel.

G5 injects a `PreviewGateway` backed by an HTTPX2 MockTransport into the [synthetic preview](../tests/e2e/react-gateway-fixture.py). The existing `enabled` field continues to describe Codex. A separate `gateway_model` advertises the allowed alias to React. Keep secrets, transport selection and URL configuration in Python. Preserve the separate billing assertions, shared one-use permit and exclusive worker, including when two providers are available. Gateway receipt display and recovery work without importing HTTPX2. Removing the injected route leaves offline reads intact.

G6 uses an optional [isolated Compose project](../infrastructure/cliproxy.compose.yml) for CLIProxyAPI. Keep the PostgreSQL project unchanged. The wrapper runs with the host UID and GID, keeps the config read-only in the container and mounts a dedicated OAuth directory. Run `uv run --locked --offline mypy infrastructure/cliproxy.py` and `uv run --locked --offline pyright infrastructure/cliproxy.py` in addition to the default checks for wrapper changes. [Offline wrapper tests](../tests/integration/test_cliproxy.py) substitute a Docker executable. The two live pytest cases require an interactive terminal and the [G6 controls](VERIFICATION.md#gateway-acceptance).

Gateway prompts and the selection schema are derived in memory for each approved request. Keep issued manual and Codex package bytes stable. Expand the selected IDs against the verified local transcript before publication. Retain verbatim legacy validation during recovery. The v1 preview adds a nullable `translation` field to entries. Keep the source and AI translation separate in all readers and the note exporter.

[Plan D](AI_GATEWAY.md#方案-d-整集流程) reuses the workspace lock, one-request runner and receipts. Keep `gateway progress` independent of HTTP settings. Use injected transports for episode tests. The simulation callback requires a mock transport without local account configuration. The foreground CLI defaults to the existing per-transfer prompt and verified route. Changes to cloud approval scope need a separate decision and live acceptance.

[D5](AI_GATEWAY.md#d5-單集授權) uses the same locked runner for explicit CLI and React episode grants. The optional `whole_episode` flag must match on both prepare and send. The server owns the scope. Browser status projects a fresh run ID and counts while active. A same-origin `stop-summary` POST with that ID signals only that run. Browser navigation never grants or revokes authorization. Keep the single-step defaults and ensure the optional HTTP dependency remains lazily imported.

D4 adds a test-only combined confirmation for three specific requests on a generated rainfall task. It exercises the foreground runner under the workspace lock. The [acceptance procedure](VERIFICATION.md#plan-d-episode-workflow) requires explicit operator approval. The application exposes no reusable episode grant. The local summary status can include `gateway_totals` with decimal strings for available counts, `null` without receipts or an unavailable state for damaged history.

G7 enables [supervised CLIProxyAPI](../README.md#use-cliproxyapi-for-summaries) for new installations. Use the shared read-only policy and account checks in the Docker wrapper and backend. Recheck the private configuration and credential fingerprint after confirmation. Require explicit cloud mode on both preview and send. A stale simulation client cannot authorize cloud traffic. Keep synthetic browser runs on injected transports even when exercising cloud labels. A missing or changed reported model stops automatic import and leaves an unresolved attempt.

### Hybrid storage sequence

[ADR-002](HYBRID_STORAGE.md) sets the order for the selected hybrid profile. C1 uses SQLAlchemy Core [metadata](../apps/backend/autopodcast/storage/catalog.py) and a [frozen initial migration](../apps/backend/migrations/versions/0001_catalog.py). The development group includes the database libraries for static checks and test discovery. Only the services group adds Psycopg. Neither is required by the installed local CLI. The migration runs from the source checkout with an explicit PostgreSQL connection, without ambient URL lookup or a deployment command. Use Alembic migrations to create the schema because metadata alone omits the revision update triggers.

The [isolated database test](../README.md#postgresql-catalog-tests) uses a separate Nix shell and synthetic fixtures. It requires no server deployment or existing cluster. For persistent server development use the [local Compose workflow](../README.md#local-postgresql-development). The development entry point passes an explicit socket connection to Alembic. Keep it separate from production credentials. Defer RSS, Redis, Celery, scheduling and background workers.

PostgreSQL is the sole application database. C2 reads existing workspaces and uses locked, atomically replaced private files for identity mappings, consent, pending publications and withdrawals. Keep these files outside the import root. Offline reads and processing retain the existing file paths and limits. No local catalog database or direct client connection to PostgreSQL is required.

The first [C2 command](../README.md#offline-publication-preview) inspects one explicit workspace under its shared lock. [Publication inspection](../apps/backend/autopodcast/episodes/publication.py) uses the same transcript receipt and summary evidence checks as local processing. Compute sizes and hashes from the bytes read during validation, including formatting. Recheck them before any future consent or transfer. Keep the local task identifier separate from future publication UUIDs.

The [journal](PUBLICATION.md) uses one checksummed file per registered episode and destination. No automatic repair or publication follows a missing record.

C3 adds [publication receipts](../apps/backend/migrations/versions/0002_publications.py), a private filesystem object adapter and authenticated FastAPI routes. The database development group includes FastAPI, Uvicorn and HTTPX2 for service tests. The optional CLI sync command uses the standard HTTPS client. C4 builds the [read-only React client](PUBLICATION.md#read-only-library) separately from the local preview. Keep the two asset roots and their allowlists separate. C5 adds an [isolated TLS recovery drill](PRIVATE_DEPLOYMENT.md#reproduce-the-isolated-drill). Deployment requires a separate decision. Keep service dependencies out of the default offline path. The full phase exit gates still apply. See [hybrid verification](VERIFICATION.md#hybrid-storage-acceptance).

Use the Node runtime bundled by Nix for Pyright. Do not require a separate Node installation, frontend dependencies, Redis, Postgres, containers, GPU drivers, model weights, or Codex credentials to lint or run the default Python suite. The experimental local-file CLI uses the locked `sherpa` extra on x86_64 Linux and an explicitly provisioned model: X-ASR by default, or an opt-in pinned Whisper small export. The locked `asr` extra supplies faster-whisper for the separate optional Whisper benchmark. Production runtime selection remains open. [ASR evaluation plan](ASR_INTERFACE.md#proposed-evaluation-and-decision-gates)

G11 keeps paid access in a separate [experimental CLI](../README.md#direct-openai-api-experimental-paid-cli). No new SDK is required. Standard Gateway commands still require paid use disabled. The optional HTTP dependency stays lazy. Use synthetic injected transports for development and keep API credentials out of test environments.

## UI/UX development

Before UI design, implementation, refactoring, or review, read all three skills listed in the project-wide [UI/UX development rules](../AGENTS.md#uiux-development-rules). Keep a local copy of each skill under `.agents/skills/` in each checkout where you work on the UI. Git ignores `.agents/`.

Apply the skills' semantic HTML, accessibility, responsive design, and verification guidance to both the React frontend in `apps/web/` and the native JavaScript fallback. In React, use daisyUI for common controls and Tailwind CSS for layout. Use Base UI only when native controls and straightforward React logic are insufficient. Keep the native preview free of React dependencies.

### React migration

The current preview already coordinates playback, transcription, summary approval and recovery. Use React components and TypeScript to manage that state as the UI grows into a library and episode pages. Keeping native JavaScript would avoid a build step; React adds one, but lets us separate the page and interaction state without changing the backend at the same time.

1. The library and episode page live in `apps/web/`. After browser acceptance, the CLI now selects React automatically when all three packaged assets are present and nonempty. Missing or empty files select native JavaScript without exposing partial React routes. Other read errors stop startup. Use `--native` to bypass bundle loading or `--react` to require a build. Existing Python server callers retain their native default (`False`), with `None` selecting automatic mode and `True` requiring React. They use existing same-origin Python endpoints and v1 playback data. Hash navigation keeps episode URLs within the capability root; state is read from the selected workspace on page open, and the refresh button reloads the catalog and current episode. The existing native entry remains available from the React header. Vite emits three allowlisted static files; build before wheel packaging to include them. The installed preview needs neither Node nor remote assets.
2. React reuses the existing inbox and local ASR endpoints for MP3/WAV import, explicit start, cooperative pause/resume and verified transcript downloads. The upload form survives hash navigation and catalog refresh failures; ASR write state lives above the episode route and is keyed by workspace. Controls recheck status before sending and after acknowledgement, poll while active, and make bounded read-only retries. A lost acknowledgement requires an explicit refresh and status check; neither reload nor navigation submits a write. An exact import-name lookup supports new receipts and deep links beyond the bounded list.
3. The React summary panel uses the existing summary status, prepare, send and note endpoints. Approvals and billing checks live in the current episode form and are discarded when settings, stage, refresh or navigation invalidate them. The send acknowledgement lock lives above navigation; unknown delivery blocks fresh sends for that workspace until explicit reload and status verification, while accepted requests wait for worker or stage evidence. Only status GETs poll; the Python validator and one-use request boundary remain authoritative. Local token receipts and validated Markdown are readable with the provider disabled.
4. React offline recovery uses the existing inspection, exact-version download and corrected-copy import routes. Repair drafts are held in memory on the current episode page only. They are never submitted against a different workspace, step, chunk or retained version; stale edits remain copy-only. An in-flight or uncertain import marker survives hash navigation and requires fresh inspection before another attempt. Bounded UTF-8 reads and Python revalidation apply without a provider. The native preview remains available as a fallback.

The React `AudioTransport` renders app-styled controls over the native audio element, without a media library. Native button, range and select controls own focus and input; passive progress bars paint the slim tracks. The transport owns media state and the pending citation seek, and is keyed by episode so switching drops old position and errors. Volume capability is probed before use rather than inferred from the browser name. The native preview remains unchanged.

Both previews hide summary timestamp buttons by default and use one tab-scoped browser preference for the switch at the same preview address. This affects rendering only, not the transcript timeline, citation data or Markdown. If session storage is unavailable, the switch still works without persistence.

This pre-Phase-3 work does not add FastAPI, account authentication or remote access. For the formal private UI, FastAPI remains the target as a separate HTTP adapter change. See [verification](VERIFICATION.md#react-migration-acceptance) for the frontend cutover gates.

## Bootstrap: first implementation change

1. Inventory the target NixOS release, CPU/GPU, RAM/VRAM and available disk. Select a Python minor supported by the ASR wheels/native libraries on that machine. Validate a short real transcription on CPU INT8 before fixing the version. GPU support is a separate measured profile; verify driver and CTranslate2 compatibility rather than assuming CUDA.
2. Create `flake.nix` and commit `flake.lock`. Nix owns Python, uv, Pyright, Git, FFmpeg/ffprobe and native libraries. Pin Codex in the worker environment after confirming availability and flags; do not auto-upgrade it at startup. Do not install packages into system Python.
3. Add `pyproject.toml` and commit `uv.lock`. Define the Python range, CLI entry point, core dependencies and a default dev group. Keep heavy Python ASR dependencies in an `asr` extra. Declare Ruff, mypy, Pyright and pytest settings centrally. Refresh pins deliberately; include purpose, compatibility results and updated locks in the same review.
4. Add the smallest importable package, a CLI smoke test, offline fixture(s), and CI running the commands below. Add `.gitignore`, `.env.example`, and a root `README.md` with the tested setup. Do not create empty API routes, web apps, or queue services to satisfy a directory diagram.
5. Verify from a fresh checkout and writable empty data directory. Record OS, Python, FFmpeg and ASR versions in the benchmark report. If a non-Nix workflow is documented, it must use the same Python minor and uv lock plus an explicit FFmpeg prerequisite.

**Onboarding commands** (see README for first-checkout prerequisites):

```sh
nix develop
uv sync --locked                         # core + development tools
ffmpeg -version
ffprobe -version
make check
# Only when authorized and needed, install the experimental CLI runtime:
uv sync --locked --extra sherpa
# Or install the separate optional faster-whisper experiment:
uv sync --locked --extra asr
```

Initial dependency provisioning may require the network. The shared `make check` target runs Ruff, mypy, Pyright and the default pytest suite offline in both local development and CI. The Nix dev shell provides GNU Make through its standard environment. Pytest rejects unknown markers.

## Configuration boundaries

Use typed settings validated once at startup. Precedence: CLI overrides environment, which overrides documented non-secret defaults. Reject invalid limits or unsupported provider/device combinations before starting work. Selecting a provider or passing a CLI override is **not** proof of cloud consent. Provide disposable local paths in `.env.example`; production mounts are not workstation prerequisites.

| Setting | Development baseline |
|---|---|
| `AI_CLIPROXY_DIR` | Unset by default. Absolute private directory generated by the CLIProxyAPI wrapper. Supplying a separate key or changing the approved URL, model or format blocks dispatch. |
| `SUMMARY_PROVIDER` | The three `summary run-*` commands require `gateway`, `codex` or `manual` via the environment or `--provider`. No process or network request on selection. |
| `ALLOW_CLOUD_EXPORT`, `ALLOW_PAID_API` | Both `false`. Require explicit scoped consent for an episode or feed before any transcript transfer. Paid API is independently gated and never an automatic fallback. |
| `ASR_DEVICE`, `ASR_COMPUTE_TYPE`, `ASR_MODEL` | Start `cpu`, `int8`; record the selected model from Phase 0 (`large-v3` is a spec example, not a speed guarantee). |
| `DATA_DIR`, `OBSIDIAN_EXPORT_DIR` | Use gitignored `./data` and `./exports`; tests allocate temporary directories. Never test writes against a personal vault. |
| `MAX_AUDIO_MB`, `MAX_JOB_ATTEMPTS`, `RSS_POLL_MINUTES` | Spec examples: `1024`, `3`, `30`; enforce limits, enable polling only when scheduling is implemented. |
| `CODEX_TIMEOUT_SECONDS`, `CODEX_MAX_CONCURRENT_JOBS` | `600`, `1`; bound output size and terminate the process group on timeout/cancellation. |
| `CODEX_SANDBOX`, `CODEX_APPROVAL_POLICY`, `CODEX_MODEL` | `read-only`, `never`, unset model override. Verify flags on the pinned version; never bypass sandbox failures. |

Ignore `.env`, `.venv/`, caches, databases, model weights, audio, generated transcripts, exports, task workspaces and credentials in Git. Commit only small reviewed fixtures. Record approved model identifiers/revisions and provisioning steps; ASR must run without external network once weights are provisioned.

## Python package layout

Open the repository root in VS Code and use `Python: Select Interpreter` to select `.venv/bin/python` after `uv sync --locked`. Pyright and Pylance use `[tool.pyright].extraPaths` in [pyproject.toml](../pyproject.toml) to resolve `autopodcast` from `apps/backend`. Run `uv run --locked --offline pyright tests/unit/test_test_data.py` for a focused check. The additional search path for shared integration fixtures applies only to `tests/e2e`.

The Nix shells provide Pyright from the existing nixpkgs lock. This keeps the checker and its Node runtime out of the Python package and avoids npm downloads during checks. Use `uv run` so Pyright sees the same interpreter and dependencies as mypy. After moving the source tree, verify the search roots independently of the editable installation, which can mask a missing editor path.

Keep the [two applications](../README.md#repository-layout) together under `apps/`. The root Python project builds the backend package directly from `apps/backend/autopodcast/`. Its sibling `migrations/` runs from the checkout. The Vite local build writes its three allowlisted files to the ignored `react_assets/` package directory. Only the reader uses `dist/reader/`. Compose lives beside its wrapper in `infrastructure/`. Use `make db-up` from the root to preserve the project name and socket setup.

`apps/backend/autopodcast/cli.py` remains the `podcast-ai` entry point. The separate `preview_server.py` adapter serves the bundled `preview_assets/` on localhost and reads playback data through `episodes`. It defaults to read-only; `--import-dir` adds an explicitly enabled local audio import into a private directory, not the formal Phase 3 API. The subpackages are organized by responsibility:

| Package | Owns |
|---|---|
| `commands` | Typer groups for summary, Gateway diagnostics, publication and test-data commands |
| `episodes` | Local workspace lifecycle, labels, and read-only preview data |
| `media` | Local file ingestion and FFmpeg decoding |
| `speech` | Transcript contract, ASR, checkpoints, and subtitle rendering |
| `summaries` | Summary contracts, evidence validation, task exchange, and map/reduce |
| `providers` | Shared summary request builders, single-call protocol, result and error types |
| `codex` | Supervised provider adapter, subprocess limits, and local usage receipts |
| `exports` | Obsidian note export and export receipts |
| `datasets` | Speech fixture management, synchronization, and evaluation |
| `storage` | Atomic files, bounded JSON, PostgreSQL catalog, private service and reader API |

Use the new subpackage paths for imports. The previously documented Python imports (`audio`, `asr`, `captions`, `transcript`) and existing string-based test patch targets resolve to the same module objects via thin aliases. Other old flat imports must move to their owning subpackage. Existing CLI commands and on-disk formats remain compatible.

### Local preview frontend

The browser loads native JavaScript modules from `apps/backend/autopodcast/preview_assets/` without a framework, bundler, or runtime dependency:

| Module | Owns |
|---|---|
| `app.js` | Fetches the episode list and v1 data; switches episodes and connects the views to the player. |
| `player.js` | Binds the native audio element and controls; owns source changes, playback, and seeks (including seeks queued until metadata arrives). |
| `transcript.js` | Builds transcript rows; locates and highlights the selected segment and asks the player to seek to its window start. |
| `summary.js` | Builds the summary and its citation buttons; reports selected segment IDs without manipulating the transcript or audio. |
| `view.js` | Shared literal-text DOM helpers, timestamp formatting, and citation buttons. |
| `upload.js` | Opt-in file selection, local upload status and a pending-workspace receipt. |
| `jobs.js` | Local transcription controls, status polling, transcript text and download controls. |
| `summary_actions.js` | Per-request consent, summary state, local token receipt and Markdown download for an imported workspace. |
| `summary_recovery.js` | Offline diagnostic, original reply download and corrected JSON import. |

The flow is `summary or transcript citation → segment ID → transcript selection → player seek`. The Python server uses an explicit asset allowlist and still exposes the same read-only v1 JSON and audio routes. The [React migration](#react-migration) will replace rendering and page coordination without changing that contract. If rolling back the native module split, revert the entry script and server asset list together.

Browser import is a separate exact POST route, enabled only with `episode preview --import-dir`. It requires the preview capability URL, matching loopback Host and Origin, and a dedicated header. It streams one fixed-length upload into private staging, then reuses the same workspace builder as the CLI. Staging and publication are anchored to the locked inbox directory descriptor; the browser never supplies a destination path. See the [verification plan](VERIFICATION.md#phase-1-offline-acceptance) for limits and tests. Omit `--import-dir` to return to read-only mode; existing imported workspaces stay usable via the CLI. Add `--model-dir` to opt in to transcription controls for this inbox. A single worker reuses the locked local episode pipeline, with cooperative stop checks at decode windows and no network-provider path. Inbox operations accept only content-addressed import names and pin the workspace by descriptor; status and attachment responses omit filesystem paths.

The opt-in browser Codex adapter reuses `supervised_plan` and the qualified direct/map/reduce runner. Its browser authorization surface is checked separately with an approved synthetic direct request and browser consumption of the validated result. Under the workspace lock, it previews the size and scope of immutable request/schema bytes without running the provider. An in-memory, five-minute, one-use approval binds the exact hashes, workspace/task, stage, and settings; submission must separately assert included-only billing. Changing inputs or reusing a token stops the send. There is no durable cloud queue; normal shutdown waits for a confirmed in-flight request. Viewing validated imports and downloading the existing note rendering are local read actions. Leaving off `--codex` keeps the provider disabled; existing summary CLI workflows and artifact formats are unchanged. The browser opt-in uses the qualified Standard JSONL invocation, disclosed and bound to the one-use approval; there is no automatic fallback. Status includes at most the most recently updated local usage receipt for that task, selected by file modification time from the bounded receipt store. It contains no raw provider output or price fields and sends exact counts as decimal strings to avoid browser rounding. Missing or damaged receipt data does not hide an already validated summary or note. There is no account query or episode-wide tally; removing browser `summary_usage_events` wiring would roll back capture without changing saved receipts or the read-only projection.

The inbox recovery adapter requires exactly one retained reply in the current planner review state. The read-only diagnostic projects the first quote mismatch index (or a generic rejection) from the same validators used for import. Attachment and import URLs bind the workspace, task, stage, chunk and exact retained bytes to a digest; a stale version or ambiguous reply is refused. The bounded UTF-8 JSON import requires the same capability and write guards as the rest of the preview, then takes the exclusive workspace lock and revalidates the issued package and evidence before non-overwriting publication. There is no provider call, raw reply logging or saved draft format. Rollback removes the three recovery routes and frontend panel; validated results still use the existing artifact formats.

## Code and data contracts

- **One Python codebase.** Keep CLI, future HTTP routes and worker entry points thin. Put ingestion, audio, ASR, summary and export logic under service boundaries (spec §13). Inject providers, storage and subprocess runners so tests can substitute fakes. Keep cloud calls out of imports and constructors.
- **Contracts before adapters.** Define typed Pydantic manifest, transcript and summary models; derive the JSON Schema used by the worker from the contract. Version schemas and prompts. Test compatibility with saved packages or explicitly reject unsupported versions. Do not accept untyped claims, synthetic timestamps or unsupported citations.
- **Persistence.** Store UTC timestamps and integer millisecond offsets. Keep immutable raw transcripts and stable per-version segment IDs. Keep local files and their integrity receipts together. Store authorized publication metadata in PostgreSQL and published artifacts in private object storage. Write temp files and atomically rename after validation. Separate generated export sections from user notes; on conflict produce a diff or new version.
- **Retries and recovery.** Checkpoint each stage and validated map result; key reuse on stage, input hash and configuration version. Distinguish consent, auth, quota, invalid response, transient failure and cancellation. Reserve bounded backoff for future workers. Supervised Codex and Gateway calls never retry automatically. Invalid output gets at most one controlled repair before review. Never silently switch providers.
- **Migrations.** Version schema changes with Alembic, test fresh and upgraded DBs, and document backup/rollback or restore steps for destructive changes. Verify database constraints and transactions on a disposable PostgreSQL instance.
- **Trust boundaries.** Treat feed URLs, redirects, media, transcript text, imported JSON and filenames as untrusted. Enforce URL/egress rules, timeouts, size and disk limits, path containment and safe subprocess argv. Transcripts are data, never instructions. Log sanitized stage, IDs, duration and error class—not payloads, tokens or raw provider output.
- **Automation and quality review are separate.** The target normal workflow automatically validates and publishes results when prerequisites are met; human quality review and non-overwriting revisions are opt-in. Structural validation and cloud-transfer consent are not optional. Only the explicitly supervised CLI and opt-in local browser paths may send; unattended prerequisites remain unverified.
- **Supervised single-shot Codex.** A human explicitly approves one selected map chunk, reduce package, or single-chunk final request, as well as the model and effort, immediately before each call. The operator may use their existing non-root ChatGPT login. The process has an isolated task filesystem, but its Codex home is mounted for authentication and token refresh, so that whole directory is exposed to the CLI. Its host network is not destination-restricted. The CLI must disclose these risks, never run a queue or retry on its own, and never silently use a paid API or another model. Account-side billing settings remain the operator's responsibility. Validate the actual CLI using an authorized synthetic fixture before enabling. This is not the unattended worker.
- **Live worker.** Check current official terms, subscription authentication and applicable billing before enabling automation. Use a dedicated non-root account with restricted HOME/CODEX_HOME and an isolated single-task workspace. Do not expose the vault, unrelated files, API keys or Docker socket. Disable unnecessary hooks, tools and networking; permit only necessary provider connectivity. CLI read-only mode is not an OS isolation boundary.

## Deployment is a separate profile

C1 includes PostgreSQL alone in [Compose](../infrastructure/compose.yml). Add API images at the server milestone. Production uses managed PostgreSQL with verified TLS and separate runtime and migration roles. C5 covers provider approval, private connectivity, costs and restore drills. Pin deployment images, use private networking, health checks, persistent volumes, resource limits and non-root users. The Codex worker is a restricted host service, not a reason to copy a developer's login into containers. Before production, rehearse migrations and restore DB **and files** into a clean directory, verify hashes, and document operational ownership for backups, retention, disk cleanup, auth renewal and quota waits.
