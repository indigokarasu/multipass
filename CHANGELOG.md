# Changelog

## [5.1.0] - 2026-12-31

The hooks now run in Codex, Hermes and OpenClaw. In Claude they work as they did in 5.0.0.

### Added
- `scripts/host.py`, a translator between the hooks of the other agents and `scripts/gate.py`.
- Codex: `.codex-plugin/plugin.json` and `hooks/codex.json`. Exit codes and failed MCP calls are read from the session file, because Codex does not pass them to hooks. Commands that fail in the background are caught at the end of the turn.
- Hermes: a plugin (`plugin.yaml`, `__init__.py`). Notes go inside the JSON of a tool result, so Hermes can still read it.
- OpenClaw: a plugin (`openclaw.plugin.json`, `package.json`, `openclaw/index.js`).
- An open failure that Hermes or OpenClaw will not hold a turn for is told again with your next message, once.
- A README table of what the hooks can and cannot do in each agent.
- Tests for the translator and the three plugins.

### Changed
- The README tells Codex users to trust the hooks. In 5.0.0 it said not to, because they were written for Claude alone.
- OpenClaw loads this repository as a plugin of its own kind, so the install now needs `--accept-capabilities`.

### Known limits
- Hermes holds a turn only after a file change, and OpenClaw only while the turn has done nothing but read.
- Codex runs no hook after a refused call, and a session without a session file gets no notes.
- Failed MCP calls in Hermes are untested.

## [5.0.0] - 2026-12-31

This repository is now a Claude plugin as well as a skill. The `ocas-multipass` skill stays at the top, so Hermes and OpenClaw installs update as before.

### Added
- A Claude plugin named `multipass`, and a marketplace file to install it from (`/plugin install multipass --marketplace indigokarasu/multipass`).
- Hooks for Claude (`hooks/`, `scripts/gate.py`). They add a note to a failed call, block a third identical try, and hold a turn that ends with a failure still open. In Claude Duet, where Claude sends messages with a tool, they also hold a message that gives up too early or hands you a step Claude has not checked. A message that reports a refusal is never held once the refusal is recorded.
- The `stuck` skill (`skills/stuck`): how to tell a refusal from a failure, what a refusal closes, and the routes to try when something broke.
- `mp find` looks through known fixes on the machine Claude runs on, so the lookup works without a server.
- Settings outside the plugin, in `~/.multipass`: switches, your own fixes and names to recognise. Updates leave them alone.
- An optional shared store for a server of your own (`store/`).
- `references/claude.md`: what changes when Claude runs `ocas-multipass`. It makes no throwaway accounts there, and it waits for your yes where Claude's permission rules ask for one.
- `scripts/private_check.py`, which stops the tests and the build when personal details are in the files.
- A "Works with" table in the README: which agents were tested, and which parts run there.
- A test suite, evals for the new skill, and the `LICENSE` file the README already pointed to.

### Changed
- The README is rewritten for both parts.
- `evals/`, `tests/` and the build scripts are not in the packaged plugin.

### Fixed
- `SKILL.md` no longer points to an updater and a page that were removed in September.
- A broken placeholder link in the token storage section is gone.
- The sample journals hold placeholders for the model and the host.

## [4.3.0] - 2026-11-30

### Added
- **reponebula map as a discovery source** (`references/surfaces.md` §3). Searches a weighted index of about 30,000 GitHub repos, SKILL.md skills and MCP servers, rebuilt every 3 days, before the GitHub web search. Installed into a venv inside the session dir, pinned to a reviewed commit; never registered as an MCP server.
- `scripts/reponebula_search.py`: loads the map once and searches every gap in one call. Returns candidates with stars, stars per week, last push, license and a starting trust score, drops weak matches, and lists each repo under the one gap it fits best.
- Trust from map signals (`references/scoring.md`): how stars, last push and license map onto the existing trust tiers.

### Changed
- The GitHub web search (now §3.5) runs only for gaps the map left without two good matches, when the map is older than 10 days, or when the map can't be fetched.
- The `github` discovery worker now also runs for moderate tasks, since the map search costs one call.
- README version brought in line with SKILL.md.

## [4.2.0] - 2026-09-16

### Changed
- **Token storage discipline** — standardized service credentials at `~/.hermes/{service}_token.json` with freshness validation (expiry + 5min buffer), shape validation (`access_token`/`token_type`/`expires_at` fields), and atomic refresh cleanup before every multiplexed request.

## [4.1.3] - 2026-04-26

### Changed
- Version alignment: SKILL.md frontmatter, CHANGELOG.md, and GitHub release tag now in sync per spec-ocas-skill-publishing.md. No functional change in this release.

## [4.0.3] - 2026-04-06

### Added
- OKRs section in SKILL.md with formal OKR definitions for skill evaluation
- YAML-formatted skill_okrs with metrics (tool_invocation_success_rate, spawn_depth_efficiency, isolation_violation_rate) and evaluation windows

## [2026-04-04] Spec Compliance Update

### Changes
- Added missing SKILL.md sections per ocas-skill-authoring-rules.md
- Updated skill.json with required metadata fields
- Ensured all storage layouts and journal paths are properly declared
- Aligned ontology and background task declarations with spec-ocas-ontology.md

### Validation
- ✓ All required SKILL.md sections present
- ✓ All skill.json fields complete
- ✓ Storage layout properly declared
- ✓ Journal output paths configured
- ✓ Version: 4.0.0 → 4.0.1

## [4.1.1] - 2026-04-08

### Storage Architecture Update

- Replaced $OCAS_DATA_ROOT variable with platform-native {agent_root}/commons/ convention
- Replaced intake directory pattern with journal payload convention
- Added errors/ as universal storage root alongside journals/
- Inter-skill communication now flows through typed journal payload fields
- No invented environment variables — skills ask the agent for its root directory


## [4.1.0] - 2026-04-08

### Multi-Platform Compatibility Migration

- Adopted agentskills.io open standard for skill packaging
- Replaced skill.json with YAML frontmatter in SKILL.md
- Replaced hardcoded ~/openclaw/ paths with {agent_root}/commons/ for platform portability
- Abstracted cron/heartbeat registration to declarative metadata pattern
- Added metadata.hermes and metadata.openclaw extension points
- Compatible with both OpenClaw and Hermes Agent


## [4.0.0] - 2026-04-04

### Added
- README.md: user-facing overview with commands, setup, dependencies, and storage layout
- CHANGELOG.md: version history
- references/journal.md: Action Journal and Research Journal specification per spec-ocas-journal.md v1.3
- skill.json: skill_type, filesystem read/write permissions, self_update configuration

## [3.0.0] - 2026-04-04

### Added
- Initial release: four-phase autonomous workflow (Plan, Fill gaps, Execute, Report)
- Adaptive complexity -- inline search for simple tasks, parallel workers for complex
- Circuit breakers and loop prevention (references/resilience.md)
- Disposable identity cascade: BotEmail, Mail.tm, 1secmail, Guerrilla Mail
- Candidate scoring rubric: relevance, trust, cost, effort axes (references/scoring.md)
- Discovery surfaces: MCP Registry, ClawHub, Skills.sh, GitHub, public APIs (references/surfaces.md)
- Orchestrator/worker checkpoint architecture with recovery paths (references/orchestration.md)
- Commands: multipass.run, multipass.search, multipass.sessions, multipass.replay, multipass.status
