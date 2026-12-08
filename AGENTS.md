# AGENTS.md

Instructions for agents working in this repository.

## Agent skills

Engineering skills live in `.opencode/skills/` (adapted from mattpocock/skills, MIT). Pipeline skills with `disable-model-invocation: true` (chief-of-staff, to-spec, to-tickets, implement-spec, retro) are invoked explicitly by the user, not auto-invoked.

### Issue tracker

Issues and specs live as markdown files under `.scratch/<feature-slug>/`. See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context layout: `GLOSSARY.md` at the repo root and `docs/adr/`, created lazily by the domain-modeling skill. See `docs/agents/domain.md`.
