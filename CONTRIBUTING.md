# Contributing to AutoPodcast

This guide applies to every contributor, including coding agents. The [product specification](dev_docs/Podcast-Intelligence-Project-v2.md) defines behavior and safety constraints. The [development strategy](dev_docs/DEVELOPMENT.md) defines how we build it; the [verification plan](dev_docs/VERIFICATION.md) defines what counts as evidence. Where the spec's overview and roadmap differ on timing, use the detailed roadmap (§17). The local [React migration](dev_docs/DEVELOPMENT.md#react-migration) can precede RSS and formal private deployment; it does not change the formal phase exit gates.

For current progress, verification and next steps, read [project status](dev_docs/PROJECT_STATUS.md). See [README.md](README.md) for setup.

## Workflow for each change

1. Name the roadmap phase, user-visible outcome, and acceptance test before coding. Keep one reviewable outcome per change; avoid scaffolding future services.
2. Check existing contracts and fixtures. If changing a schema, persistent state, authorization boundary, provider, or toolchain, describe the compatibility and security effects first. Record significant decisions in `dev_docs/` with context, alternatives, decision, and verification or rollback plan. Update the spec if behavior changes; do not quietly resolve a conflict in code.
3. Implement the smallest complete change, including failure behavior and tests. Use synthetic or consented redistributable fixtures. Never commit private audio, transcripts, credentials, or a real vault.
4. For code changes, follow the [mandatory workflow](AGENTS.md#mandatory-development-workflow). Run `make static` before independent review, address actionable findings, then run `make test` and any additional [verification gates](dev_docs/VERIFICATION.md) that apply. Record the actual results and explain any checks that could not run.
5. Merge only when required checks pass, changed behavior is documented, and a maintainer has reviewed the change. For a solo project, record the merge checklist in a self-review after independent code review. Record any milestone deferred for a missing live prerequisite as blocked.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/) with a required bulleted body for every commit. Leave a blank line after the subject, then use `- ` bullets to summarize the main changes. Write one bullet per distinct change and include the reason or impact where it matters. One bullet is enough for a commit with a single change.

```text
<type>[(scope)][!]: <imperative summary>

- <main change and its purpose or impact>

[optional BREAKING CHANGE: migration instructions]
```

For example, a commit that introduces the shared check command could read as follows.

```text
build: unify offline project checks

- Add make check for lockfile-pinned formatting, linting, type checks and offline tests.
- Let contributors run static checks before review and pytest afterward.
- Use the same entry point in GitHub Actions and local development.
```

Use lowercase types: `feat` for user-visible functionality, `fix` for a bug, `test` for tests, `docs` for documentation, `build` for build/dependency changes, `ci` for CI, `refactor` for behavior-preserving code changes, `perf` for performance, and `chore` for other maintenance. Scope is optional and identifies the affected component, for example `feat(transcript): validate segment timestamps`. Keep the summary concise and imperative, with no trailing period. Add `!` and a `BREAKING CHANGE:` footer when compatibility breaks.

Commit one coherent, reviewed milestone at a time, including its tests and documentation. Do not commit every edit separately or combine unrelated milestones into a large change. **Every commit must update [project status](dev_docs/PROJECT_STATUS.md) in that same commit**, including docs, tests, dependency changes and fixes. Update the milestone summary, current state, actual verification and remaining work as applicable; explicitly note when a change does not alter implementation status. Record checks as passed, failed, not run or blocked, never as planned results. Do not put the commit's own hash in the status update: its hash is unknown until the commit exists; use `git log` for authoritative history. Before committing, inspect the staged diff, run the applicable checks, check for secrets and generated data, and verify references. Never include unrelated user changes. Record skipped verification honestly in the handoff.

## Definition of done

- [ ] Acceptance case and relevant failure cases pass; regressions have fixtures or tests.
- [ ] Format, lint, type and applicable test gates pass. Docs-only changes instead verify paths, commands against their stated status, and consistency with the spec.
- [ ] Dependency changes include manifest and lock updates; data changes include migrations, compatibility notes, and tests on old data.
- [ ] Logs and artifacts are redacted. Consent, local-only operation, and paid-provider defaults have not been weakened.
- [ ] Setup instructions, examples and contracts match the change. Any residual risk has an owner and follow-up; security or billing failures block release.
- [ ] `dev_docs/PROJECT_STATUS.md` is updated in this commit with the change and truthful verification state.
