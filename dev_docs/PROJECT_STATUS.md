# Project status

This is the current handoff snapshot, not a substitute for the [specification](Podcast-Intelligence-Project-v2.md), [development strategy](DEVELOPMENT.md), or [verification plan](VERIFICATION.md). **Update this file in every commit**, following [CONTRIBUTING.md](../CONTRIBUTING.md). Describe the change and actual check results; mark unverified work as not run or blocked. Use `git log --oneline` for authoritative commit history rather than trying to include a commit's own hash.

## Where we are

**Early bootstrap / Phase 0; Phase 1 local ingestion and contract work have started.** The development environment, local content-addressed file storage and a transcript data contract exist. This is not yet a usable podcast-processing application. No roadmap exit gate has been met.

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
- **Subtitle literal-text safety** (this change): SRT preserves literal ampersands instead of writing HTML entities. Both formats conservatively reject braces and backslashes; SRT additionally rejects angle brackets. This is a breaking change for affected inputs, documented in the README.

## Verification snapshot

The subtitle literal-text fixes were checked on x86_64 Linux in the project Nix development shell.

| Check | Result |
|---|---|
| `make static` | Passed before independent review and after both review-driven repairs |
| Independent review | Found an ASS override bypass and then an FFmpeg filter-path portability issue. Rejected braces/backslashes, added regression coverage and switched the test to a controlled basename. Final separate re-review found no actionable issues |
| `make test` and `make check` | Both passed all 93 offline tests. FFmpeg/libass rendered literal ampersands and demonstrated the ASS positioning bypass using synthetic SRT |
| Project documentation links | Relative links checked locally |
| Hosted GitHub Actions, other subtitle players, real ASR, GPU, live Codex and full episode | Not run for this change |

### Previous checks

For the initial subtitle renderer, `make static`, `make test` and `make check` passed with 71 tests. Its separate review missed the reported FFmpeg/libass literal-ampersand and ASS-override behavior, which was corrected in the current change.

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
- **Phase 1 — started, not complete:** the CLI can ingest and hash local files, and in-memory SRT/VTT rendering exists. It does not yet validate playable media, persist episode metadata or transcript artifacts, clean temporary files after a crash, or provide an audio preprocessing service, real ASR adapter, summary task/package, Codex or manual provider, evidence validation, or Markdown/Obsidian export. Both formats currently reject braces/backslashes and SRT rejects angle brackets; behavior in players other than FFmpeg remains unverified. Storage assumes a trusted private data directory and hard-link-capable filesystem.
- Transcript raw-text immutability, revision history and persistence are **not implemented**. Word-level semantics are unspecified; non-JSON or non-finite metadata is rejected. Cross-field and metadata constraints require Pydantic validation in addition to JSON Schema. `.env.example` lists proposed settings; application code does not yet load or enforce them.
- RSS and persistent workers (Phase 2), private web UI (Phase 3), diarization/local-provider quality work (Phase 4), and RAG/production operations (Phase 5) have not been implemented. Do not require these services for the default test suite.

## Recommended next steps

1. Complete and record Phase 0's hardware/ASR benchmark and the separately authorized Codex eligibility/smoke test. Treat unavailable hardware, consent or account eligibility as a blocker, not a pass.
2. Add isolated media validation and FFmpeg preprocessing, then a testable ASR adapter in separate coherent Phase 1 milestones. Keep test fixtures synthetic or appropriately licensed.
3. Continue toward transcript artifacts, validated summary packages and safe export; do not enable cloud transfer or paid-provider fallback without the spec's explicit gates.
