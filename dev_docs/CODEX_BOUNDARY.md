# Disabled single-chunk Codex boundary

## Context and decision

Phase 1 needs a manually approved, single-chunk provider path. The existing manual map/reduce format and raw transcript remain unchanged. A new experimental CLI consent flow and injectable runner exercise chunk preparation and evidence-validated, non-overwriting map publication. **The built-in Codex runner is deliberately disabled and always returns an error.** No provider is launched by it, regardless of the flags or confirmation. The operator's `--included-only` assertion cannot establish actual billing mode.

`map-import` now requires the chunk package to exist and match the original transcript. Previously it could create the package during import despite documenting that it must already exist. Prepare the missing package and retry; no existing results are rewritten. Task storage must be private and not concurrently modified by untrusted processes.

## Alternatives and limits

A direct one-shot Codex process in bubblewrap was considered, but rejected for now: the available draft shared the host network, and a read-only login mount left token refresh and account recovery unverified. Disabling model tools or setting `PrivateNetwork=yes` is not a destination-specific network audit. A local synthetic probe showed a private user/network namespace could reach a host-side Unix-socket bridge while selected direct IPv4 and IPv6 connections failed; a domain-restricted gateway, its failure behavior and the full egress boundary have **not** been implemented or audited.

The local process helper caps the captured file size and kills the original process group on completion, timeout and cancellation. It does not enforce aggregate memory, process or disk budgets, isolate files or network, or guarantee termination of descendants that leave the group. It is not currently wired to Codex; a supervisor is still required.

## Before enabling

Implement and independently review the destination-restricted egress and process supervision, provision an appropriate dedicated worker account and verify credential refresh/recovery without exposing secrets. Verify the official CLI version, subscription login and account billing controls on that account. Run the `live` compatibility gate with explicit consent for synthetic data, provider, model and effort; validate the returned schema and evidence. Do not upload a podcast chunk without separate scoped permission. Never fall back to an API key or another model automatically. A CLI cannot itself guarantee included-only usage or prevent Codex-internal reconnects.

Rollback is to stop using the experimental command; the manual prepare/import/export commands and their persisted schema remain available. Previously validated maps are not deleted or rewritten. See [verification](VERIFICATION.md) and [project status](PROJECT_STATUS.md).
