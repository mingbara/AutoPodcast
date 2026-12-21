# AutoPodcast agent instructions

Before planning or changing this repository, read `CONTRIBUTING.md`, `dev_docs/DEVELOPMENT.md`, `dev_docs/VERIFICATION.md`, and `dev_docs/PROJECT_STATUS.md`. Read the relevant sections of `dev_docs/Podcast-Intelligence-Project-v2.md` for behavior and acceptance requirements. If instructions conflict, surface the conflict rather than silently changing behavior.

For every commit, use a Conventional Commits subject and a required body with `- ` bullets that summarize the main changes. Follow the [commit format and example](CONTRIBUTING.md#commits). Update `dev_docs/PROJECT_STATUS.md` in that same commit with the milestone, current state, actual verification results and any remaining work. Follow the verification rules in `CONTRIBUTING.md`. Do not claim a test, live integration or milestone passed unless it actually did.

## Mandatory development workflow

Follow these steps for every task involving code changes.

1. Implement the requested change. Follow SOLID, DRY, KISS and YAGNI.
2. Add or update relevant automated tests.
3. Run `make static` for formatting, linting and type checks.
4. Have a separate agent or session independently review the change.
5. Fix all actionable findings and repeat the affected checks and independent review for changes made in response.
6. Run the default automated suite with `make test` and any additional gates required by [VERIFICATION.md](dev_docs/VERIFICATION.md).
7. If a check fails, fix the issue and repeat verification. Allow at most three repair attempts. If required verification cannot be completed, stop and report the blockers.
8. Commit only after all required checks pass. Use Conventional Commits, let Git hooks run, and exclude unrelated changes, secrets and credentials. Never push automatically.
9. Report the changes, independent review findings and their resolution, actual test results, and commit hash.

After `nix develop` and `uv sync --locked`, use `make check` to run the full default offline gate. CI uses the same entry point. Follow project-specific testing and validation rules. Never skip required checks, bypass Git hooks, or fabricate results. Do not commit for read-only, research, or planning tasks.

## Summary providers

For provider changes read [ADR-003](dev_docs/AI_GATEWAY.md) and the [Gateway acceptance criteria](dev_docs/VERIFICATION.md#gateway-acceptance). Keep the default suite offline. Preserve supervised Codex and manual exchange. Test Gateway requests with an injected transport until a specific live check is authorized. Never treat provider configuration as consent to transmit, incur charges or publish artifacts.

## UI/UX Development Rules

Before starting any UI/UX design, frontend implementation, component development, frontend refactoring, or UI review, read all three local skills and follow the guidance that applies to the task.

- `.agents/skills/react-daisyui-ui-ux/SKILL.md`
- `.agents/skills/frontend-design/SKILL.md`
- `.agents/skills/ui-ux-pro-max/SKILL.md`

The local preview frontend in `apps/web/` uses React, TypeScript and Vite. Follow these standards when working on it.

- Prefer semantic HTML and daisyUI components.
- Use Tailwind CSS for layout and customization.
- Introduce Base UI only when complex interaction requirements justify it.
- Avoid unnecessary dependencies and abstractions.

Apply the skills' accessibility, responsive design, testing, and definition of done requirements to both the React UI and the existing native JavaScript preview. Do not add React tooling to the native preview merely to satisfy these rules.
