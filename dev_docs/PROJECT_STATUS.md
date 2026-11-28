# Project status

This is the current handoff snapshot, not a substitute for the [specification](Podcast-Intelligence-Project-v2.md), [development strategy](DEVELOPMENT.md), or [verification plan](VERIFICATION.md). **Update this file in every commit**, following [CONTRIBUTING.md](../CONTRIBUTING.md). Describe the change and actual check results; mark unverified work as not run or blocked. Use `git log --oneline` for authoritative commit history rather than trying to include a commit's own hash.

## Where we are

**Early bootstrap / Phase 0, with Phase 1 local ingestion and contract work underway.** The development environment, local content-addressed storage, transcript contract and reproducible ASCEND fixture management exist. An experimental model-independent ASR interface uses fake backends in tests; production ASR and summarization are still open. The ASR runtime choice is under reassessment: evaluate sherpa-onnx alongside the existing faster-whisper benchmark before choosing an adapter or whether to keep the current interface. Roadmap exit gates remain open.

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
- **Local audio decoding**: `autopodcast.audio.decode_pcm` decodes an open local regular file to bounded in-memory 16 kHz mono PCM using FFmpeg. It is not connected to the CLI or ASR. Non-seekable inputs can reject some valid containers; untrusted inputs still require OS isolation. See [README](../README.md#local-audio-decoding).
- **Audio timeline and failure handling**: FFmpeg retains timestamps and compensates tested gaps and overlaps; synthetic tests cover leading and internal gaps, overlap samples, size limits and compound cleanup failures. Existing derived output for discontinuous media may need regeneration. Timing depends on input timestamps, resampler precision and codec/container behavior; it is not universally verified.
- **Model-independent ASR interface**: a trusted injected backend can return bounded timestamped raw segments that are validated and converted into an in-memory `Transcript` v1.0. Tests use a fake backend only; no model, word-level metadata, transcript persistence or CLI integration is provided. See the [ASR interface decision](ASR_INTERFACE.md).

## Verification snapshot

**Documentation-only backend reassessment:** reviewed the official sherpa-onnx project and Whisper/SenseVoice documentation and checked local dependency declarations and relative documentation links. No application behavior or dependency lock changed. Python tests and independent code review were not run for this documentation-only update. Sherpa-onnx installation, model download, local ASR, performance and egress testing remain not run; selecting a runtime remains open. See [evaluation plan](ASR_INTERFACE.md#backend-reassessment-sherpa-onnx-candidate).

### Previous model-independent ASR interface checks

The model-independent ASR interface was checked on x86_64 Linux in the pinned Nix shell.

| Check | Result |
|---|---|
| Synthetic ASR tests | 36 passed, including mixed-language JSON round-trip, empty results, PCM/identifier/text limits, invalid timestamps and sanitized formatted backend errors. A synthetic WAV passed through the real FFmpeg decoder into a fake backend. |
| `make static`, `make test`, `make check` | Static checks passed. Both default test runs passed 197 tests, with five dataset/benchmark tests deselected. |
| Independent review | Identified overridable PCM lengths, unbounded result text and Python exception-context privacy. Exact-byte and text limits were added; traceback-only sanitization and the remaining context risk were documented. Final re-review reported no actionable findings. |
| Not run / limitations | Cached fixture integration, model-based ASR, ASR accuracy, GPU and cloud tests were not run for this interface. The protocol trusts the injected backend; it does not enforce OS-level egress restrictions or verify PCM format. No real model or transcription CLI is provided. |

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
- **Phase 1 — started, not complete:** the CLI can ingest and hash local files, and in-memory SRT/VTT rendering exists. It does not yet validate playable media, persist episode metadata or transcript artifacts, clean temporary files after a crash, or provide a CLI-integrated audio preprocessing service, real ASR adapter, summary task/package, Codex or manual provider, evidence validation, or Markdown/Obsidian export. Both formats currently reject braces/backslashes and SRT rejects angle brackets; behavior in players other than FFmpeg remains unverified. Storage assumes a trusted private data directory and hard-link-capable filesystem.
- Transcript raw-text immutability, revision history and persistence are **not implemented**. Word-level semantics are unspecified; non-JSON or non-finite metadata is rejected. Cross-field and metadata constraints require Pydantic validation in addition to JSON Schema. `.env.example` lists proposed settings; application code does not yet load or enforce them.
- RSS and persistent workers (Phase 2), private web UI (Phase 3), diarization/local-provider quality work (Phase 4), and RAG/production operations (Phase 5) have not been implemented. Do not require these services for the default test suite.

## Recommended next steps

1. Evaluate sherpa-onnx and the existing faster-whisper benchmark for local runtime/model compatibility, timestamp fidelity, quality, CPU resources, packaging and licensing using the [ASR evaluation plan](ASR_INTERFACE.md#proposed-evaluation-and-decision-gates). Obtain explicit permission before required package or model downloads; no audio or transcripts may be uploaded without scoped consent. Decide whether the existing protocol is useful only after evaluating overlap.
2. Complete Phase 0's consented hardware/ASR benchmark and full-episode gate, and separately verify Codex eligibility before an explicitly authorized smoke test. Treat unavailable hardware, consent or account eligibility as a blocker, not a pass.
3. Complete isolated media validation and scalable FFmpeg preprocessing, then integrate the selected local runtime in separate coherent Phase 1 milestones. The current in-memory helper is not a sandbox or full-episode solution. Keep test fixtures synthetic or appropriately licensed.
4. Continue toward transcript artifacts, validated summary packages and safe export; do not enable cloud transfer or paid-provider fallback without the spec's explicit gates.
