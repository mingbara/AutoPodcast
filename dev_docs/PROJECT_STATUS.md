# Project status

This is the current handoff snapshot, not a substitute for the [specification](Podcast-Intelligence-Project-v2.md), [development strategy](DEVELOPMENT.md), or [verification plan](VERIFICATION.md). **Update this file in every commit**, following [CONTRIBUTING.md](../CONTRIBUTING.md). Describe the change and actual check results; mark unverified work as not run or blocked. Use `git log --oneline` for authoritative commit history rather than trying to include a commit's own hash.

## Where we are

**Early bootstrap / Phase 0; Phase 1 contract work has started.** The development environment and a transcript data contract exist. This is not yet a usable podcast-processing application. No roadmap exit gate has been met.

## Completed milestones

- **Development bootstrap** (`7aa414f`): pinned Nix shell and Python dependencies, FFmpeg/ffprobe, Ruff, mypy, pytest, CI workflow, CLI `version` command and synthetic audio smoke test. Setup and contribution rules are documented.
- **Transcript contract** (`a57e4c2`): Pydantic v1.0 transcript and segment models; mixed-language JSON round trip, unique segment IDs, non-negative ordered integer millisecond offsets and schema-version checks. Tests cover invalid inputs. Raw and cleaned text are separate fields.
- **Status handoff** (this change): added this snapshot, contributor requirement to update it on every commit, and `AGENTS.md` instructions; no processing functionality changed.

## Verification snapshot

For the status handoff, run in the Nix shell with `uv run --locked --offline`:

| Check | Result |
|---|---|
| `ruff format --check .` | Passed |
| `ruff check .` | Passed |
| `mypy` | Passed |
| `pytest -m 'not live and not benchmark and not services'` | Passed: 19 tests |
| Project documentation links | Relative links checked locally |
| GitHub Actions, real ASR, GPU, live Codex and full episode | Not run for this change; not established as passing |

The optional `faster-whisper` package previously installed and imported on x86_64 Linux; an import is **not** a transcription benchmark. The tests block Python sockets by default, not subprocess network access. The GitHub Actions workflow exists but has not been verified by a hosted run.

## Open work and limitations

- **Phase 0 — incomplete:** inventory target hardware and disk; establish a consented benchmark set and compare ASR options; perform a real full-episode transcription and verify timestamps. Verify current Codex terms, subscription authentication, non-interactive JSON output and billing before enabling automation. No live authorization or paid API use has been established.
- **Phase 1 — started, not complete:** no file ingestion, hashing/storage workflow, audio preprocessing service, real ASR adapter, SRT/VTT generation, summary task/package, Codex or manual provider, evidence validation, or Markdown/Obsidian export exists. The CLI currently only exposes `version`.
- Transcript raw-text immutability, revision history and persistence are **not implemented**. Word-level object contents are not validated, and cross-field constraints require Pydantic validation in addition to JSON Schema. `.env.example` lists proposed settings; application code does not yet load or enforce them.
- RSS and persistent workers (Phase 2), private web UI (Phase 3), diarization/local-provider quality work (Phase 4), and RAG/production operations (Phase 5) have not been implemented. Do not require these services for the default test suite.

## Recommended next steps

1. Complete and record Phase 0's hardware/ASR benchmark and the separately authorized Codex eligibility/smoke test. Treat unavailable hardware, consent or account eligibility as a blocker, not a pass.
2. Implement a small Phase 1 local-file ingestion milestone with safe file handling, SHA-256 and tests; then add FFmpeg preprocessing and a testable ASR adapter in separate coherent milestones. Keep test fixtures synthetic or appropriately licensed.
3. Continue toward transcript artifacts, validated summary packages and safe export; do not enable cloud transfer or paid-provider fallback without the spec's explicit gates.
