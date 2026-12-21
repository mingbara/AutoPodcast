# Local speech test data

ASCEND supplies short fixtures for Phase 0 ASR evaluation and Phase 1 audio compatibility. The official `test` split is the default. It contains 1,315 utterances. The same release publishes `train` and `validation` shards. The Parquet adapter reads the source `id`, `duration`, `language` (`mixed`, `zh`, `en`), `transcription`, embedded `audio.bytes`, and pseudonymous `original_speaker_id`. Speaker IDs label source utterances. The alignment covers each whole clip from zero, without word-level reference timestamps. The dataset card declares a 16 kHz decoding target. The manifest records the original WAV headers, and integration tests convert them to 16 kHz mono PCM.

ASCEND references are human-annotated. Attribute Holy Lovenia et al., ASCEND (LREC 2022). The dataset license is CC BY-SA 4.0, which requires attribution, a license link, and indication of changes when sharing, with ShareAlike for distributed adaptations. The local bundle records the source and license link. The selection preserves WAV bytes and reference text verbatim. [ASCEND dataset card](https://huggingface.co/datasets/CAiRE/ASCEND) · [Publication](https://aclanthology.org/2022.lrec-1.788/) · [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)

CS-Dialogue is CC BY-NC-SA 4.0 and limited to non-commercial use. Its card documents manually transcribed 16 kHz WAV, utterance IDs, file paths and references, and separate speaker metadata that includes demographic information. The publisher's long WAV files are parts of a split gzip archive. Byte ranges into those parts cannot identify and decompress independently addressable conversations or their aligned excerpts. With no published selective aligned long-form index, `make test-data-long DATA_ARGS=--opt-in-noncommercial` reports the blocker and exits unsuccessfully before opening a network connection. The six requested excerpts would require an independently accessible aligned release. [Blocker and reactivation plan](CS_DIALOGUE.md) · [Dataset card](https://huggingface.co/datasets/BAAI/CS-Dialogue) · [Archive listing](https://huggingface.co/datasets/BAAI/CS-Dialogue/tree/main/data/long_wav) · [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)

## Setup and commands

```sh
nix develop
uv sync --locked --extra test-data
make test-data DATA_ARGS=--dry-run
make test-data
make test-data-verify
make test-data DATA_ARGS=--offline
make test-data-status
make test-integration
make test-unit
make test-offline
```

Nix already supplies Python 3.12, FFmpeg/ffprobe, GNU Make and uv. The optional PyArrow wheel reads Parquet columns. It is required for a network download or repair. Dry-run and cache verification need only the base environment. Make runs uv with `--offline`, which prevents dependency fetching. The dataset CLI downloads public ASCEND data only when invoked for a download or repair. Install the extra first if the wheel is missing from the local uv cache.

```sh
uv run --locked --offline --extra test-data podcast-ai test-data --help
make test-data DATA_ARGS='--language mixed --count 3 --min-duration 6 --max-duration 12'
make test-data DATA_ARGS='--split validation --language en --count 2 --max-download-mb 250'
make test-data DATA_ARGS='--force'
```

The default quotas are 20 mixed, five Mandarin and five English clips from 5 to 15 seconds. `config/datasets.toml` sets defaults. The checked-in `config/datasets.lock.json` records the immutable revision, criteria, source IDs, Parquet positions and hashes. Quotas are filled in official shard and row order, screening for matching scripts, obvious personal contact patterns and duplicate audio. A quota shortfall reports actual counts and returns a failure status. Alternate criteria or explicit alternate revisions select their own local profile and keep the default lock intact. `--output-dir` selects a workspace within `.test-data/`. For a deliberate revision update, review the new card, then run `make test-data DATA_ARGS='--update-lock --revision <full-commit>'` and inspect the resulting ID and checksum changes. Edit the default criteria in TOML first if those should change. An unavailable revision fails and preserves the pin.

Dry runs read local configuration and lock metadata only. `--offline` and `--verify` check the local cache. A valid repeated download uses zero network bytes. `--force` rechecks source bytes against locked hashes. Repairs read only matching Parquet row groups and omit the audio column for reference-only repairs. Progress and results report response-body bytes consumed, including retry payloads. The 250 MiB default network budget excludes TLS, headers and unread redirect bodies. The separate 64 MiB default extracted budget covers selected WAV and reference payload bytes. `--max-download-mb` and `--max-storage-mb` override these limits in MiB. Arrow decompresses complete selected row-group columns in memory. Peak process memory can therefore exceed the size of the selected fixture bundle, and network usage depends on the upstream Parquet layout. No raw shards are retained. The local selection and individual files are written atomically, followed by the completion manifest. A rerun verifies repaired files against the locked hashes before publishing the manifest.

## Storage and human review

```text
.test-data/
  ascend/
    audio/              Original WAV files
    transcripts/        Original UTF-8 references
    selection.json      Local copy of the selection
    manifest.json       Hashes, provenance, WAV metadata, alignment and review decisions
    LICENSE.txt         License name and canonical link
    ATTRIBUTION.md      Source and citation
    temporary/          Disposable integration-test work
    outputs/            Local benchmark metrics and raw predictions
  profiles/             Independent workspaces for alternate selections
```

All downloads, reference text, manifests, review decisions, caches and benchmark outputs stay local. Never add them to Git, Git LFS, CI or cloud artifact storage. Automated checks use synthetic fixtures under `tests/`. Inspect exclusion with `git check-ignore -v .test-data/ .test-data/ascend/audio/mixed_001.wav .test-data/ascend/transcripts/mixed_001.txt` and `git ls-files -- .test-data/`. The latter should be empty.

Use `make test-data-review` to list audio and transcript paths. Listen locally and read the reference before recording an explicit decision.

```sh
make test-data-review DATA_ARGS='--sample mixed_001 --decision approved'
make test-data-review DATA_ARGS='--sample mixed_001 --decision rejected'
```

New clips start as `pending_review`. Screening only catches obvious written patterns. Listen for sensitive information or mismatch, and reject any questionable clip. A failed checksum invalidates approval. A repaired pair with the same locked hashes keeps its existing rejection. A valid unchanged pair keeps its decision. Local integration tests can inspect pending fixtures and exclude rejected ones. All external processing requires review plus specific authorization for the fixture, destination and purpose. The dataset commands have no external provider actions.

## Integration, local ASR and metrics

`make test-integration` verifies the fixture bundle, ingests non-rejected WAVs through the existing file store, decodes each with FFmpeg and checks the 16 kHz mono sample count against source duration. Missing or invalid fixtures make the explicit test fail. These tests are excluded from `make check` and do not fetch fixtures.

To run the local Whisper benchmark, separately provision multilingual faster-whisper model weights and approve at least one fixture in each language group. The repository has a transcript contract and ingestion, but its production ASR, diarization and summary orchestration are still pending. The benchmark exercises the optional backend locally, checks segment timestamps and JSON round-tripping, and writes raw predictions and comparison metrics under `.test-data/ascend/outputs/`.

```sh
uv sync --locked --extra asr
AUTOPODCAST_TEST_ASR_MODEL_DIR=/path/to/provisioned/model make test-e2e
```

Scores use minimum edit distance divided by reference token count. CER counts normalized characters with whitespace removed. WER uses ASCII English words, numbers, and contiguous Han runs, so MER is more useful for code-switching and counts individual Han characters plus English and numeric tokens. All three apply Unicode NFKC, case folding, and ignore punctuation and whitespace as separators. Apostrophes within English words and decimal points within numbers are kept. Numeric grouping commas are removed; spelled-out forms and digit sequences remain distinct. Simplified and Traditional codepoints are distinct by default. The metrics function accepts an explicit character conversion map for comparisons using a documented mapping. Reference and prediction files retain their original scripts.

English precision and recall use multiset overlap for English tokens, optionally restricted to a caller-supplied glossary. Deletion counts help identify dropped content. A missing-language flag for a lost script can point to possible language conversion or dropped spans and requires human interpretation. No accuracy thresholds are applied before a baseline. ASCEND has clip-level source speaker labels but lacks a within-clip diarization ground truth. Timestamp, diarization, and long-form transcript merging require appropriate fixtures and backend support.

Future long-form summary evaluation can score main topic, information coverage, factual consistency with transcript citations, terminology, unsupported claims, and output-format compliance as a qualitative rubric. The human reference is a transcript. A ground-truth summary comparison requires a separately annotated summary. The current workflow keeps Codex and other external providers out of validation.

If verification identifies a missing or corrupt sample, run `make test-data`, then repeat verification and any invalidated reviews. If dependencies are missing, sync the needed extra from the project's Nix shell. For selective-access errors, check the pinned source and CDN. For budget errors, inspect the split layout and use a deliberate higher limit if appropriate. `make test-data-clean` lists and removes managed files for the default bundle. Pass the same selection and workspace arguments to clean a different profile. Unrelated files and files that fail ownership checks are preserved. If a process dies during an atomic write, cleanup leaves any unrecognized temporary file for local inspection.

To add a source, verify permissions and documented annotation provenance, add a source config and a pinned adapter for selectively addressable data, validate alignment, and implement offline tests against synthetic fixtures. Keep unreviewed data out of external processing and any generated artifacts out of Git.
