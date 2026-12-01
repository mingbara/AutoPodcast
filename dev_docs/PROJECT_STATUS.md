# Project status

This is the current handoff snapshot, not a substitute for the [specification](Podcast-Intelligence-Project-v2.md), [development strategy](DEVELOPMENT.md), or [verification plan](VERIFICATION.md). **Update this file in every commit**, following [CONTRIBUTING.md](../CONTRIBUTING.md). Describe the change and actual check results; mark unverified work as not run or blocked. Use `git log --oneline` for authoritative commit history rather than trying to include a commit's own hash.

## Where we are

**Phase 0 remains incomplete; an experimental Phase 1 local transcription path is implemented.** The CLI connects content-addressed ingestion, bounded decoding, an injected model-independent ASR interface and non-overwriting transcript JSON publication. The first adapter uses provisioned X-ASR through pinned sherpa-onnx on x86_64 Linux. It is not a production runtime selection or a complete Phase 1 MVP. A local manual summary exchange can now package an existing transcript and validate a complete response against it. The local file workflow can also export a non-overwriting Obsidian-compatible note. A separate CLI command saves SRT or WebVTT from the transcript JSON. Automatic summarization and full vault integration remain open.

## Completed milestones

- **Development bootstrap** (`7aa414f`): pinned Nix shell and Python dependencies, FFmpeg/ffprobe, Ruff, mypy, pytest, CI workflow, CLI `version` command and synthetic audio smoke test. Setup and contribution rules are documented.
- **Transcript contract** (`a57e4c2`): Pydantic v1.0 transcript and segment models; mixed-language JSON round trip, unique segment IDs, non-negative ordered integer millisecond offsets and schema-version checks. Tests cover invalid inputs. Raw and cleaned text are separate fields.
- **Status handoff** (`8ffb80a`): added this snapshot, contributor requirement to update it on every commit, and `AGENTS.md` instructions.
- **Local file ingestion** (`3f0e4bf`): CLI copies a regular local file into a SHA-256-addressed store with a size limit, safe publication and verified reuse. This copies bytes only; it does not validate audio or create an episode record.
- **Ingestion reliability** (`cf1b9e4`): verify an existing hash before allocating a temporary copy; warn on cleanup failure without masking the import result or an earlier error. New imports are hashed again while copying to detect changes.
- **Transcript metadata safety** (`229c693`): reject non-finite and non-JSON word metadata at validation and serialization, including changes made after validation. This tightens schema 1.0 acceptance for previously accepted invalid metadata. No persisted-data migration exists yet.
- **Shared development checks** (`c3ebd1e`): added `./scripts/check` for local development and GitHub Actions, with separate static and test modes for the mandatory independent review workflow in `AGENTS.md`.
- **Commit message format** (`22e3849`): require a bulleted body for every commit and document the format with an example.
- **Makefile checks** (`8c5879d`): replace the check script with `make check` for local development and GitHub Actions; keep separate `make static` and `make test` targets for independent review.
- **Subtitle rendering** (`4725bac`): pure SRT and WebVTT renderers use raw transcript text and millisecond offsets and revalidate mutable models. This produces strings only; it does not persist transcript files or implement ASR.
- **Subtitle literal-text safety** (`1c26715`): SRT preserves literal ampersands instead of writing HTML entities. Both formats conservatively reject braces and backslashes. SRT additionally rejects angle brackets. This is a breaking change for affected inputs, documented in the README.
- **Local speech datasets**: the Phase 0 fixture layer pins ASCEND's official test split, fetches selected Parquet ranges, verifies local WAVs and human references, and tracks human review locally. The optional local Whisper benchmark uses approved fixtures and reports CER, WER, MER and terminology overlap. See the [dataset guide](TEST_DATA.md).
- **Local audio decoding**: `autopodcast.audio.decode_pcm` decodes an open local regular file to bounded in-memory 16 kHz mono PCM using FFmpeg. The experimental CLI uses the streaming `decode_pcm_chunks` variant, a seekable descriptor and a metadata-based duration check; these do not establish completeness. Untrusted inputs still require OS isolation. See [README](../README.md#local-audio-decoding).
- **Audio timeline and failure handling**: FFmpeg retains timestamps and compensates tested gaps and overlaps; synthetic tests cover leading and internal gaps, overlap samples, size limits and compound cleanup failures. Existing derived output for discontinuous media may need regeneration. Timing depends on input timestamps, resampler precision and codec/container behavior; it is not universally verified.
- **Model-independent ASR interface**: a trusted injected backend can return bounded timestamped raw segments that are validated and converted into an in-memory `Transcript` v1.0. The experimental CLI now uses an X-ASR adapter and publishes JSON, but word-level metadata and managed transcript revision history are not provided. See the [ASR interface decision](ASR_INTERFACE.md).

## Verification snapshot

**Phase 1 — disabled single-chunk Codex boundary.** An experimental consent flow and injected fake runner prepare and validate one map result, but the built-in Codex runner always refuses execution. No real provider is enabled by this change; the command cannot verify subscription billing. Map imports now require an existing issued package instead of implicitly creating one. The subprocess helper caps captured file size and cleans its original process group, but it is not an OS sandbox or an aggregate resource limit; descendants can escape the process group. Existing private task storage must remain trusted against concurrent changes.

An offline synthetic network probe used an unprivileged user/network namespace, loopback and a Unix-socket bridge: the probe reached the local bridge and its tested direct IPv4 and IPv6 connections failed. This is a feasibility test, not an enforced provider destination allowlist or complete egress audit. Independent review found non-finite timeouts, unissued map imports, output file cursor bypass, a metadata-heavy chunk limit and a regressed structural-limit test; these were fixed. A re-review found no further actionable findings. The intended dedicated worker account, credential refresh behavior, provider destination restriction, aggregate limits, actual provider compatibility and billing state remain unverified. Live Codex execution stays disabled; no live provider or podcast was called for this change. `make static` passed, 75 targeted tests passed under `PrivateNetwork=yes`, and `make test` and `make check` each passed 370 tests with six deselected under the same setting. See the [boundary decision](CODEX_BOUNDARY.md).

### Previous offline incremental manual map/reduce

**Phase 1 — offline incremental manual map/reduce.** Existing manual tasks can prepare per-chunk packages, validate and persist individual map results, then prepare a single reduce package only after every map revalidates. Final reduce import revalidates against the original transcript and permits only citations included in validated map evidence. Identical map imports are repeatable; other results never overwrite. The direct single-pass summary path remains independent and does not require maps. The format uses the existing non-overlapping, segment-aligned byte chunks and a single 16 MiB-bounded reduce package; it is not token-aware or multi-level. No provider is called, and structural citations do not prove factual support or actual coverage. The summary JSON input boundary now limits list size and total nodes, so previously accepted extremely complex input may be rejected; saved-object limits are checked before publication.

Independent review found a response re-read race, insufficient pre-validation structure bounds, a mismatch between accepted and stored-object limits, and a reduce-package limit that excluded the schema and prompt. These were corrected with tests; re-reviews found no further actionable issues. Map and reduce prompts are separately versioned as `manual-map-1` and `manual-reduce-1`. Atomic directory publication uses Linux `renameat2` without replacement. `make static` passed, 72 targeted summary/export tests passed under `PrivateNetwork=yes`, and both `make test` and `make check` passed 349 tests with six deselected. Synthetic tests cover three chunks, incomplete map gating, invalid and cross-chunk quotes/citations, changed map data, retry, reduce citations outside map evidence, response replacement and existing-directory protection. No real recording, live provider, paid API, real summary quality or full egress audit was run for this change.

### Previous checkpoint sidecar safety and result integrity

**Phase 1 — checkpoint sidecar safety and result integrity.** Replaced the original SQLite checkpoint with version 3: a private identity file and immutable, atomically published per-window files. The new format does not open or delete SQLite journals, WAL or SHM files. Each cached window includes hashes of its PCM and serialized result; a mismatch stops publication. The hashes detect accidental corruption, not deliberate replacement of both data and checksum. Existing SQLite checkpoints are not migrated or changed: use a new directory and restart transcription. Earlier published transcripts are not retroactively checked. A subsequent consented local drill with version 3 on an approximately 207-minute recording killed the process after five saved windows; restart invoked ASR for the remaining 616 windows, and all 621 resulting texts and bounds matched the earlier uninterrupted run. This is one real-process interruption drill, not a power-loss, content-accuracy or complete egress audit.

A previous repair proposal rejected all SQLite sidecars; independent review found this blocked automatic recovery after interruption during a SQLite transaction. That proposal was replaced. Review of the new atomic files found interruption immediately after linking, window privacy and existing public lock issues; these were fixed and a final re-review found no actionable issues. `make static` passed; 41 targeted tests passed under `PrivateNetwork=yes`, including synthetic process termination immediately before and after real links, result corruption, old SQLite/journal preservation, file privacy, and non-overwrite. `make test` and `make check` each passed 345 tests, six deselected. No real recording or real-model interruption test was run on the new format. An earlier controlled 207-minute recording interruption/resume was performed with the old SQLite format; it does not establish recovery for this new format. Power-loss recovery, malicious tampering and full egress remain unverified.

### Previous optional local ASR checkpoint

**Phase 1 — optional local ASR checkpoint.** `transcribe --checkpoint` records per-window results in a private SQLite file keyed by audio SHA-256, backend identity and decoding/window contract. Resume decodes from the beginning, verifies each PCM window hash, validates stored segments, skips completed ASR windows and publishes JSON only after decoding finishes. This is single-writer local restart, not a durable queue, an OS sandbox or a power-loss guarantee. It is opt-in and does not change transcript JSON. The checkpoint contains private raw text and must live in a dedicated trusted directory.

Independent reviews found sidecar/input collisions, pre-existing file permissions, a window size mismatch, an audio-store/output collision, hardlinked checkpoint locking, missing identity and unrelated SQLite sidecar collisions. These were fixed with regression tests; final re-review found no actionable issues. `make static` passed after formatting/type repairs. 46 targeted tests passed; one kills a synthetic 45-second fake-ASR process during the second window and confirms a restart skips the first window and matches an uninterrupted run's segments. Under `PrivateNetwork=yes`, `make test` and `make check` each passed 350 tests, six deselected. No real model, personal recording, real long-episode interruption, power-loss, full egress or hosted CI test was run for this change. Earlier local long-recording trials included a consented approximately 207-minute recording run to completion without a measured transcription-process OOM; interruption recovery remains unverified on it.

### Previous long SRT lines and start of hand notes

**Phase 1 — long SRT lines and the start of hand notes.** Reproduced FFmpeg 8.0's invalid UTF-8 error on a 4,114-byte synthetic SRT line and reproduced the unnecessary note version with the new regression against the previous code. The SRT renderer now inserts line breaks at UTF-8 code-point boundaries within each cue (4,000 bytes per physical line), keeps cue times unchanged, and rejects wrapping that would create blank lines. WebVTT is unchanged. Note comparison stops at the `我的筆記` heading with a line-boundary check; initial note bytes retain their existing layout, and editing a generated heading still versions the note.

`make static` passed. Independent review of a sanitized source/diff copy found no actionable issues. The 74 targeted tests passed, including actual FFmpeg decoding and re-encoding of the exported SRT with complete Chinese and emoji text and both cue timings, and unchanged existing note bytes when writing directly below the hand-notes heading. `make test` and `make check` each passed 328 tests (six deselected) under `PrivateNetwork=yes`. No personal vault, other subtitle player, Obsidian app, real episode or external service was used.

### Previous local subtitle-file export

**Phase 1 — local subtitle-file export.** `podcast-ai subtitles` reads a bounded existing transcript JSON and publishes one SRT or WebVTT file without invoking ASR or overwriting any existing path. Both formats use the existing text-safety rules and transcript segment times. The transcript remains unchanged; paths and formats are independent. The summary and transcription paths retain their existing boundary behavior through shared JSON input and file publication helpers.

`make static` passed; independent review of a sanitized source/diff copy found no actionable issues. Under `PrivateNetwork=yes`, 125 targeted tests passed, including FFprobe checks of timestamps and durations on actual CLI outputs, non-overwrite and write-failure paths, malformed inputs, and both formats in the synthetic WAV → fake ASR → manual summary → note flow. `make test` and `make check` each passed 322 tests (six deselected). The installed CLI also exported both formats from the tracked transcript fixture, and FFprobe read a start of 1.500 s and duration of 6.700 s for each. No private recording, model, real dataset gate, external provider, other subtitle player, or full real episode was used for this change.

### Previous local Obsidian note export

**Phase 1 — local Obsidian note export.** `podcast-ai export` revalidates the saved manual summary and evidence against the retained manifest and the original transcript bytes. The note includes frontmatter, same-note citation links, segment ranges, original excerpts and a separate hand-notes section. A matching generated prefix is reused; generated edits result in a versioned sibling, never replacement or automatic merging. Unknown metadata stays empty. There is no schema migration or vault indexing.

`make static` passed after correcting a test type error. Independent review from a read-only source/diff copy without private data found no actionable items. All 64 targeted export and summary tests passed, including a synthetic WAV → real FFmpeg/fake ASR → manual summary → note CLI flow, property parsing, Markdown escaping, citation targets, reruns with hand edits, changed prefix, invalid evidence, symlink/traversal and simulated publication failure. `make test` and `make check` each passed 305 default tests (six deselected) under systemd `PrivateNetwork=yes`. The Obsidian app, personal vault, real model, live provider, actual full episode, three-hour resilience and checkpoint recovery were not tested for this change. CommonMark rendering and the generated Obsidian link syntax were checked offline, not in Obsidian itself.

### Previous core summary contract hardening

**Phase 1 — core summary citations and Unicode input.** Reproduced the earlier CLI publishing a free-text TL;DR with an unknown ID despite valid key points, and printing a `UnicodeEncodeError` for escaped unpaired surrogates in either raw text or speaker. Manual schema 2.0 / prompt `manual-2` now requires each paragraph of all three core sections to carry resolvable segment IDs. All summary exchange JSON keys and values are checked for well-formed Unicode before model validation. Transcript schema 1.0 is unchanged. Old tasks must be prepared anew and their responses supplied with citations; existing results are not rewritten or revalidated. Structural validation does not establish semantic support for claims.

`make static` passed. Independent review of a read-only source/diff copy without cached or private data found no actionable issues. All 66 targeted summary/media tests passed. A separate installed-CLI run rejected free text and unknown structural IDs in each core section, then accepted a corrected response with the local 1500–8200 ms bounds. Both malformed Unicode prepare cases exited 1 without a traceback, payload or task store. `make test` and `make check` each passed 291 default tests (six deselected) under `PrivateNetwork=yes`. No live summary provider, model, or real dataset gate was run for this change; safe note export remains open.

### Previous local manual summary exchange

**Local manual summary exchange (Phase 1).** `summary prepare` writes a versioned manifest, segment-aligned JSONL, local prompt and derived summary schema. `summary import` binds the response to the original file hash and the retained task, checks declared chunk coverage, cited IDs and normalized quotes, then records locally derived segment bounds without overwriting existing results. This does not verify claims, prove actual coverage or run a provider. The 25 new synthetic CLI tests passed, including mismatched citations, changed inputs and no-publication paths. A separate installed-CLI run on the tracked bilingual fixture rejected a wrong quote, then accepted the corrected quote on retry with local bounds of 1500–8200 ms and byte-identical source. `make static` passed before independent review; the reviewer reported no actionable findings. `make test` and `make check` each passed 266 tests (six deselected) under `PrivateNetwork=yes`. The reviewer separately reported an unfiltered run with 270 passes and two optional integration failures due to missing model/consent prerequisites; this was not required or repeated and is not an ASR acceptance result. That invocation can read cached non-rejected ASCEND samples including pending samples. Future reviews should use a checkout without cached/private data and only explicit default targets. No live summary provider, private podcast summary, egress audit, or note export was tested.

### Previous media completeness and seekable input

**Media completeness and seekable input.** The streaming transcription path compares decoded PCM duration against ffprobe's first-audio-stream duration when present, and refuses publication on a substantial shortfall. Missing duration is explicitly reported as unavailable; metadata can be wrong or estimated, so this is not proof of completeness. FFmpeg and ffprobe now use an inherited seekable descriptor with the `fd` protocol whitelist. Independent review identified an overly broad short-file tolerance, zero-duration metadata handling and missing successful-zero-PCM coverage; these were fixed and a separate re-review reported no further actionable findings. `make static` passed; 80 targeted media/audio/transcription tests passed; `make test` and `make check` each passed 241 tests with six deselected. Synthetic tests cover truncated MP3 including a failure after an earlier window, default M4A, missing or invalid duration, probe timeout, zero PCM and playlist isolation. No real model, user recording, full-episode, three-hour, checkpoint-recovery or egress-audit test was run for this change. Cached-dataset integration was not run because its fixture loop includes pending recordings outside the approved scope.

### Previous streaming local transcription

**Streaming local transcription.** The CLI now decodes and transcribes in bounded windows; full-recording PCM is not retained in memory. The original 64 MiB `decode_pcm` and per-call ASR limits remain unchanged. Independent review identified missing post-callback timeout checks and callback `OSError` misclassification; both were fixed with tests, and a separate re-review reported no actionable findings. `make static` passed; 64 targeted streaming/audio/transcription tests passed; both `make test` and `make check` passed 225 tests with six deselected. A synthetic recording larger than 64 MiB of decoded PCM completed using a fake backend, with bounded per-window input and consistent IDs and offsets. The consent-gated real X-ASR CLI smoke test passed under systemd `PrivateNetwork=yes`; its 20 segment texts and window bounds matched the previous local run. This is not a long real-episode, resilience, accuracy or complete egress gate. The cached-dataset integration gate was not run: its current fixture loop processes all non-rejected clips, including pending clips outside the user's approved scope. No new package or model was downloaded.

### Previous experimental local transcription

**Experimental local transcription.** `make static` passed after fixing initial formatting/type-check findings. Independent review requested a consent-gated opt-in real-model smoke test; it was added. Later reviews identified historical status wording and unclear model-hash documentation; both were corrected. Separate re-reviews reported no remaining actionable findings. `make test` and `make check` each passed 208 tests, with six deselected. A real X-ASR CLI smoke test passed on a consented local recording and locally provisioned model with systemd `PrivateNetwork=yes`; its first run failed because systemd did not pass `LD_LIBRARY_PATH`, and passed after propagating it. A separate CLI run generated 20 JSON segments; all 20 texts and window bounds matched the earlier local fixed-window exploratory output. This is not an independent accuracy test, full-episode acceptance or a complete egress audit. The experiment used already downloaded model and runtime artifacts; no new model or package was downloaded. `nix develop --offline` attempted to rebuild missing Nix dependencies and fixed-output sources failed; checks instead used the existing local tools under `PrivateNetwork=yes`. The new optional sherpa lock entries contain PyPI URLs and the previously verified wheel hashes; `uv lock --check --offline` passed. A fresh offline `uv sync --extra sherpa --find-links` failed because registry artifacts were not in uv's cache; a separate fresh environment imported locally installed verified wheels with `uv run --no-sync`, but a clean offline registry-based extra sync remains blocked.

### Previous model-independent ASR interface checks

The model-independent ASR interface was checked on x86_64 Linux in the pinned Nix shell.

| Check | Result |
|---|---|
| Synthetic ASR tests | 36 passed, including mixed-language JSON round-trip, empty results, PCM/identifier/text limits, invalid timestamps and sanitized formatted backend errors. A synthetic WAV passed through the real FFmpeg decoder into a fake backend. |
| `make static`, `make test`, `make check` | Static checks passed. Both default test runs passed 197 tests, with five dataset/benchmark tests deselected. |
| Independent review | Identified overridable PCM lengths, unbounded result text and Python exception-context privacy. Exact-byte and text limits were added; traceback-only sanitization and the remaining context risk were documented. Final re-review reported no actionable findings. |
| Not run / limitations | Cached fixture integration, model-based ASR, ASR accuracy, GPU and cloud tests were not run for that interface milestone. The protocol trusts the injected backend; it does not enforce OS-level egress restrictions or verify PCM format. At that point no real model or transcription CLI had been provided. |

### Previous audio timeline and failure-handling checks

The audio timeline and failure-handling follow-up was checked on x86_64 Linux in the pinned Nix shell.

| Check | Result |
|---|---|
| Synthetic audio | 40 targeted tests passed. Generated Matroska tests cover a 0.5 s internal gap and leading offset, a 40 ms gap, overlapping timestamps and the decoded output limit. The overlap test checks sample content against a continuous baseline. |
| Failures and privacy | Tests cover deferred file opening, runtime I/O and compound cleanup failures, caller exception isolation, sanitized exception tracebacks, and redacted integration failure paths. Timeout covers the decode phase only; blocked OS calls and cleanup require an external supervisor for a hard whole-call deadline. |
| `make static`, `make test`, `make check` | Static checks passed. Both default test runs passed 161 tests, with five dataset/benchmark tests deselected. |
| `make test-integration` | Four tests passed. On Linux the cached non-rejected fixtures now compare `decode_pcm` against the existing preprocessing output; synthetic failure cases verify redacted errors. |
| Independent review | Separate reviews identified primary/cleanup exception masking, caller exception contamination, insufficient overlap assertions, traceback and test-output privacy, and a non-Linux test assumption. Repairs were tested and independently re-reviewed; the final review found no concrete actionable defects. |
| Remaining limitations | Timestamp fidelity across all codecs, sub-millisecond discrepancies, FFmpeg memory/CPU isolation, full-episode handling and hard end-to-end deadlines remain unverified. Model-based ASR, GPU and cloud tests were not run. |

### Previous local audio decoding checks

The local audio decoding helper was checked on x86_64 Linux in the pinned Nix shell.

| Check | Result |
|---|---|
| Targeted audio tests | 22 passed, including actual FFmpeg PCM output, invalid media, limits, process cleanup, SIGCHLD and synthetic truncated-WAV behavior. An aligned truncated WAV was accepted; decoding does not prove completeness. |
| `make static`, `make test`, `make check` | Static checks passed. Both full default test runs passed 143 tests, with two dataset/benchmark tests deselected. |
| Independent review | Multiple separate reviews identified decode-error handling, timeout bounds, platform support, incomplete WAV detection, SIGCHLD/reaping races and cleanup-test hazards. Repairs and explicit limitations were re-reviewed; the final review found no actionable findings. |
| Real fixtures | `make test-integration` passed for cached non-rejected fixtures. Separately, three human-approved samples spanning all language groups decoded with the new helper and matched recorded duration within 0.01 seconds. No transcription was run. |
| Limitations | Linux only; in-memory output and non-seekable input are not a full-episode service. Decoder success is not a completeness guarantee; resource isolation, egress audit and escaped-descendant cleanup need external OS controls. Default SIGCHLD flags and exclusive child reaping are a caller requirement. Live ASR, GPU and cloud tests were not run. |

### ASCEND fixture milestone checks

The ASCEND workflow was checked on x86_64 Linux in the pinned project Nix shell.

| Check | Result |
|---|---|
| ASCEND download and integrity | 20 mixed, five Mandarin and five English clips. 202.29 seconds of mono 16 kHz WAV and 6,477,221 payload bytes. The initial successful run consumed 46,631,287 HTTP response-body bytes. The initial run had all 30 samples pending human review; later reviews are recorded only in the local ignored manifest. |
| Repeat, offline and repair | Dry-run, repeat download, verification and offline reuse left the lock and manifest hashes unchanged. Repeat download read zero network bytes. A disposable text-only repair restored the reference byte-for-byte after reading 72,520 response-body bytes. Managed cleanup passed in that workspace. |
| `make static`, `make test`, `make check` | Ruff and mypy passed. Both default test runs passed 121 tests with two real-fixture tests deselected. |
| `make test-integration` | Passed. Ingested and preprocessed the 30 cached WAVs with FFmpeg and verified duration and fixture integrity. |
| Independent review | Fixed cleanup ownership, bounded replacement reads, interrupted selection changes, custom lock recovery, rejected-fixture filtering, CLI review routing and quota reporting, and the multilingual model gate. The separate re-review found no remaining actionable issues. |
| Git exclusion | The dataset root and representative audio and reference paths match the ignore rule. The index has no dataset entries. |
| `make test-e2e` | Explicit invocation stopped at the human-review gate. No ASR or external provider ran. A provisioned multilingual local model is also required. |
| CS-Dialogue and long-form evaluation | Optional command reported the absence of an independently accessible aligned long-audio index. No archive or excerpts were downloaded. Summary and diarization evaluation remain blocked. |

### Previous checks

The subtitle literal-text fixes were checked on x86_64 Linux in the project Nix development shell.

| Check | Result |
|---|---|
| `make static` | Passed before independent review and after both review-driven repairs |
| Independent review | Found an ASS override bypass and then an FFmpeg filter-path portability issue. Rejected braces/backslashes, added regression coverage and switched the test to a controlled basename. Final separate re-review found no actionable issues |
| `make test` and `make check` | Both passed all 93 offline tests. FFmpeg/libass rendered literal ampersands and demonstrated the ASS positioning bypass using synthetic SRT |
| Project documentation links | Relative links checked locally |
| Hosted GitHub Actions, other subtitle players, real ASR, GPU, live Codex and full episode | Not run for this change |

For the initial subtitle renderer, `make static`, `make test` and `make check` passed with 71 tests. Its separate review missed the reported FFmpeg/libass literal-ampersand and ASS-override behavior, which was corrected in the subtitle follow-up.

For the Makefile checks, `make static`, `make test` and `make check` passed in a fresh temporary Python environment; 56 tests passed. Independent review found a `--keep-going` ordering issue, which was fixed and independently re-reviewed. GNU Make was confirmed available from the pinned Nix shell.

For the commit message format update, relative links, the example and diff whitespace passed checks in the project Nix development shell. The Python suite was not run for this documentation-only change.

For the shared check entry point, all local gates ran in the project Nix development shell with `nix develop --offline`.

| Check | Result |
|---|---|
| `uv sync --locked --offline --check` | Passed. The existing environment matched the lock |
| `./scripts/check static` | Passed Ruff format and lint and mypy |
| Independent agent review | Passed. The reviewer found no actionable issues in the final implementation |
| `./scripts/check test` and `./scripts/check` | Both passed 57 tests after one repair. The first test run failed because the test stub read the wrong argument. Seven tests cover check selection, invalid arguments and failure propagation |
| Project documentation links | Relative links checked locally |
| GitHub Actions, real ASR, GPU, live Codex and full episode | Not run for this change; not established as passing |

The optional `faster-whisper` package previously installed and imported on x86_64 Linux; an import is **not** a transcription benchmark. The tests block Python sockets by default, not subprocess network access. The GitHub Actions workflow exists but has not been verified by a hosted run.

## Open work and limitations

- **Phase 0 — incomplete:** a local inventory showed x86_64, AMD Ryzen 7 6800H, about 13 GiB RAM, NixOS 26.11 and about 181 GB free disk; GPU/VRAM capability and target hardware suitability are not verified. Establish a consented benchmark set and compare ASR options; perform a real full-episode transcription and verify timestamps. Verify current Codex terms, subscription authentication, non-interactive JSON output and billing before enabling automation. No live authorization or paid API use has been established.
- **Phase 1 — started, not complete:** the experimental CLI persists one non-overwriting JSON transcript and stores the source audio. It streams fixed 20-second windows with a 12-hour total PCM cap; the transcript remains bounded in memory. It has no model selection, terminology prompting, persisted episode metadata or revision history. Its duration comparison cannot guarantee media completeness; the current checkpoint format has one real-process interruption drill but no power-loss verification, it does not clean temporary files after a crash, and it does not provide automated summarization. Manual preparation, incremental single-level map/reduce, complete-response evidence checks and local single-note export exist, but not multi-level reduce, full vault sync or persistent provider jobs. Separate SRT/WebVTT export rejects braces/backslashes and SRT rejects angle brackets; behavior in players other than FFmpeg remains unverified. Storage assumes private trusted directories and a hard-link-capable filesystem.
- Published transcript JSON is not overwritten by this CLI, but general transcript immutability, revision history and managed transcript persistence are **not implemented**. Word-level semantics are unspecified; non-JSON or non-finite metadata is rejected. Cross-field and metadata constraints require Pydantic validation in addition to JSON Schema. `.env.example` lists proposed settings; application code does not yet load or enforce them.
- RSS and persistent workers (Phase 2), private web UI (Phase 3), diarization/local-provider quality work (Phase 4), and RAG/production operations (Phase 5) have not been implemented. Do not require these services for the default test suite.

## Recommended next steps

1. With explicit consent, exercise checkpoint interruption and resume on a real long recording, then verify subtitle usability and citation alignment. Do not enable cloud transfer or paid-provider fallback without the spec's explicit gates.
2. Improve long-audio processing and boundary handling without fabricating word timestamps. Add explicit model selection and terminology support only after their contracts and behavior are validated; preserve raw output.
3. Complete the consented model/full-episode, long-audio resilience and egress gates, and separately verify Codex eligibility before an explicitly authorized smoke test. Streaming PCM and the in-memory helper are not sandboxes.
