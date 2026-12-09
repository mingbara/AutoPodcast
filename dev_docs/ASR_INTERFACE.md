# ASR interface decision

## Experimental first adapter

The first local-file transcription CLI provisionally uses sherpa-onnx 1.13.8 and the pinned X-ASR zh-en `punct-int8` 2026-06-03 export on x86_64 Linux. This is an implementation choice for the first usable path, not a production model-selection or Phase 0 sign-off. `XASRBackend` implements the existing `ASRBackend` contract; ingestion, decoding and JSON publication do not depend on sherpa types. Future adapters can replace it without changing the orchestration. `transcribe --model` and `asr-check --model` now accept `x-asr` (default) or `whisper-small` for already provisioned model directories. No hotword API is implemented.

This adapter uses CPU greedy search and 20-second non-overlapping audio windows. The orchestration streams each window into the existing ASR interface, offsets validated segment times, enforces aggregate result limits and publishes only after FFmpeg and every window succeed. The streaming decoder compares decoded PCM duration to the first audio stream's ffprobe-reported duration when present and rejects a substantial shortfall. Missing duration is explicitly reported as unavailable; neither an available duration nor a successful comparison proves the media is complete. Segment times are window bounds, not verified sentence or word alignments; empty windows are omitted. Per-window PCM remains bounded by the existing 64 MiB contract, while the CLI defaults to 12 hours of decoded audio and a 1 GiB source. Its 24-hour decode/callback deadline cannot interrupt a hung backend or blocked OS operation, and the entire decoded transcript remains in memory within the result limits. The adapter validates the expected local model-file hashes, but the model directory and process are trusted and may not be changed concurrently. This is not an untrusted-media sandbox. Output is a new transcript JSON file published without overwriting an existing path. A separate [`subtitles` command](../README.md#subtitle-export) writes SRT or WebVTT from that JSON without rerunning ASR. Transcript history, robust boundary handling, real long-episode resilience and a complete egress audit remain open. The CLI does not enforce OS networking restrictions; a separate network-restricted environment is required by the security design.

### Per-run model selection (Phase 1)

The optional sherpa-onnx Whisper small adapter uses the three pinned INT8 ONNX export files and the same CPU runtime, input-window bounds and raw-text contract as X-ASR. Its language detection is per window; the task is transcription, not translation. Passing an explicit model does not download it, probe arbitrary model directories, or fall back to another model. A fixed list of supported adapters avoids loading arbitrary native artifacts. Both adapters share file verification and window inference but keep their model and checkpoint identities separate. Existing X-ASR checkpoints retain the original identity; changing models requires a new output path and checkpoint. The same audio hash still identifies the episode; earlier summaries remain bound to the original transcript hash. Omitting `--model` restores the previous default behavior. Whisper's local availability does not establish weight redistribution terms or production fitness.

### Recorded Phase 0 evidence and decision

Retain X-ASR as the provisional CPU default. The saved comparison covers the same 13 approved ASCEND clips in both candidates. With OpenCC `t2s` normalization, pooled MER (total edit errors divided by total reference tokens in each group) was:

| Audio group | Clips | X-ASR | Whisper small (sherpa-onnx) |
|---|---:|---:|---:|
| Mixed | 5 | 10.4% | 27.0% |
| Mandarin | 4 | 3.7% | 11.1% |
| English | 4 | 17.9% | 23.2% |
| Overall | 13 | 9.3% | 20.1% |

These results favor X-ASR on this small sample, not on every episode. The saved CSV contains clip IDs, hashes and per-clip scores; it stays in private local storage. The consented long-audio drill processed about 207 minutes, and all 621 texts and bounds matched after one process interruption/resume. This shows operational feasibility, not accuracy or sentence/word alignment. Six listening samples from a separate complete episode are ready but have no human references yet. Keep the backend interface and raw output unchanged until human mixed-language/term and timing review, model provenance and deployment checks support a formal decision. Do not substitute model-to-model comparisons for human ground truth.

The original interface and evaluation decision below are retained as history. The earlier statement that no model had been benchmarked describes the state when that decision was made.

## Context

Phase 1 needs a reusable boundary between local audio decoding and the existing transcript contract. The benchmark currently calls faster-whisper directly inside a test; it is not a production adapter. No model has been benchmarked on the target hardware. A full episode and network isolation remain separate, open gates.

## Decision

For this first milestone, `autopodcast.speech.asr.ASRBackend` accepts in-memory 16 kHz mono signed 16-bit little-endian PCM and returns a sequence of `ASRSegment` values with raw text and integer-millisecond offsets. A caller supplies the backend explicitly; importing or invoking the contract itself does not select or load a model. `transcribe_pcm` validates the PCM byte shape and size, identifiers, model ID, ordered starts and timestamp bounds, then returns the existing `Transcript` v1.0 object. It does not persist or mutate audio. Empty results are allowed to represent no detected speech; failures are separate exceptions. Overlapping segments are allowed if starts are ordered. The contract cannot verify that arbitrary bytes really represent the stated audio format.

