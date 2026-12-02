# Verification plan

Use with the [development strategy](DEVELOPMENT.md). This plan turns [spec §§17–18](Podcast-Intelligence-Project-v2.md) into gates. Initial CLI and FFmpeg smoke tests exist; the remaining suites below are required as the corresponding code lands.

## What runs when

| Gate | Trigger | Environment and pass criterion |
|---|---|---|
| Default Python checks | Every code, dependency or verification tooling change | In a clean locked environment, `make check` passes Ruff format and lint, mypy and the default pytest suite. Run `make static` before independent review and `make test` afterward. Configure mypy to check typed application boundaries and flag untyped definitions in new code. Do not waive errors globally to pass CI. |
| Offline CLI integration | Every CLI/pipeline change; part of default suite | Temporary directories, SQLite, real FFmpeg on a tiny fixture, deterministic fake ASR and fake summary worker. Assert artifact contents, persisted states and repeatability, not just exit status. No model downloads, external feeds, subscription or API keys. |
| Service integration (`services`) | When server changes affect migrations, RSS, queue, API or worker behavior | Disposable Postgres/Redis and controlled local test endpoints; run explicitly with `uv run --locked pytest --force-enable-socket -m services`. Verify actual constraints, lease recovery, auth and migrations. No connections to private user services. |
| Live compatibility (`live`) | Before enabling a supervised Codex call or worker automation and when changing provider CLI, auth or schema integration | Explicitly authorized synthetic run on the intended operator account for supervised calls, or intended dedicated worker account for worker automation; never on an untrusted PR. Confirm subscription login, supported flags, schema-valid output and no paid provider. The operator must confirm account-side billing settings; the CLI cannot verify them. Stop if identity or billing mode is uncertain. |
| Cached real dataset (`dataset`) | Changes to fixture management or compatibility, when fixtures are available | Run `make test-integration` explicitly with pre-existing fixtures. Check lock and manifest integrity, source audio ingestion and FFmpeg preprocessing without sockets. Missing fixtures fail the explicit command. |
| ASR and resilience (`benchmark`) | Phase exit, model/driver changes, or before release | Run on recorded hardware with provisioned weights. Keep a reference set and comparable metrics. Long recordings and failure drills are separate from the per-change suite. |
| UI checks | Starting with web milestone | Install locked frontend dependencies; require format/lint, TypeScript checks, unit/component tests and a browser flow covering playback, timestamp navigation, job status and manual import. |

Place tests under `tests/{unit,integration,e2e,fixtures}/` as needed. Separate **markers** by required resources, not by file size. Live tests require both `--run-live` and `--cloud-consent` and must verify consent for the specific fixture/provider. Python sockets are blocked by default by pytest-socket; service and authorized live runs must explicitly pass `--force-enable-socket`. This is not an OS-level egress sandbox and cannot block subprocesses, so tests must still avoid unapproved calls. A docs-only change needs working relative links and accurate procedures, not a live model run.

## Regression cases to implement

| Boundary | Cases and observable assertions |
|---|---|
| Input → audio | Hash a known short fixture; verify mono 16 kHz PCM and preserved timeline. Reject oversized/invalid files. Interrupted download must not promote a partial file or mark a stage successful. |
| Transcript → summary package | Versioned manifest includes episode, transcript hash and expected chunks. Reject malformed/oversized JSON, wrong task/episode/hash, unknown segments, or a quote not found in its cited text. Missing chunks never become complete. Derive timestamps locally from segment IDs. |
| Provider → job state | Without consent, assert **zero subprocess launches**. Simulate expired login, quota limit, timeout, malformed response, stale output and transient failure. Assert the specific status, bounded retries, sanitized logs, preserved checkpoints and no paid fallback. Test timeout/cancellation against a harmless local child process, not the real provider. |
| Summary → export | Parse frontmatter and verify required IDs, hash, language and citations. Repeat export without duplicating content; preserve hand edits. Reject writes outside the configured export root; failed writes leave the old file intact. |
| RSS → queue (Phase 2) | Conditional fetch and duplicate/missing GUID cases create at most one job per episode/input. Block prohibited addresses and redirects before fetch. Exercise with controlled fixtures and injected transports, not public feeds. |
| Worker → storage | Restart after an interrupted stage. Verify no rerun of completed matching stages; changed inputs invalidate stale results. Test disk limits, concurrent claims and reuse of validated chunks. |
| UI / API (Phase 3) | Exercise authenticated and unauthorized requests, ownership checks, safe rendering, JSON size limits, SSE status and audio range requests; surface actionable validation errors without secrets. |

## Phase 1 offline acceptance

Run `uv run --locked --offline pytest -q tests/integration/test_phase1_offline.py` to check the full local handoff. It uses a generated 21-second WAV, real FFmpeg, an injected ASR backend and a fake map runner. Separate CLI invocations simulate stopping between map chunks; they do not simulate an OS crash. The test checks that a completed map survives, missing maps block reduce and export, and the final Markdown cites both original segments and their window bounds without overwriting hand edits. Reduce uses a synthetic response imported locally. No model weights, cloud calls or real vault are involved. This does not satisfy the separate real-episode quality or live compatibility gates.

## Evidence for milestone sign-off

- **ASR:** use consented Mandarin, English, code-switching, technical-term and multi-speaker clips with human-reviewed references. Record fixture ID/hash, model/revision, language settings, hardware, peak RAM/VRAM, real-time factor, CER/WER/MER and terminology precision/recall in CSV. Check a full episode for retained language and timestamp alignment. Keep raw private material out of reports.
- **Summary:** for a non-sensitive approved fixture, record Codex version, verified login mode (not credentials), contract/prompt versions, outcome, elapsed time and validated chunk coverage. Compare evidence against raw segments. Starting targets are 100% locatable important citations, zero invalid references, and 90% English key-term accuracy on the test set; report observed results separately from targets. Human review must distinguish a speaker's claim from a verified fact.
- **Operations:** process a three-hour recording without OOM and demonstrate checkpoint recovery. Restore DB and files to an isolated location and compare hashes. Audit destinations, not payloads, to verify ASR isolation. Do not claim zero egress or resilient recovery without a recorded run.
- **Review record:** attach commit, environment and fixture versions, commands, observed results, exceptions and reviewer to the change or milestone. Keep secrets, audio and transcript contents out of CI artifacts. If hardware, consent, account eligibility or test data are missing, mark the corresponding gate **blocked**, identify the next action and leave automation disabled where applicable.
