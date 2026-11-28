# ASR interface decision

## Context

Phase 1 needs a reusable boundary between local audio decoding and the existing transcript contract. The benchmark currently calls faster-whisper directly inside a test; it is not a production adapter. No model has been benchmarked on the target hardware. A full episode and network isolation remain separate, open gates.

## Decision

For this first milestone, `autopodcast.asr.ASRBackend` accepts in-memory 16 kHz mono signed 16-bit little-endian PCM and returns a sequence of `ASRSegment` values with raw text and integer-millisecond offsets. A caller supplies the backend explicitly; importing or invoking the contract itself does not select or load a model. `transcribe_pcm` validates the PCM byte shape and size, identifiers, model ID, ordered starts and timestamp bounds, then returns the existing `Transcript` v1.0 object. It does not persist or mutate audio. Empty results are allowed to represent no detected speech; failures are separate exceptions. Overlapping segments are allowed if starts are ordered. The contract cannot verify that arbitrary bytes really represent the stated audio format.

PCM must be plain `bytes` and is capped at 64 MiB; subclasses are rejected so their overridable length cannot bypass validation. A result is capped at 10,000 segments, 100,000 Unicode characters per segment and 1,000,000 characters total. Identifiers are capped at 256 characters. Text must be UTF-8 encodable; lengths are checked before encoding. These limits do not bound memory allocated inside a trusted backend. Each end offset must fit within the supplied PCM sample count; zero-length intervals are accepted, matching `Transcript` v1.0. There is currently no word-level, language, confidence, speaker or cleaned-text backend output: `words` is empty and `speaker` and `cleaned_text` remain `null`. No timestamp, transcript text or speaker is fabricated by the contract. Segment IDs are assigned in sequence for the returned transcript; no cross-run stability or persistence guarantee is made.

Only trusted in-process backends may be supplied. A protocol is an interface, not an egress sandbox or consent mechanism: an injected backend can execute arbitrary code or use the network. The provided implementation contains no production backend, cloud provider, paid API fallback, automatic model download or model weights. Backend exception messages are suppressed from ordinary formatted tracebacks, but may remain accessible through Python exception context; do not export exception chains or raw backend errors. Tests use a fake backend and synthetic input, not a real transcription. A future faster-whisper adapter must load only explicitly provisioned local weights and be assessed independently for offline execution, actual accuracy, resource use, and timeouts.

## Alternatives and consequences

Directly exposing faster-whisper types would couple the transcript boundary to one library. Making a new service or persistent job system would exceed the current local-first milestone. In-memory PCM is straightforward to test but inherits the decoder's memory, duration, timeline, input-integrity and sandbox limitations; it is not a long-episode solution. Requiring a complete sequence simplifies validation but means the future adapter must bound materialization of its backend's lazy results. Additional metadata and true audio format verification are future work, not implied by this contract.

## Verification and rollback

Default offline tests exercise fake backend output, invalid inputs/results, deterministic JSON round-tripping and a synthetic audio-to-fake-backend connection. They do not measure real ASR quality or prove OS-level network isolation. Run `make static`, independent review, `make test` and `make check` for changes. If this boundary proves unsuitable, revert the interface change before wiring it into the CLI; it introduces no persisted-data migration and leaves transcript schema v1.0 unchanged.
