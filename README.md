# AutoPodcast

A local-first podcast intelligence system. An experimental Linux CLI can ingest and transcribe a local audio file with provisioned X-ASR (default) or Whisper small, prepare a local manual summary package, validate a returned summary and export an Obsidian-compatible note. It can also write SRT or WebVTT from an existing transcript. The target workflow runs automatically after authorization, with optional human quality review. Today cloud summarization is still supervised. See [project status](dev_docs/PROJECT_STATUS.md), the [product specification](dev_docs/Podcast-Intelligence-Project-v2.md) and the [development strategy](dev_docs/DEVELOPMENT.md).

**Recommended cloud summaries for new installations.** Use [supervised CLIProxyAPI](#use-cliproxyapi-for-summaries) with the verified local Docker route, Codex gpt-6-luna and JSON Schema. Existing Codex CLI and manual workflows keep their settings. Cloud transfer stays off by default.

[Hybrid storage plan (ADR-002)](dev_docs/HYBRID_STORAGE.md) describes the storage architecture. PostgreSQL is the only application database in the plan. Use [Docker Compose](#local-postgresql-development) for persistent development and a disposable cluster for tests. Production will use managed PostgreSQL. Offline browsing and processing will continue to use local workspace files. Only explicitly published items will appear in the remote library. RSS and background workers remain deferred. Local processing will continue to work without a database server. The [read-only React library](dev_docs/PUBLICATION.md#read-only-library) supports search, version selection and citations. The [private publication service](dev_docs/PUBLICATION.md#private-service-integration) runs with isolated test storage. The [deployment and recovery guide](dev_docs/PRIVATE_DEPLOYMENT.md) describes the isolated restore drill and remaining production gates. No hosted deployment has been approved. Codex approval does not authorize storage uploads.

## Select a summary provider

| Workflow | Entry point | Consent and billing |
|---|---|---|
| [CLIProxyAPI](#use-cliproxyapi-for-summaries) | React Gateway or `gateway run-episode` | Verify included usage. Approve each step or opt into one episode run. |
| [Codex CLI](#run-the-next-supervised-summary-step) | Supervised CLI or React Codex | Confirm each step and included usage. |
| [Manual exchange](#local-manual-summaries) | `summary run-*` with `--provider manual` | Creates files locally. You control any subsequent transfer. |
| [Direct OpenAI](#direct-openai-api-experimental-paid-cli) | `gateway run-openai` | Preview only. Paid qualification is separate. |

For a prepared single-chunk workspace, create a private package locally with the first command. For longer episodes use `run-map` once per pending chunk, import each reply, then use `run-reduce`. The planner refuses a mismatched stage.

```sh
podcast-ai summary run-direct --workspace ./data/example --provider manual
podcast-ai summary run-map --help
podcast-ai summary run-reduce --help
```

Pass `--provider` or export `SUMMARY_PROVIDER` for these three commands. Codex requires explicit `--model`, `--effort`, `--included-only` and interactive approval. Codex reduce also requires `--export-dir`. Existing commands keep their behavior.

See [CLIProxyAPI setup](#local-cliproxyapi) for device login and [Gateway settings](.env.example) for backend environment variables. The CLI never loads a local dotenv file.

### Try the offline Gateway preview

After the usual development setup and React build, start a fresh synthetic inbox from the project root. The fixture uses generated transcripts, a fake Codex runner and an in-memory Gateway. No credentials are needed.

```sh
npm --prefix apps/web run build
uv run --locked --offline python tests/e2e/react-gateway-fixture.py "$(mktemp -d)/demo"
```

Open the printed private URL. Choose **分段測試** and select **Gateway（離線模擬）** under **摘要服務**. Select the allowed model and preview the request. Check the destination, data scope and billing statement before confirming. Each map and the final reduce require a new confirmation. **單集修正** intentionally returns a mismatched quote for offline recovery. Stop the fixture with Ctrl+C. Normal `episode preview` startup keeps simulated sends disabled and can still display saved Gateway receipts.

### Local CLIProxyAPI

This optional Linux development service uses its own [Compose project](infrastructure/cliproxy.compose.yml) and the [upstream CLIProxyAPI image](https://github.com/router-for-me/CLIProxyAPI/blob/main/docker-compose.yml) pinned by digest. It publishes only `127.0.0.1:8317`. After the normal Python development setup, run the following from the checkout with access to the default Docker daemon.

```sh
.venv/bin/python infrastructure/cliproxy.py up
.venv/bin/python infrastructure/cliproxy.py check
```

To authorize this container to access your Codex account, start a device login in your own private terminal. Skip this step if already signed in.

```sh
.venv/bin/python infrastructure/cliproxy.py login
```

Keep that command running while you open the displayed OpenAI URL and enter its fresh code. Wait for completion, then repeat `check`. Never send the code or credentials to anyone. The check expects 401 for missing and invalid client keys and 200 for the generated key. A nonempty model list confirms discovery only. No inference occurs during the check.

The [wrapper](infrastructure/cliproxy.py) stores the random client key and dedicated OAuth state under the ignored `.cliproxyapi/` directory. Keep these files private and unchanged. Use `.venv/bin/python infrastructure/cliproxy.py down` to stop the service. This retains the account files. Revoke account authorization separately to withdraw access. See [G6 acceptance](dev_docs/VERIFICATION.md#gateway-acceptance) before testing inference.

### Use CLIProxyAPI for summaries

**Multilingual quotes.** The browser requests Traditional Chinese summaries even when the recording is in English. Gateway Direct, Map and Reduce select whole segments. AutoPodcast copies each selected segment from the verified local transcript and displays any translation separately under **AI 翻譯** in the previews, reader and Markdown note. When Reduce selects the same complete segment, a unique validated Map translation is reused. Translation accuracy and relevance still need human judgment. Publishing a summary alone can now disclose the full text of selected segments. Check it before sharing.

For an English source saying `Rain starts at noon.`, a Gateway reply can include `"quotes": [{"segment_ids":["segment-1"],"translation":"中午開始下雨。"}]`. Use `null` for no translation. The local result adds `"quote":"Rain starts at noon."`. No extra translation request is sent. Restart an existing preview server to pick up the new request format. Existing validated results are reused.

From the project root in the development shell, complete [local setup](#local-cliproxyapi) and confirm the pinned v8.1.31 service is running. Use a trusted machine. Verify the [upstream controls](dev_docs/PRIVATE_DEPLOYMENT.md#external-ai-gateway), account, data policy and included usage before sending. The [synthetic results](dev_docs/VERIFICATION.md#cliproxyapi-synthetic-results) apply only to the tested account and time windows.

Run these commands in a fresh shell without other AI settings. The backend reads the generated client key from the private directory. Leave `AI_API_KEY` unset. The local defaults are `http://127.0.0.1:8317/v1`, `gpt-6-luna` and `json_schema`. Conflicting overrides stop the command.

```sh
uv sync --locked --inexact --extra gateway
export AI_CLIPROXY_DIR="$PWD/.cliproxyapi"
.venv/bin/podcast-ai gateway status
.venv/bin/podcast-ai gateway models
```

`status` only reads local configuration. `models` and `test` each make one authenticated model-list GET. These checks cannot verify the running image, actual upstream identity, retention or billing. Only proceed if those are known and the operator has rights to share the material.

For a prepared episode, run `.venv/bin/podcast-ai gateway progress --workspace "$WORKSPACE"` with `WORKSPACE` set to its directory. This offline JSON report needs no Gateway settings. It revalidates maps, shows the next step and estimates remaining requests including Reduce. A review step has no estimate. Token sums cover recorded Gateway receipts only. Missing counts and cost stay `null`, and unreadable history makes `gateway_usage` null.

The React Gateway panel and offline progress report show a **full-episode estimate** from the transcript time span. The request count assumes a fresh start. On resume, use the separate remaining count. The [Luna reference price](https://developers.openai.com/api/docs/models/gpt-6-luna) uses standard uncached API rates. It says nothing about your subscription balance or actual charges. Recorded duration sums request times only.

For React, use Node 24.20.0 and npm 11.19.0 to build the current bundle and open the printed private URL. Use an existing private imports directory or create one for new imports. Add `--model-dir` with a provisioned X-ASR directory and the `sherpa` extra to transcribe new imports.

```sh
npm --prefix apps/web ci --ignore-scripts --no-audit --no-fund
npm --prefix apps/web run build
mkdir -p -m 700 ./data/imports
ALLOW_CLOUD_EXPORT=true .venv/bin/podcast-ai episode preview --gateway --import-dir ./data/imports --port 0
```

Open a transcribed import and select the model under **摘要與筆記**. Preview the request, check the destination and scope, then confirm once. By default each map and the final reduce require separate approvals. Add `--codex` only to offer the existing Codex CLI alongside Gateway. The native preview cannot enable Gateway. Opening the page never sends a transcript.

To finish a prepared episode in one foreground session, set `WORKSPACE` to its directory and keep the terminal open. The command shows progress, picks Direct or the remaining Maps and Reduce, and asks before **each** cloud transfer by default.

```sh
export WORKSPACE="$PWD/data/imports/your-workspace"
.venv/bin/podcast-ai gateway progress --workspace "$WORKSPACE"
ALLOW_CLOUD_EXPORT=true .venv/bin/podcast-ai gateway run-episode --workspace "$WORKSPACE"
```

Press Enter at any confirmation to stop before sending. Run the same command again to continue from validated work. A timeout, interrupted dispatch or invalid reply can require local review. Check `gateway progress` and resolve the pending attempt before continuing. An `export` result means the summary is ready for local export. The command never publishes or exports notes automatically.

In **摘要與筆記**, the bar counts validated Maps. The remaining estimate includes the final Reduce. Choose **先不送出** to dismiss a preview before dispatch. Reopen the episode to continue from validated results. **本集 Gateway 累計用量** sums each field across available receipts. Missing counts stay unknown. The most recent receipt is shown separately.

**One confirmation for the remaining episode.** In React, when the next step is a Map, select Gateway and check **一次授權本集剩餘分段與最後合併** before previewing. Review the remaining chunk list, request limit and destination. Only the first request has a known byte count and digest. Later requests include all validated summaries and the raw evidence they cite. The UI requires a fresh confirmation after five minutes if the run has not started. Single-step confirmation remains available.

For the same option in a terminal, use the verified local settings above and run

```sh
ALLOW_CLOUD_EXPORT=true .venv/bin/podcast-ai gateway run-episode --workspace "$WORKSPACE" --approve-episode
```

The flag still prompts. Confirm only if the account, upstream policies, sharing rights and absence of extra charges, retries and fallback are verified. During a run, press Ctrl+C in the CLI or **停止後續請求** in React. The current request may finish and be saved. Leaving the browser page alone does not stop the run. Reopen the same workspace and approve the remaining steps to resume. No grant survives a stop, failure or restart.

For a prepared CLI workspace, choose the eligible stage. Replace `run-direct` with `run-map` or `run-reduce` as needed. Review each prompt in a terminal. Press Enter to cancel.

```sh
ALLOW_CLOUD_EXPORT=true .venv/bin/podcast-ai summary run-direct --provider gateway --workspace ./data/example
```

**Upgrade and rollback.** Rebuild React before packaging or restarting. Old settings alone cannot enable a live route. No workspace or receipt conversion is required. If the OAuth file changes, including a token refresh, check the account and restart the preview before approving again. To disable, stop the preview, unset `AI_CLIPROXY_DIR` and `ALLOW_CLOUD_EXPORT`, omit `--gateway` and explicitly select `manual` or the existing supervised `codex` path. Preserve all receipts and retained replies. Check `episode status` and resolve unknown delivery before another request. Never delete a pending attempt to retry.

### Direct OpenAI API (experimental, paid CLI)

**Workspace sending is locked pending qualification.** The command below previews one request locally and exits with a refusal before transmission. CLIProxyAPI remains the recommended route. Only the separately authorized [synthetic G11 checks](dev_docs/VERIFICATION.md#g11-paid-api-boundary) can contact OpenAI directly. These can incur API charges even with a ChatGPT subscription. There is no automatic fallback.

Use a clean development shell. Use a dedicated API project and verify a [server-enforced spending limit](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform), data handling and account ownership before proceeding. For local preview, use a dummy `OPENAI_API_KEY` beginning with `sk-` followed by at least 16 ASCII letters. Provide real credentials only through a private environment for the authorized synthetic test. Keep the key out of arguments, shell history, files tracked by Git and browsers. Leave Gateway and base URL overrides unset. Set `WORKSPACE` to the prepared episode.

```sh
uv sync --locked --inexact --extra gateway
.venv/bin/podcast-ai gateway progress --workspace "$WORKSPACE"
OPENAI_API_KEY=sk-previewplaceholder ALLOW_CLOUD_EXPORT=true ALLOW_PAID_API=true AI_MAX_RETRIES=0 \
  .venv/bin/podcast-ai gateway run-openai --workspace "$WORKSPACE" --task-token-budget 100000
```

The example budget is in local reservation units. Each attempt reserves the JSON body byte count plus 4,096 for overhead and 16,384 for output. The command counts prior direct API reservations for the same task. See [G11](dev_docs/AI_GATEWAY.md#g11-openai-api) for limitations. Verify the endpoint, model, content scope and budget. Only in the synthetic live test, enter `PAY` to send **one** Direct, Map or Reduce request. Enter alone cancels. Inspect progress and billing after each attempt. Never retry uncertain delivery. Unset the key or close the shell to return to the default workflow.

## Repository layout

Run `uv`, `make` and the documented npm commands from the repository root. After updating an existing checkout, run `nix develop` and `uv sync --locked --inexact` once to refresh the editable Python install while keeping optional packages. If you previously built the React preview, run `npm --prefix apps/web run build` once to place its assets in the new package directory.

| Directory | Contents |
|---|---|
| [apps/backend/autopodcast](apps/backend/autopodcast) | Python CLI, processing, local preview server and private API |
| [apps/backend/migrations](apps/backend/migrations) | Alembic migrations and the development upgrade script |
| [apps/web](apps/web) | React source for local preview and private reading |
| [infrastructure](infrastructure) | Development Compose, database wrapper and runtime grants |
| [tests](tests) | Python unit and integration tests, browser checks and synthetic fixtures |
| [config](config) | Tracked dataset defaults and lock file |
| [dev_docs](dev_docs) | Architecture, verification and operations |
| `data/` | Private workspaces and imports, excluded from Git |

Keep `data/`, `.test-data/` and `publication-private/` separate. Existing workspaces, journal paths and the development database volume stay in place. Generated reader files go to `dist/reader/`. The local preview build goes into the Python package for wheel distribution.

## Setup (Linux / Nix)

Requires Nix with `nix-command` and `flakes` enabled, plus access to Nix and Python package sources for initial installation. The flake defines x86_64-linux and aarch64-linux shells; only x86_64-linux has been tested so far. In a fresh checkout:

```sh
nix develop
uv sync --locked
uv run --locked podcast-ai --help
uv run --locked podcast-ai version
```

The shell supplies pinned Python 3.12, uv, Git, FFmpeg, ffprobe and GNU Make. Both `ffmpeg` and `ffprobe` must be available on `PATH` for the default tests, including subtitle parser integration tests. Python dependencies are pinned in `uv.lock` and installed to the ignored `.venv`. `flake.lock` pins Nixpkgs. When setting up an uncommitted new repository, Nix's Git flake source sees only Git-tracked files: add at least `flake.nix` and `flake.lock` to the index before `nix develop`. Do not use a `path:` flake to work around this in a directory containing secrets; it may copy local files into the world-readable Nix store.

To install the optional faster-whisper Python dependencies for the existing benchmark experiment:

```sh
uv sync --locked --extra asr
uv run --locked --extra asr python -c 'import faster_whisper; print(faster_whisper.__version__)'
```

Keep `--extra asr` on `uv run` or `uv sync` when using those packages; the default sync can remove optional dependencies. This installs the backend, not model weights. Model download requires network and storage; CPU transcription, GPU compatibility, model selection and the full benchmark are **not yet verified**. No audio is uploaded by these commands.

## Prepare or resume an episode (offline)

Create a private workspace at a **new** path whose parent already exists. This ingests the local audio, transcribes it with a provisioned model, writes SRT/WebVTT where supported, and prepares the first summary map package. It never calls a cloud provider.

```sh
uv run --locked --offline podcast-ai episode prepare ./episode.mp3 ./data/episode-01 \
  --model-dir /absolute/path/to/provisioned-model --title '第二集：本機 AI' --show '科技週報'
uv run --locked --offline podcast-ai episode status ./data/episode-01
uv run --locked --offline podcast-ai episode resume ./data/episode-01 --prepare-next
```

`--title` (episode title) and `--show` (podcast name) are optional single-line labels, up to 120 characters each. They are stored in a private workspace sidecar and shown by `episode status` and in notes exported from that workspace. They do not affect task identity or enter the Codex request. Existing workspaces without labels need no migration.

`podcast-ai episode list ./data` lists immediate local workspace folders, with names and a lightweight stage hint; use `episode status` for validation. `podcast-ai episode rename ./data/episode-01 --title '新標題'` changes just the display label. Omitted labels stay as they were; pass an empty quoted string to clear one. The command does not reprocess anything or rename old notes. A later export can create a new note under the new name.

`podcast-ai episode preview-data ./data/episode-01` is the private, read-only data interface for a future localhost player. It verifies the original transcript, its validated summary and the stored audio hash, then prints versioned JSON with labels, audio identifier and size, raw segments and millisecond bounds, and summary citations. It does not return filesystem paths or audio bytes, start a server, check browser codec support, or write files. Audio verification is point-in-time; the workspace lock protects against cooperating writers, not direct writes to the stored file. The JSON contains transcript and summary text: keep it local and out of Git and logs.

### Local browser design preview

The preview opens the [React library](#react-library) when its HTML, JavaScript and CSS files are present and nonempty. If any are missing or empty, it opens the native JavaScript preview. Use `--native` to skip React entirely or `--react` to require the bundle. The two options are mutually exclusive. Both interfaces support local import, transcription, supervised summaries, usage receipts, Markdown download and offline recovery. Neither requires Node at runtime.

```bash
podcast-ai episode preview ./data/episode-01 --port 0
```

Open the full URL printed in the terminal. Pass additional completed workspace paths to show them in the episode list. The preview defaults to read-only and supports local WAV and MP3. It binds to `127.0.0.1` and uses an unguessable URL; treat the full URL as private. Do not expose it through a proxy or port forward. `Ctrl+C` closes the preview. It loads no remote assets, launches no ASR or Codex, and does not write notes.

### React library

With Node 24.20.0 and npm 11.19.0 available, build once from the repo root (the first dependency install may need network access):

```sh
npm --prefix apps/web ci --ignore-scripts --no-audit --no-fund
npm --prefix apps/web run build
```

```sh
uv run --locked --offline podcast-ai episode preview --import-dir ./data/imports --port 0
```

Use your existing private import directory, or pass completed workspace paths for playback without enabling upload. With `--import-dir`, choose **匯入本機** to save a WAV or MP3 without starting transcription. To enable **開始轉錄** and **繼續轉錄**, add `--model-dir /path/to/provisioned-xasr-model` and use the installed `sherpa` extra as in the command below. **暫停轉錄** waits for the current audio window. Once the transcript is saved, open **查看逐字稿** to read it and see which subtitle downloads are available, or use **下載 JSON** directly. The library finds saved imports without re-upload. **重新整理** rechecks saved state; it does not resend operations.

Validated episodes have cited playback. The React player shows playback position, speed, and mute and volume controls; if the browser controls volume at the device level, it shows that instead of a volume slider. With the timeline focused, arrow keys move five seconds and Page Up/Down move 30 seconds. In either preview, turn on **顯示摘要時間點** beside the summary heading when you want to jump from a summary item to the audio. The switch is off by default and remembers the choice in the same browser tab and preview address. Transcript timestamps remain visible. For imported episodes, **摘要與筆記** shows existing local usage and offers **下載 Obsidian 筆記** once a summary is validated, even without `--codex`. For [Gateway summaries](#use-cliproxyapi-for-summaries), enable `--gateway`. For Codex CLI summaries from React, start with `--react --codex`, an existing `--import-dir` and the provisioned absolute, file-backed `CODEX_HOME`. Choose a model and effort, preview the exact request scope, attest that extra credits are zero and auto-reload is off, and confirm each request separately. This uses the same Standard-speed Python path as the native preview. Refresh and navigation never resend. If the current review step has one eligible retained reply, open **離線復原摘要** directly in React. Download the original or open a repair copy, edit it or load UTF-8 JSON (up to 512 KiB), then choose **驗證並匯入**. A stale or uncertain import requires a fresh check and explicitly opening the current version; older edits on that episode page remain copy-only. Copy anything you want to keep before navigating away. This works without `--codex` and never overwrites the original. **原生預覽** remains available as a fallback. The full URL is private and must not be shared. Node is only needed to build. Python-only wheels without the bundle still support the native preview; see the [frontend build and verification notes](dev_docs/VERIFICATION.md#react-migration-acceptance).

### Import a new audio file in the browser

To enable local file upload, start the preview with an existing private import directory. No completed workspace is required; you can also pass completed workspaces as before.

```sh
mkdir -m 700 -p ./data/imports
uv run --locked --offline podcast-ai episode preview --import-dir ./data/imports --port 0
```

Open the printed URL, choose an MP3 or WAV (up to 256 MiB), and click **匯入本機**. A successful import saves a private `import-<sha256>` workspace under that directory. The same audio is refused if its workspace already exists there. Keep the full URL private: its holder can upload to the selected directory for this session. The browser never supplies a destination path. Keep the import directory in place while the preview is running. Import does not start transcription, contact Codex, or open the new audio for playback. Initial format recognition is based on the file signature, not a full decoding or completeness check.

To transcribe from the browser, restart the preview with the same inbox and an already provisioned X-ASR directory (the locked `sherpa` extra must be installed):

```sh
uv run --locked --offline --extra sherpa podcast-ai episode preview \
  --import-dir ./data/imports --model-dir /path/to/provisioned-xasr-model --port 0
```

After restart, open an existing import in the React library or find it in the native **本機轉錄** list. You do not need to upload it again. Choose **開始轉錄**, then **暫停轉錄** or **繼續轉錄** as needed. Pause takes effect at a decode window boundary; saved windows can be reused. The preview runs one active transcription at a time, with no durable background queue or percentage estimate. **查看逐字稿** and download links appear when local files are saved (only successfully written subtitle formats are offered). Browser transcription is for trusted local media; it reuses the existing decoder and does not add an OS sandbox. The stop request and normal server shutdown wait for the current local call to return.

Imported workspaces use X-ASR and summary language `zh-TW`. Open **摘要與筆記** after transcription. If the workspace already has a validated summary, this opens it with audio citations and offers the Obsidian-compatible Markdown download directly in the browser. Downloads do not write to a vault.

To generate summaries in the browser, add `--codex` to that startup command and set `CODEX_HOME` to your provisioned absolute, file-backed ChatGPT login directory. Start the preview once, then use **摘要與筆記 → 預覽要送出的內容**. Select the model and effort, review the scope, confirm that extra credits are zero and auto-reload is off, and click **確認並送出這一次**. Each confirmation covers one direct, map, or reduce request at Standard speed; transcription, polling, and download do not start a request. After completion, **最近一筆 Codex 用量** shows the most recently updated local receipt for that episode: requested settings, elapsed time, and input, cached input, output, and total tokens if reported. This is one request, not an episode total or a charge. Older or unavailable counts remain unknown; the app does not resend to fill them. The preview cannot verify billing, and Codex can use its writable home and reconnect over the host network. Rejected and uncertain attempts stop instead of resending. When an imported episode has exactly one retained direct, map, or reduce reply at its current review step, **離線復原摘要** shows the first verbatim-quote mismatch if detected. Use **下載原始回覆** or **開啟修正副本**, edit the JSON in the page or load a corrected UTF-8 JSON file (up to 512 KiB), then choose **驗證並匯入**. This works without `--codex`. The same local validators check the corrected copy; the original reply and transcript stay untouched. After a recovered map, the next cloud step still needs a fresh confirmation. Multiple retained replies and attempts with no saved reply still require separate recovery. Imports can temporarily need two copies' worth of disk space; no automatic cleanup of completed workspaces or aggregate retention quota is provided.

`episode status` also reports the last locally recorded note path, including whether it is missing or points to a changed file. It does not find moved notes or inspect handwritten content. `not_recorded` means no receipt, including notes exported before this feature; re-exporting a matching note records it without rewriting it.

`episode status` is read-only. Before the transcript is published it reports any verified saved checkpoint windows, not a completion percentage or a check of source PCM. After publication it checks the transcript hash and reports either pending summary preparation or the next summary action, including recovery paths. It does not read audio, render subtitles, export a note, or launch a provider. An active workspace writer causes the status check to stop.

Use `--model whisper-small` with the matching installed model if desired (default: X-ASR). If transcription stops partway through, resume with the matching `--model-dir`. The workspace records the original model and contains a verified copy of the audio plus its ASR checkpoint, so the original source path is not needed. After the transcript is saved, resuming does not load a model or decode again. Keep the workspace private and do not change its files concurrently. Workspace ancestors must have trusted ownership, must not be symlinks, and cannot be shared writable directories unless protected by the sticky bit. Use a new workspace to change the selected model or summary language. This is local recovery between stages, not a power-loss durability guarantee.

The JSON result reports `transcript`, `workspace` (also the `--data-dir` for summary commands), and `summary.task_id` and `summary.next`. Manual map/reduce imports and supervised Codex calls can select the same task directly with `--workspace` (see below). Use `episode resume --prepare-next` to prepare one eligible local package, or `episode resume --export-dir ./exports` to export an already validated summary into an existing trusted private directory. Unsupported or conflicting subtitles are reported separately; the command does not overwrite them or change the raw transcript to make them render.

## Local transcription (experimental)

On x86_64 Linux, the CLI supports two pinned CPU models with sherpa-onnx 1.13.8: the X-ASR zh-en `punct-int8` 2026-06-03 export (`--model x-asr`, default) and the multilingual Whisper small INT8 ONNX export pinned in [`whisper_asr.py`](apps/backend/autopodcast/speech/whisper_asr.py) (`--model whisper-small`). X-ASR remains provisional, not a completed production model-selection or full-episode quality gate. The optional runtime and model files must already be provisioned; neither the CLI nor inference downloads weights. Obtain permission before downloading packages or models. To install the locked extra when package downloads are authorized:

```sh
uv sync --locked --extra sherpa
```

A fresh `uv sync --locked --offline --extra sherpa` additionally requires the locked registry artifacts in uv's cache. Merely passing a directory of local wheels with `--find-links` did not satisfy the registry-based lock in a clean environment. If the artifacts are not cached, provision them with authorization before disconnecting; do not assume the local model directory includes the Python runtime.

To check an already provisioned model and runtime without using podcast audio, run `uv run --locked --offline --extra sherpa podcast-ai asr-check --model-dir /path/to/model`. Add `--model whisper-small` to check the alternate model. The command verifies the selected model's hashes and the pinned runtime, then runs inference on one second of generated silence. It writes no transcript and reports no recognized text. A pass checks startup and inference, not accuracy, media decoding, or egress isolation; use OS network restrictions for an offline check.

Provide the model directory and a **new** JSON output path in a trusted private directory. Before loading the model, the adapter verifies the SHA-256 of the selected model's files (including the joiner for [X-ASR](apps/backend/autopodcast/speech/xasr.py)); a missing, different or symlinked file is rejected without fallback. This assumes the model directory cannot be changed concurrently. The output parent directory must exist, and the filesystem must support hard links. For example, on a system with user systemd available, disable networking for the entire CLI process and its FFmpeg child:

```sh
mkdir -p -m 700 ./data
systemd-run --user --wait --pipe -p PrivateNetwork=yes --working-directory="$PWD" \
  env "PATH=$PATH" "LD_LIBRARY_PATH=${LD_LIBRARY_PATH:-}" uv run --locked --offline --extra sherpa \
  podcast-ai transcribe /path/to/episode.mp3 \
  --model-dir /path/to/sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03 \
  --data-dir ./data --output ./data/transcript.json
```

To select Whisper, add `--model whisper-small` and point `--model-dir` to the matching local Whisper files. Use a new output path and, if enabled, a new checkpoint directory when changing models. Older transcripts and summaries remain bound to the original result.

`PrivateNetwork=yes` needs a working user systemd manager and is not a complete egress audit or media sandbox. The CLI itself does not enforce network isolation: run it with an appropriate OS-level restriction and supervise untrusted media. The source is copied into the existing content-addressed store; a failed decode or inference can leave that copy. The JSON is published without overwriting an existing path, including a symlink. The output and data directory must be private and trusted against concurrent mutation; an interrupted operation or cleanup failure can leave a temporary file. Standard output reports identifiers and the path, not recognized text.

The CLI streams fixed, non-overlapping 20-second PCM windows to the backend instead of retaining the entire decoded recording. It bounds the source at 1 GiB, decoded audio at 12 hours and metadata inspection, decoding plus callback elapsed time at 24 hours; the latter is not a hard deadline because it cannot interrupt a stuck backend or blocked OS operation. See the other [decoding limitations](#local-audio-decoding). Transcript text and segment metadata are retained in memory within the ASR result limits. Both adapters report **window bounds** for non-empty text, not verified word or sentence boundaries; cuts can miss or duplicate recognition around a boundary. No timestamps are synthesized from token emissions. The JSON is published only after decoding and all windows succeed. The `transcribe` command does not generate subtitles, corrected text, summaries or notes; use the separate [subtitle command](#subtitle-export) on the saved JSON. Terminology prompts are not yet available. Future adapters can implement the same `ASRBackend` boundary without changing the orchestration. Long recordings, memory consumption of native libraries and three-hour operational resilience still require separate validation.

### Optional transcription checkpoint

To retain completed windows for a later restart, create a **dedicated private directory** and pass the same checkpoint path each time (the filename must be `checkpoint.json`):

```sh
mkdir -p -m 700 ./data/my-job
uv run --locked --offline --extra sherpa podcast-ai transcribe /path/to/episode.mp3 \
  --model-dir /path/to/model --data-dir ./data --output ./data/transcript.json \
  --checkpoint ./data/my-job/checkpoint.json
```

Before resuming a stopped job, use `uv run --locked --offline podcast-ai checkpoint-status ./data/my-job/checkpoint.json`. It checks the stored result hashes and window sequence using the existing checkpoint lock, without reading audio, starting ASR, or modifying the checkpoint. It refuses to run while a writer holds the lock. The saved window count is not a completion percentage; source PCM is checked only during resume.

The original audio, pinned backend identity and processing settings must match. On restart FFmpeg decodes from the beginning and each cached window's PCM and serialized result hashes are checked before ASR is skipped; a mismatch is rejected rather than silently reused. The result hash detects accidental corruption, not malicious alteration of both data and hash. Checkpoint format 3 replaces the prior SQLite format: preserve old checkpoint files and start with a new directory; no automatic migration or revalidation of previously published transcripts is performed. The final JSON is published only after full decoding and validation, and is never overwritten. Checkpoints contain raw transcript text; protect and remove the **whole dedicated directory** when no longer needed, including the window directory and lock file. Existing checkpoint files must be private; unexpected hardlinks are rejected. A same-directory temporary hardlink left immediately after interrupted publication is recognized and retained. Only one writer is supported; the directory must be trusted against concurrent modification. Each completed window is written to a private file and atomically published; a process interruption before publication leaves that window incomplete and it is retried on restart. The new format does not open SQLite or touch its sidecars. Recovery from power failure or disk corruption is not guaranteed. A consented long-recording interruption drill on the current format resumed after five saved windows; all 621 resulting texts and window bounds matched the earlier uninterrupted run. Automatic retries, cross-machine recovery, and power-loss recovery remain unverified. An output inside the content-addressed `data/audio` directory is rejected.

The opt-in real-model smoke test requires explicit consent for the specified local audio; it copies audio and transcript into a temporary private directory that it removes on normal completion. For example, with the runtime and model already provisioned:

```sh
systemd-run --user --wait --pipe -p PrivateNetwork=yes --working-directory="$PWD" \
  env "PATH=$PATH" "LD_LIBRARY_PATH=${LD_LIBRARY_PATH:-}" \
  AUTOPODCAST_XASR_CONSENT=1 AUTOPODCAST_XASR_MODEL_DIR=/path/to/model \
  AUTOPODCAST_XASR_AUDIO=/path/to/consented/audio.mp3 \
  uv run --locked --offline --extra sherpa pytest -q -m benchmark tests/integration/test_xasr_cli.py
```

The smoke test checks that the local CLI runs and produces nonempty, bounded windows. It is not an accuracy, full-episode, resilience or egress-audit gate.

## Local manual summaries

No model or provider login is needed. Keep the original transcript JSON unchanged and use private trusted directories. To create a package and then import a separately authored JSON response:

```sh
uv run --locked --offline podcast-ai summary prepare ./data/transcript.json --language zh-TW
# Copy the task_id from the receipt. Author response.json according to the generated schema.
uv run --locked --offline podcast-ai summary import "$TASK_ID" ./data/response.json \
  --transcript ./data/transcript.json
```

Both commands accept `--data-dir` (default `./data`). Prepare writes `manifest.json`, `transcript.jsonl`, `prompt.md` and `summary.schema.json` in `summary-tasks/<task_id>/` under that directory. **The package contains raw transcript text.** Preparing it is not consent to share it. Neither command launches a provider or uploads anything; do not replace the retained local manifest with a returned one.

In manual schema **2.0** (`manual-2`), `tldr`, `executive_summary` and `detailed_summary` are each a nonempty array of cited paragraphs, e.g. `[{"text":"The episode discusses AI.","segment_ids":["s0001"]}]`. Supply the supporting IDs for each paragraph in `segment_ids`, not in the prose. **For a 1.0 task or response, prepare a new task from the same original transcript and supply these citations before importing.** Existing published results are not rewritten or retroactively validated. The transcript schema remains 1.0.

Import binds the response to the task, episode, language and SHA-256 of the original file bytes. It rejects missing or extra chunks, unknown segment IDs, provider-supplied timestamp fields, and quotes not found in their single cited raw segment (case-sensitive after Unicode NFC and whitespace normalization). On success the new `validated.json` contains the response and a lookup of cited segment IDs to local time bounds, not word times. An invalid response can be corrected and retried; a successful result cannot be overwritten. These checks establish citation location and **reported** coverage, not factual accuracy, semantic support or proof that every chunk was read. Human review remains necessary.

The manual protocol supports UTF-8 transcripts up to 8 MiB and responses up to 512 KiB. JSON strings (including keys) must contain valid Unicode scalar values; an escaped unpaired surrogate is rejected without logging its text. Chunks are segment-aligned, non-overlapping groups of at most 8,000 raw-text UTF-8 bytes each (not a model token budget); up to 8,192 segments and 256 chunks. An oversized segment is rejected, not split with invented timestamps. Provider automation is not implemented. For a long transcript, use the separate incremental map/reduce flow below instead of sending the whole package at once.

### Direct final summary for one chunk (offline)

Use an already prepared workspace when its whole transcript fits in one chunk. Prepare a package, author a JSON reply **outside** that package, then validate and optionally export it:

```sh
uv run --locked --offline podcast-ai summary direct-prepare ./data/episode-01 --workspace
uv run --locked --offline podcast-ai summary direct-import ./data/episode-01 ./data/reply.json \
  --workspace --export-dir ./exports
```

Both commands also accept a task ID with `--transcript` and the same `--data-dir` used by `summary prepare`. `direct-prepare` issues a `direct/` package with the whole one-chunk transcript and a final-summary prompt (`manual-direct-1`). The total package and the response each have a 512 KiB limit. The package contains private transcript text; neither command sends it or starts a provider.

`direct-import` requires the unchanged issued package and original transcript. It uses the existing schema, complete-coverage, citation and verbatim-quote checks, and publishes the same non-overwriting `validated.json` as the other workflows. `--export-dir` is optional and must name an existing private directory. If export fails after validation, recover using the normal `export` command. Multiple chunks still use map/reduce. These manual commands stay explicit; `resume --prepare-next` does not issue a direct package. For one explicitly confirmed Codex request instead, see [supervised direct final summary](#supervised-direct-final-summary-single-chunk-cloud).

### Incremental manual map/reduce (offline)

First run `summary prepare` as above and keep the original transcript unchanged. Its manifest lists chunk IDs. For each ID, prepare its package and import its independently authored response:

```sh
uv run --locked --offline podcast-ai summary map-prepare "$TASK_ID" c001 --transcript ./data/transcript.json
uv run --locked --offline podcast-ai summary map-import "$TASK_ID" c001 ./data/map-c001.json --transcript ./data/transcript.json
# Repeat for every manifest chunk, then:
uv run --locked --offline podcast-ai summary reduce-prepare "$TASK_ID" --transcript ./data/transcript.json
uv run --locked --offline podcast-ai summary reduce-import "$TASK_ID" ./data/reduce.json --transcript ./data/transcript.json
```

All four commands accept `--data-dir` and require the same task storage as `prepare`. `map-import` requires its chunk package to have already been prepared; it never creates one during import. Map packages use the existing summary schema and `manual-map-1` prompt version, but each manifest lists only its chunk; citations and quotes are checked against that chunk alone. Validated map results are saved without overwriting; importing an identical result again is safe. `reduce-prepare` fails until every chunk is present and revalidated, then packages the map results and cited raw segments with prompt version `manual-reduce-1`. Reduce responses use the same schema, list all chunks, and can cite only evidence present in validated maps. `reduce-import` revalidates before publishing the same `validated.json` used by the note exporter. Add `--export-dir ./exports` (an existing trusted private directory) to export the note in the same offline command. If export fails after validation, the summary remains saved: use the standalone `export` command to recover without importing or generating another response. The existing direct `summary import` remains an independent single-pass path; it does not claim to be a map/reduce result.

Packages contain transcript text; **these four manual commands never upload or run a provider**. All task directories must be private and trusted against concurrent modification. Package directory publication requires Linux `renameat2` and a filesystem with hard links. Map chunks use the existing 8,000-byte segment-aligned, non-overlapping split, not a token budget. The original single-level reduce has a 16 MiB package limit; use the manual tree below for larger inputs. Unattended summarization and a guarantee that a provider actually read each chunk are not implemented. JSON input structure is bounded to 8,192 items per list and 100,000 value nodes (200,000 for validated saved summaries). Structural checks do not establish semantic support; human quality review is optional before export.

### Multi-level reduce for oversized episodes (offline)

When single-level reduce is too large, prepare one node at a time from validated maps or child summaries. Use the workspace path, or use the task ID with `--transcript` and the original `--data-dir`:

```sh
podcast-ai summary reduce-tree-prepare ./data/episode-01 --workspace
# Use the returned package to produce one JSON response; no provider is launched.
podcast-ai summary reduce-tree-import ./data/episode-01 l01-001 ./data/reply.json --workspace
```

Use the exact `node` from preparation, not the example ID. Repeat prepare/import until the `final` node validates, then use the normal local exporter. Each node covers at most four children and accepts only citations in their original evidence; later nodes cannot recover evidence omitted earlier. Package and response size limits still apply per node. Accepted nodes are reused and revalidated against their children; neither intermediate nor final results are overwritten. This is a manual offline exchange, not hierarchical Codex dispatch.

### Check map progress (offline)

```sh
uv run --locked --offline podcast-ai summary map-status "$TASK_ID" \
  --transcript ./data/transcript.json
```

Use the same `--data-dir` as `prepare`. This read-only command checks the transcript hash and revalidates each saved map. It reports `validated`, `invalid_result`, `needs_review` (only a retained unvalidated response exists), or `pending` (neither result exists). Older rejected responses may still be counted beside a validated map; they do not change its status. The query prints only progress metadata, never response or transcript text, and does not contact a provider. It does not validate the final summary or certify reduce readiness or summary quality.

### Revise a validated summary (offline)

Make a private editable JSON copy, edit it locally, then import and export the revision:

```sh
uv run --locked --offline podcast-ai summary revision-prepare "$TASK_ID" \
  --transcript ./data/transcript.json --output ./data/revised-summary.json
# Edit ./data/revised-summary.json, keeping task identity and coverage unchanged.
uv run --locked --offline podcast-ai summary revision-import "$TASK_ID" ./data/revised-summary.json \
  --transcript ./data/transcript.json
# Copy the revision ID from the import receipt; use your existing private export directory.
uv run --locked --offline podcast-ai export "$TASK_ID" \
  --transcript ./data/transcript.json --revision "$REVISION_ID"
```

Use the original `--data-dir` if it was customized. Revisions may rewrite or remove unsupported statements, but can cite only segments cited by the **original validated summary**. All validity checks still apply, including verbatim quote checks; they do not verify that a revised conclusion is true. If you need to introduce new evidence, use a new summary task. Use `summary revision-list "$TASK_ID" --transcript ./data/transcript.json` to rediscover saved IDs. It revalidates one page at a time and marks damaged or unreadable results `invalid_result`. The default page size is 10; use `--limit` (1–32) and pass `next_after` to `--after` for the next page. IDs sort lexically, not by recency. Use `revision-prepare --from-revision ID` to start from an existing saved revision.

No transcription rerun, provider call, or map migration is needed. Revised results are stored separately; identical imports reuse the same revision. Default export still uses the original result. Explicit revision export uses a distinct note with a `summary_revision` property and never overwrites a previous note. Handwritten notes are not copied automatically. Keep drafts and outputs private.

### Resume an existing summary task (offline)

Use the same task ID, unchanged transcript and original `--data-dir` (if customized):

```sh
uv run --locked --offline podcast-ai summary resume "$TASK_ID" \
  --transcript ./data/transcript.json --prepare-next --export-dir ./exports
```

Without either optional flag, the command only reports the next step. It skips validated maps and prioritizes an invalid saved map or a retained map response over a pending batch. It also prioritizes a retained reduce response over pending maps; if a map is missing, it must be restored or reimported before the reduce reply can validate. It reports `reduce` only when all maps validate and no retained reduce reply needs recovery. A `review_map` or `review_reduce` report identifies one candidate in filename order and the number found; the candidate is not read, ranked by time, or automatically imported. Repair and import a separate copy using the corresponding offline commands. An `invalid_summary` or `invalid_map` report does not replace the damaged result.

`--prepare-next` creates or reuses just the next eligible local package. With an already validated summary, `--export-dir` writes or reuses its note in an existing private directory; this also recovers from a prior export failure. `resume` never contacts Codex, retries a request, or overwrites a result. Call `codex-map` or `codex-reduce` separately to send anything.

### Recover a retained response from a workspace (offline)

Run `podcast-ai episode resume ./data/episode-01`. When `summary.next` is `review_map` or `review_reduce`, `summary.path` identifies a retained response and `summary.recovery` gives a suggested private `draft` path and `import_argv`. The argument lists are commands to run separately; `episode resume` never opens the response, creates a draft, or imports it. Keep the original unchanged.

- **Map:** `repair_argv` runs `summary map-repair` with the workspace, chunk, retained response and draft path already filled in. It only fixes quote citations supported by a unique match. If it cannot repair the reply, edit a separate private copy yourself. Review the draft, then run the `map-import` command in `import_argv`.
- **Reduce:** `repair_argv` runs `summary reduce-repair`, which only retargets a quote if it has one match in the raw evidence included in the revalidated reduce package. Add `--drop-unmatched` to omit optional quotes with no unique match, or edit a separate private copy yourself if the issue is not a quote mismatch. Review the draft, then run `import_argv`. Optionally add `--export-dir ./exports` to export the note after validation. Neither command calls Codex.

All three commands accept the workspace path in place of the task ID with `--workspace`; do not combine it with `--transcript` or `--data-dir`. Explicit task-ID mode still works. No recovery step resends a request or bypasses citation validation.

### Supervised Codex map (one chunk, cloud)

This optional command sends the selected chunk's raw text, task metadata, prompt and JSON schema to OpenAI Codex. Run it in a terminal after `summary prepare`, only for a chunk you intend to share. The example model and effort are the combination tested on a synthetic fixture; verify current availability on your account.

```sh
uv run --locked --offline podcast-ai summary codex-map "$TASK_ID" c001 \
  --transcript ./data/transcript.json --model gpt-6-luna --effort medium --included-only
```

Confirm before each run that extra credits are zero and auto-reload is off. `--included-only` asserts those settings; the CLI cannot check them. The command requires confirmation at a terminal, not piped input. An existing map result is not replaced. There is no wrapper-level retry, provider fallback, or unattended worker. Codex may reconnect internally, and an execution error or interruption does not prove data was never received. The `uv --offline` flag applies to dependency resolution, not the Codex request.

For a retained Gateway selection, edit a private copy. Choose one valid ID per entry in `segment_ids`, remove duplicate selections, and supply `translation` as text or `null`. Remove the whole entry if no segment supports it. Import the copy in recovery or with the corresponding offline import command. Map IDs must belong to the current chunk. Reduce IDs must occur in the issued raw evidence. The excerpt repair commands work on the older `quote` format only.

For a legacy `quotes[0]` mismatch, check all quotes against the cited segments' `raw_text`. The diagnostic stops at the first mismatch. Copy the original characters and punctuation, even when the summary uses a different script.

If a bounded response fails local map validation, the CLI saves the original bytes as a private `unvalidated-<chunk>-<id>.json` in the task directory and reports the path. It does not count toward completion. For a quote mismatch, the error identifies the zero-based `quotes[]` entry; inspect its `segment_ids[0]` against that chunk's local `transcript.jsonl`. Edit a separate private copy: replace the quote with a verified verbatim excerpt or remove the optional quote entry. To prepare a corrected copy with fewer manual steps, run `summary map-repair "$TASK_ID" c003 ./data/rejected.json --transcript ./data/transcript.json --output ./data/repaired.json` (include your original `--data-dir` if customized). It only retargets a mismatched quote when the text has one matching segment in the same chunk after the validator's normalization. It refuses ambiguous or missing matches unless you explicitly pass `--drop-unmatched` to omit those optional quotes. It never changes core paragraphs or quote wording. Review the copy, then run the offline `summary map-import` command with the corrected file and the unchanged transcript. All validation still applies. These files may contain private text and are not automatically deleted; keep them out of logs, Git and shared folders and remove them when no longer needed. No response is saved if the provider call itself fails or returns oversized output.

This mode requires a non-root Nix Linux environment with Codex CLI `0.167.0`, `nix-store`, bubblewrap, `prlimit` and a provisioned CA bundle. Use a file-backed ChatGPT login in a separate Codex directory. A custom `CODEX_HOME` must be absolute. The operator's **whole Codex home is mounted writable** and the host network has no destination allowlist. For limitations, live-test evidence and the manual fallback, see the [Codex boundary](dev_docs/CODEX_BOUNDARY.md).

### Supervised whole-episode Codex reduce (cloud)

Once all maps validate, `summary codex-reduce` sends **one** separately confirmed package to OpenAI Codex: the validated map summaries, their cited raw transcript segments, task metadata, prompt and schema. It sends no audio. The command validates the response and exports the note to an existing private directory.

```sh
mkdir -p -m 700 ./exports
uv run --locked --offline podcast-ai summary codex-reduce "$TASK_ID" \
  --transcript ./data/transcript.json --export-dir ./exports \
  --model gpt-6-luna --effort medium --included-only
```

Use the same `--data-dir` as `summary prepare` if it was customized. Map approval does not authorize reduce. Check that credits are zero and auto-reload is off before confirming the displayed scope in a terminal. The same writable Codex home and unrestricted host networking described above apply. The command does not retry or replace an existing validated summary.

If validation fails, keep the private `codex-reduce-response-*.json`. Use `summary reduce-repair TASK_ID REPLY --transcript TRANSCRIPT --output DRAFT` for quote repair (include the original `--data-dir` if customized), then use the corrected copy with offline `summary reduce-import --export-dir`. Both commands also accept a workspace path in place of `TASK_ID` with `--workspace` and no transcript or data-dir overrides. If only export fails, use the standalone local `export` command instead of making another cloud call. For an entirely offline handoff, use `summary reduce-prepare` and `summary reduce-import --export-dir`.

### Supervised direct final summary (single chunk, cloud)

For a prepared task with exactly one chunk, `summary codex-direct` sends one final-summary request without map/reduce. Only run it after choosing the model and effort and verifying that extra credits are zero and auto-reload is off. The command requires a fresh interactive confirmation for the entire one-chunk transcript, task metadata, final-summary prompt and schema. No audio is sent.

```sh
uv run --locked --offline podcast-ai summary codex-direct ./data/episode-01 \
  --workspace --model "$MODEL" --effort "$EFFORT" --included-only --export-dir ./exports
```

Set `MODEL` and `EFFORT` to your explicitly chosen settings. `--export-dir` is optional and must be an existing private directory. The same task-ID selection and trusted Codex home requirements as map/reduce apply. A retained `codex-direct-response.json` blocks a second direct send: use a corrected copy with offline `direct-import`, or regular `export` if only note creation failed. If execution fails without a saved reply, delivery may be unknown; nothing retries automatically. `episode summarize-next` can select the same path for an eligible fresh workspace. The live qualification used only synthetic data; it does not authorize a real episode or verify billed usage.

### Run the next supervised summary step

`episode summarize-next` works on a prepared workspace. Without cloud options it reports the next step without issuing a package or sending anything. To run the selected step, supply all three cloud options and confirm the displayed scope in a terminal:

```sh
uv run --locked --offline podcast-ai episode summarize-next ./data/episode-01 \
  --model gpt-6-luna --effort medium --included-only --export-dir ./exports
```

An eligible fresh single-chunk task selects `direct`; preparing a map file locally does not count as a send. Larger tasks and those with accepted map/reduce progress stay on map/reduce. The command skips validated maps, selects pending maps in manifest order, and selects reduce only after all maps validate. Each invocation can send at most one separately confirmed request. Reduce requires an existing private export directory; direct export is optional.

If a result is invalid or a retained reply needs review, the command stops and points to `episode resume`. For a retained direct reply, `episode resume` returns instructions to import a separately corrected copy; it does not open or modify the reply. `review_attempt` means a local attempt lacks its corresponding validated result or the receipt cannot be read. Check `podcast-ai summary usage WORKSPACE --workspace` before taking further action; a missing reply is not proof that nothing was sent. The same recovery stop applies to explicit `codex-* --workspace` commands. Do not use legacy task-ID mode to bypass it. Nothing retries automatically. If the final summary already validates, `--export-dir` exports or reuses its note locally without cloud options. Offline preparation still supports the manual map/reduce and direct commands. No ASR, audio download, or background job is started.

### Select a prepared workspace for Codex

Use `episode resume` to see the next step, then pass the workspace path instead of the task ID. Map still requires an explicit chunk ID; reduce still requires all maps to validate and an existing private export directory.

```sh
uv run --locked --offline podcast-ai summary codex-map ./data/episode-01 c001 \
  --workspace --model gpt-6-luna --effort medium --included-only
uv run --locked --offline podcast-ai summary codex-reduce ./data/episode-01 \
  --workspace --model gpt-6-luna --effort medium --included-only --export-dir ./exports
```

These are separate cloud requests; do not run either without the scoped approval and account checks above. Do not combine `--workspace` with `--transcript` or `--data-dir`. Workspace selection verifies the saved transcript and task before requesting consent. It does not run ASR, select a chunk for you, or alter the provider payload. Use `episode resume` first if the workspace is unfinished. The workspace lock prevents overlapping workspace-aware runs; do not edit its files or use explicit task-ID commands on the same workspace concurrently.

### Codex usage receipts

Read saved attempts offline with `podcast-ai summary usage ./data/episode-01 --workspace`. `--limit` and `--after` page in request-ID order, not time order. Model, requested speed, effort, latency, token categories and reference credits are returned when present; `null` means a value was not recorded. Damaged receipts are reported without printing their contents.

After each confirmed map, reduce or direct attempt, the terminal prints usage on stderr and gives the path to its private JSON receipt in the task's `codex-usage/` directory. The receipt is created before provider execution, so a crash can leave a `started` record. A `response_received` receipt means only that a bounded response arrived, not that the summary passed validation. No receipt is created for a decline, an already-completed request, or a local prerequisite failure before the recorded attempt begins.

Receipts show requested model, speed, effort, and elapsed time, not the server's resolved model or speed. The staged token collector uses the Codex CLI's completed-turn counters: total, input (cached/uncached), output, and cache-write and reasoning counts when reported. These are per AutoPodcast invocation, not per internal provider reconnect. Once released, it estimates the reference price in **Codex credits** using the [published standard-speed rate card](https://developers.openai.com/codex/pricing#token-rates) snapshot stored with the estimate. It is not a charge, a USD quote, or a measure of included subscription allowance. Missing counts or rates are unknown, never zero. Check the [account usage dashboard](https://chatgpt.com/codex/settings/usage) for remaining allowance.

The existing cloud commands currently record attempt metadata only. Numeric token counts and reference credits remain behind the separate synthetic compatibility gate. Old requests are not backfilled; nothing is resent to collect usage. Receipts never contain the request, response, or subprocess log.

## Local Obsidian export

After a successful `summary import`, export by task ID into an existing **private, trusted** directory (default `./exports`):

```sh
mkdir -p -m 700 ./exports
uv run --locked --offline podcast-ai export "$TASK_ID" \
  --transcript ./data/transcript.json --export-dir ./exports
```

Use the same `--data-dir` as `summary prepare` if it was customized. Export rechecks the original file hash and saved summary against the retained manifest, and re-derives all citation locations. The Markdown includes core summary sections, same-note Obsidian links to cited raw excerpts and their segment time ranges, and a `我的筆記` section for your notes. Excerpts are rendered as plain prose with whitespace folded, not a substitute for the raw transcript. A named workspace adds a literal note heading and/or show line, and a short filename prefix when possible; the episode hash remains in the filename. Unnamed exports keep the original filename and content format. Episode metadata unavailable from the local-file workflow is empty rather than guessed (including full duration and source languages); `summary_language` is the requested summary language, not the source language. This exporter accepts the CLI's `sha256:<hex>` episode IDs and alphanumeric/underscore/hyphen-style IDs in properties; other episode or transcript IDs are rejected rather than inserted as active property syntax.

The filename is derived from the episode ID, never a supplied title or output path. An unchanged generated prefix through the `我的筆記` heading is reused even if you write on the very next line. A change to that prefix, including frontmatter, leaves the existing file untouched and creates or reuses a versioned sibling (`-v2`, etc.; up to 32 slots). Notes are not copied across versions; this is not a merge. The directory and its ancestors may not be symlinks or use `..`, and existing symlink or non-regular destinations are refused. Notes are published atomically without replacement on a hard-link-capable filesystem. Use a directory trusted against concurrent path changes; this is not a sandbox. Output contains transcript excerpts; keep it out of shared or synced directories unless you intend to disclose those excerpts.

## Checks

After `uv sync --locked`, run the same offline checks as CI from the Nix shell.

```sh
make check
```

Use `make static` for Ruff formatting and linting, mypy and Pyright. Re-enter `nix develop` if your shell predates the addition of Pyright. Use `make test` for the default pytest suite. The default suite excludes tests marked `live`, `benchmark`, `services` or `dataset`.

The existing default tests use synthetic fixtures and make no cloud calls. Python sockets are disabled by default; this does not block subprocess networking. The suite covers environment and CLI smoke tests, ingestion, transcript validation and the file-to-JSON transcription path with a fake backend. It does not measure real ASR accuracy. `live` tests are skipped unless both `--run-live` and `--cloud-consent` are supplied; these flags do not replace verifying authorization for the specific fixture and provider. Live or service tests also require `--force-enable-socket`. See [verification plan](dev_docs/VERIFICATION.md).

### Offline publication preview

Inspect one private v1 workspace without Docker, PostgreSQL or cloud credentials. Choose a scope explicitly.

```sh
uv run --locked --offline podcast-ai episode publication-preview ./data/episode-01 --scope both
uv run --locked --offline podcast-ai episode publication-preview ./data/episode-01 --scope transcript
uv run --locked --offline podcast-ai episode publication-preview ./data/episode-01 --scope summary
```

The JSON report lists local labels, task ID, file sizes, format versions and SHA-256 hashes of the exact saved bytes. Keep it private. The command checks the stored audio and transcript receipt in all scopes. Audio is always excluded. Transcript-only inspection works before a summary exists.

For `summary` or `both`, the default is the original validated summary (`revision: null`). Append `--revision <saved-revision-id>` to check a specific saved edit against its original evidence. Summary files include the source transcript hash, segment IDs and timing information and may quote the transcript verbatim. Summary-only inspection verifies the local transcript while omitting it from the selected files.

The command takes a shared workspace lock. If the workspace is busy, retry after the writer finishes. A changed transcript requires a matching summary. The report is a point-in-time check and always returns `authorized: false` on success. It creates no publication records, calls no provider and sends nothing.

See [private publication operations](dev_docs/PUBLICATION.md) to persist version IDs, review a destination and queue approval, cancellation or withdrawal offline.

### Local PostgreSQL development

For server development on Linux, use a local Docker Engine with the Compose plugin supporting `up --wait`. Run from the checkout root as a non-root user with Docker access. The first run may download the pinned PostgreSQL 17 image and dependencies.

```sh
nix develop .#services
uv sync --locked --group services
make db-up
make db-shell
```

In psql, run `SELECT version_num FROM alembic_version;` and `\dt` to inspect the schema. Exit with `\q`. Run `make db-down` to remove the container and keep the named volume. Repeat `make db-up` to restart and apply pending migrations. If migration fails, stop with `make db-down`, inspect the error and preserve the volume for recovery.

The [wrapper](infrastructure/dev-db.sh) uses the default local Docker context and the [Compose file](infrastructure/compose.yml). Reserve the project `autopodcast-dev` for one checkout per daemon. Use synthetic data only. The database trusts connections through a Unix socket under the private `.postgres-dev/` directory. Keep the parent at mode 0700. There is no TCP listener or published port. The [development migration](apps/backend/migrations/dev_upgrade.py) ignores ambient PostgreSQL settings. Never reuse this setup for production.

Run `make test-compose` in the same shell for an isolated persistence check. It creates and removes its own project and volume. The regular CLI and the following tests work without Docker.

### PostgreSQL catalog tests

From the repository root as a non-root user, use the separate Nix shell for PostgreSQL 17. Initial provisioning may download packages.

```sh
nix develop .#services
uv sync --locked --group services
uv run --locked --offline --group services pytest --force-enable-socket -m services
```

The [catalog tests](tests/integration/test_postgres_catalog.py) create a disposable cluster under a private temporary directory, use a Unix socket with TCP disabled and stop the cluster after the suite. They need no database URL, credentials, Docker or existing workspace. The separate [recovery test](tests/integration/test_service_recovery.py) uses a disposable TLS PostgreSQL server on loopback with a temporary certificate. The [migration](apps/backend/migrations/versions/0001_catalog.py) accepts a connection through the [Alembic environment](apps/backend/migrations/env.py). The CLI never applies it. See the [verification plan](dev_docs/VERIFICATION.md#hybrid-storage-acceptance) for the acceptance criteria.

## Local file ingestion

```sh
uv run --locked podcast-ai ingest /path/to/episode.mp3 --data-dir ./data --max-mib 1024
```

The command copies a non-empty regular file to `data/audio/<sha256>`, with a default limit of 1024 MiB. It returns JSON with the SHA-256, byte size, stored path, whether an existing verified copy was reused, and `cleanup_warning`. Re-importing a verified existing file does not require space for another copy. New files are read twice to verify the copy against the initial hash. The source is not removed. This step accepts local file bytes only: it **does not validate that they contain playable audio**, create an episode record, transcribe anything or upload data. The separate decoding helper below is not called by the ingest command.

Use a private, trusted data directory, on a filesystem that supports hard links. Ingestion rejects a symlink as the source or stored object and does not use source filenames as destination paths. The data directory is a trust boundary, not a sandbox against other processes able to modify it. A normal failed copy removes its temporary file; a cleanup error is logged and, on successful import, indicated by `cleanup_warning=true` without hiding the result. Cleanup errors and abrupt process or machine failures may leave a temporary file for manual cleanup. `.env.example` is not loaded, so use CLI options to change these defaults.

Concurrent imports of the same bytes publish one copy. If the publishing process removes its temporary hard link during verification, the reader checks the content again and confirms the stored path still refers to the same file before reporting reuse.

## Local audio decoding

On Linux, `autopodcast.media.audio.decode_pcm(path)` decodes a local regular file to in-memory 16 kHz, mono, signed 16-bit little-endian PCM using FFmpeg. It returns raw samples, not a WAV file or transcript. FFmpeg retains input timestamps and uses an audio resampler to insert silence for timestamp gaps, including a positive start offset; overlapping timestamps may instead cause samples to be dropped. The 1 ms compensation threshold and container timestamp precision can affect smaller differences, and timestamps or timeline fidelity have not been validated across all codecs and containers. Previously generated outputs for discontinuous inputs must be regenerated if their timestamps matter. FFmpeg is instructed to stop on reported decoding errors, but a truncated WAV can still decode successfully: **successful decoding does not prove the recording is complete or establish its expected duration**.

The helper checks the initial input size (default 1 GiB) and bounds decoded output (default 64 MiB); callers may set explicit limits. The output limit bounds returned samples, not total process memory: both FFmpeg and Python need additional memory. Its decoding timeout (default 300 seconds, maximum 86400) starts after the input is opened and checked, just before starting FFmpeg. It is checked while collecting output and waiting for decoder exit, but does not interrupt a blocked process launch or OS operation and excludes file opening, metadata checks and cleanup, including the final wait. It is **not a hard deadline for the whole call**; use an external supervisor for one. Cleanup attempts a bounded child wait; if group signaling fails, the decoder may remain running and external supervision is needed. Invalid limits raise `ValueError`; operational I/O and decoding failures raise `AudioError` without including FFmpeg stderr or transcript content in the message. Wrapped operational `OSError` details are suppressed from formatted tracebacks. If cleanup also fails, the primary error is retained and annotated with sanitized cleanup stages.

The CLI uses `autopodcast.media.audio.decode_pcm_chunks` instead: it first inspects the first audio stream's reported duration with ffprobe, then calls the backend synchronously for each bounded window while FFmpeg is running, without writing a temporary PCM file. The probe is limited to 30 seconds and 16 KiB of output. If stream duration is available, decoding fails before publication when the PCM is substantially shorter; the tolerance is 0.5% of reported duration, at least 50 ms and at most 2 seconds, further capped at 10% of duration. If duration is missing, the CLI reports `duration_check: unavailable` and logs a warning; otherwise it reports `duration_check: checked`. A metadata comparison is not proof of completeness: duration may itself be estimated, incorrect or missing, and this check cannot detect all truncation or gaps. Callback windows may be delivered before validation completes, so callers must publish only after the function returns successfully. The helper propagates callback failures and cleans up its subprocesses. Its default total limit is 12 hours and its 24-hour deadline includes probe, decoding and callback time, but it cannot interrupt a hung callback, process launch, blocked OS operation or cleanup. The 64 MiB limit described above continues to apply to `decode_pcm` and to each individual `transcribe_pcm` call, not the CLI's total recording length.

The decoder and probe read through an already-open, seekable file descriptor and restrict FFmpeg protocols to `fd`; this allows supported seek-dependent containers such as ordinary M4A while disallowing FFmpeg's `file` and network input protocols. Final-component symlinks, empty files and non-regular files are rejected. The source and parent directories must be trusted against concurrent mutation: the input limit is checked before decoding and is not a guard against a growing file. On timeout the helper kills the FFmpeg process group, not descendants that escape that group. It requires Linux's default `SIGCHLD` disposition and flags throughout decoding; callers must not change them or reap its child from another thread or native handler. It rejects a nondefault Python-visible disposition, and avoids signaling the group if the leader is already reaped. Changes made concurrently or through native APIs cannot be fully checked by this helper. These measures are **not** an OS sandbox, CPU/RAM quota, complete media validation, or proof of zero network egress. Run untrusted media inside an appropriately restricted OS sandbox and use an external supervisor when complete process-tree cleanup is required. The streaming helper inherits the same media and isolation limitations. A real full-episode and resilience gate has not been completed.

## Experimental ASR interface

`autopodcast.speech.asr.transcribe_pcm` connects explicitly supplied, trusted in-process backends to the existing `Transcript` v1.0 contract. It accepts non-empty, plain 16 kHz mono signed 16-bit little-endian PCM bytes up to 64 MiB and expects at most 10,000 `ASRSegment` values with UTF-8 text and ordered, in-range integer-millisecond offsets. Identifiers, individual segment text and total transcript text are length-limited; see the decision document for the limits. It cannot verify the declared audio format. Empty segment sequences are valid for no detected speech. It preserves raw text, allows ordered overlapping segments, and produces empty word metadata with no speaker or cleaned text. It returns an in-memory object without persisting it; invalid input, backend failures and invalid results have separate `ASRError` subclasses.

The X-ASR and Whisper small adapters implement this interface for the [local transcription CLI](#local-transcription-experimental). Default tests inject fakes; the optional faster-whisper benchmark is a separate experiment. The `sherpa` extra pins sherpa-onnx for x86_64 Linux. Additional adapters and terminology hints remain open. See the [ASR interface decision](dev_docs/ASR_INTERFACE.md).

A supplied backend is trusted code and can access the network or other resources; the protocol is not an egress sandbox or cloud-consent gate. Backend exception messages are hidden from ordinary formatted tracebacks but may remain in exception context; do not export exception chains. Real model provisioning and accuracy remain unverified.

## Transcript contract

`autopodcast.speech.transcript.Transcript` validates version 1.0 transcript objects, including unique per-transcript segment IDs and non-negative, ordered integer millisecond timestamps. `Transcript.model_validate_json(...)` accepts JSON, and `Transcript.model_json_schema()` generates its JSON Schema. JSON Schema alone does not express cross-field timestamp order or unique segment IDs: always run the Pydantic validator at ingestion. Word object semantics are not yet defined, but their nested values must be JSON-compatible with finite numbers and string object keys; validation and serialization reject non-finite, cyclic or non-JSON metadata rather than silently changing it. Previously accepted non-finite or Python-only metadata must be corrected before import; there is no persisted-data migration yet. This does not preserve the original lexical representation or arbitrary precision of JSON numbers. The model separates `raw_text` and `cleaned_text`; immutable raw versions and edit history must be enforced by the future persistence layer.

## Subtitle export

Use an existing transcript JSON (up to 8 MiB); no model, audio file or provider is needed. Each command writes one new file, selected by its extension:

```sh
uv run --locked --offline podcast-ai subtitles ./data/transcript.json --output ./data/episode.srt
uv run --locked --offline podcast-ai subtitles ./data/transcript.json --output ./data/episode.vtt
```

The transcript is not modified. Use a trusted, private existing output directory on a hard-link-capable filesystem. Completed files are published atomically without replacing an existing file or symlink. Final-component input symlinks, non-regular files and empty transcripts are rejected. Outputs are independent: a failed SRT export does not prevent a WebVTT attempt or remove any existing file. Cue times come from the transcript's segment bounds, not inferred word or sentence times.

`autopodcast.speech.captions.render_srt(transcript)` and `render_vtt(transcript)` render a validated transcript's **raw** segment text in chronological order without writing files or changing the transcript. They format integer-millisecond timestamps and remove blank lines so transcript text cannot create additional cues. SRT preserves ordinary text, including `&`, without HTML-entity escaping; because SRT has no reliably portable literal-markup escape, it rejects `<` and `>` (including timing arrows) rather than changing or interpreting them. SRT wraps long physical lines to at most 4,000 UTF-8 bytes without splitting a code point or changing cue times. It rejects wrapping that would introduce a blank line and terminate the cue. WebVTT escapes `&`, `<` and `>` and does not apply this wrapping. Both renderers reject braces (`{` and `}`) and backslashes because FFmpeg/libass can consume literal braced text or interpret ASS positioning and escape sequences. They also reject blank or zero-duration cues and unsupported control characters. These checks are a conservative compatibility change: some inputs previously accepted now raise `ValueError`; the original transcript is unchanged. WebVTT can be used for literal angle brackets, but neither format accepts braces or backslashes. FFmpeg/libass rendering tests check literal ampersands and ASS positioning; other players remain unverified. Subtitle output is untrusted content and must not be inserted into HTML without appropriate escaping. The subtitle CLI applies the same cue-rendering rules to the saved JSON.

## Configuration and safety

`.env.example` documents proposed settings only; the application does not load them or implement authorization. Do not treat it as an operational security control. Keep real data, secrets, model weights and exports out of Git. No Codex login, API key, PostgreSQL, Redis, frontend, Docker or GPU is required for the default checks. Codex automation must remain disabled until the spec's consent, billing and account eligibility checks are implemented and verified.

See [CONTRIBUTING.md](CONTRIBUTING.md) before making changes.

## Local speech test datasets

ASCEND provides human-annotated Mandarin, English and code-switched clips for local testing. Run `uv sync --locked --extra test-data` inside the Nix shell, then `make test-data` and `make test-data-verify`. Downloaded data and review decisions stay under the Git-ignored `.test-data/` directory. See the [dataset guide](dev_docs/TEST_DATA.md) for licensing, reproducible selection, review, offline integration tests and the opt-in local ASR benchmark.