PCM must be plain `bytes` and is capped at 64 MiB; subclasses are rejected so their overridable length cannot bypass validation. A result is capped at 10,000 segments, 100,000 Unicode characters per segment and 1,000,000 characters total. Identifiers are capped at 256 characters. Text must be UTF-8 encodable; lengths are checked before encoding. These limits do not bound memory allocated inside a trusted backend. Each end offset must fit within the supplied PCM sample count; zero-length intervals are accepted, matching `Transcript` v1.0. There is currently no word-level, language, confidence, speaker or cleaned-text backend output: `words` is empty and `speaker` and `cleaned_text` remain `null`. No timestamp, transcript text or speaker is fabricated by the contract. Segment IDs are assigned in sequence for the returned transcript; no cross-run stability or persistence guarantee is made.

Only trusted in-process backends may be supplied. A protocol is an interface, not an egress sandbox or consent mechanism: an injected backend can execute arbitrary code or use the network. The provided implementation contains no production backend, cloud provider, paid API fallback, automatic model download or model weights. Backend exception messages are suppressed from ordinary formatted tracebacks, but may remain accessible through Python exception context; do not export exception chains or raw backend errors. Tests use a fake backend and synthetic input, not a real transcription. Any future ASR integration must use explicitly provisioned local model files and be assessed independently for offline execution, actual accuracy, resource use, and timeouts.

## Backend reassessment: sherpa-onnx candidate

**Historical evaluation proposal:** the earlier faster-whisper-first recommendation was not a selection decision. The subsequent experimental first adapter is described above; the `sherpa` extra now pins sherpa-onnx. The following gates remain relevant before a production model selection.

[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) provides one local recognition API for multiple model families, including [X-ASR](https://k2-fsa.github.io/sherpa/onnx/x-asr/index.html), [Whisper](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/whisper/export-onnx.html#available-models) and [SenseVoice](https://k2-fsa.github.io/sherpa/onnx/sense-voice/python-api.html), with model-specific configuration. Its model loading and inference overlap with work otherwise needed in individual adapters. AutoPodcast still needs episode IDs, transcript validation, provenance, safe persistence and exports. Evaluate whether a direct mapping to `Transcript` is sufficient before deciding whether to keep the experimental `ASRBackend` protocol.

Different model families need different files and options; a shared runtime does not imply identical capabilities, accuracy or timestamp granularity. Sherpa's Whisper uses ONNX model files, while faster-whisper uses CTranslate2; do not assume their weights are interchangeable. Never invent word or segment timestamps when a backend does not provide them. The current interface only represents segment-level timestamps, requires in-memory PCM and discards word-level metadata; compare these limitations with each candidate and the existing benchmark before choosing a mapping or changing the interface.

### Proposed evaluation and decision gates

1. Check the documented Python 3.12/NixOS x86_64 CPU package and native dependencies in a disposable, reproducible environment. Separately verify model and runtime licenses, distribution, pinned revisions and file hashes. Adding a dependency requires a reviewed manifest/lock update; it must remain optional and the default tests must remain offline.
2. After explicit permission for any required package or model download, provision the offline X-ASR zh-en `punct-int8` export and multilingual Whisper `small` for sherpa-onnx. Keep runtime downloads and cloud or paid-provider fallback disabled. Keep audio and transcripts local.
3. Compare both models on CPU using the same human-approved ASCEND Mandarin, English and mixed-language clips and their original references. Record fixture IDs and hashes, model revisions, settings, CER/WER/MER, English terminology retention, timestamp granularity, real-time factor and peak RAM. Listen to the same code-switched passages for omitted or translated terms. Report the sample size and keep raw audio, references and predictions out of Git and shared reports.
4. If the runtime choice needs a separate comparison, run the same upstream Whisper `small` checkpoint in both sherpa-onnx and faster-whisper using their respective ONNX and CTranslate2 exports. Use identical preprocessed audio and match CPU thread counts, quantization, language mode, VAD and decoding settings where supported. Record differences that could affect the results.
5. Before selecting a production runtime, run a consented full Podcast episode and check code-switching, segmentation and alignment to the original audio. Compare package footprint, licensing, reproducibility, error handling and resource use. Verify egress at the OS level before claiming zero egress. Broader technical-term and multi-speaker coverage and GPU validation remain open.
6. Decide whether to map the selected runtime directly to `Transcript` or keep the existing protocol, based on the results. Record compatibility effects and a rollback plan. Preserve the existing faster-whisper benchmark's word-level checks if the interface changes.

## Alternatives and consequences

Directly exposing faster-whisper types would couple the transcript boundary to one library. Making a new service or persistent job system would exceed the current local-first milestone. In-memory PCM is straightforward to test but inherits the decoder's memory, duration, timeline, input-integrity and sandbox limitations; it is not a long-episode solution. Requiring a complete sequence simplifies validation but means the future adapter must bound materialization of its backend's lazy results. Additional metadata and true audio format verification are future work, not implied by this contract.

## Verification and rollback

Default offline tests exercise fake backend output, invalid inputs/results, deterministic JSON round-tripping and a synthetic audio-to-fake-backend connection. They do not measure real ASR quality or prove OS-level network isolation. Run `make static`, independent review, `make test` and `make check` for changes. If this boundary proves unsuitable, revert the interface change before wiring it into the CLI; it introduces no persisted-data migration and leaves transcript schema v1.0 unchanged.
