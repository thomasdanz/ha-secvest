# CLAUDE.md

Guidance for AI coding assistants working on this repository. Human contributors: see `CONTRIBUTING.md`.

## What this is

A Home Assistant custom integration for the ABUS Secvest alarm panel, installed as a custom repository through the Marketplace (Home Assistant 2026.11 and later) or HACS. It talks to the panel's local REST API — the one the official app uses. That API is documented in the separate repository [`secvest-api`](https://github.com/thomasdanz/secvest-api) ("the specification"), which is expected as a sibling checkout at `../secvest-api` (e.g. for `scripts/sync_fixtures.py`). Reading the panel's web interface is optional and documented there separately.

## Read first

- `docs/architecture.md`: layers, modules, request handling, data flow, error handling, entity model.
- `docs/adr/`: decisions (HTTP client with TLS session resumption, API client as a subpackage, supported Home Assistant versions, fixtures, tested firmware).
- `docs/glossary.md`: use the manufacturer's terms (partition/Teilbereich, zone, omit/ausblenden, …).
- The backlog is in GitHub issues: epics with stories as sub-issues, one milestone per minor version.
- If they contradict each other: the specification decides about the panel's behaviour, `docs/` and the ADRs about the design, the issues about planned work.

## Hard rules

The panel is security equipment and fragile. These rules are not negotiable:

- **One connection, strictly sequential requests**, TLS session resumption on every reconnect (ADR 0001). No parallel requests, no `Connection: close`.
- **Never poll faster than the official app:** status interval at least 24 s, log rarely and incrementally.
- **Never retry after a 401.** Stop all requests and start reauthentication; failed logins may count towards a code tamper alarm.
- **Verify, don't assume:** after every command, also after an error response, first read the real state, then report success or the error. Arming can fail with 409, 403 or silently with 200; all are the same failure for the user.
- **No automatic retries of commands**, except the one documented case in the architecture.
- **No guessed requests:** only calls documented in the specification.
- **Logic never relies on panel texts** (`desc`, `ui-string`, names).
- **The client subpackages (`api/`, `webui/`) import nothing from Home Assistant** (ADR 0002); a test enforces this.
- Unknown values from the panel are kept raw and logged once, never a crash.

## Working rules

- Everything in English: code, comments, docs, commits, issues.
- One story per branch and pull request; the maintainer merges. With several stories approved, work through them one after the other, stack dependent pull requests, and collect open questions instead of stopping, unless a decision is really the maintainer's. Branches are named after the issue: its number and a short kebab-case description, e.g. `123-installer-lock-refuse`; no tool-generated names. Changes go into the changelog under "Unreleased". No story or bug fix pull request bumps the version: a release (a milestone, e.g. 1.2.0 for v1.2, or a patch version for bug fixes, 1.1.x) is its own pull request, opened only on the maintainer's go after testing `main` on a live instance; it carries the version, the changelog section and the update test set. Definition of Done: tests pass and cover the change; README updated for user-visible changes; UI texts in English and German using the glossary; changelog entry; update compatibility (below).
- **Updates never require setting up again.** Users install new versions over their config entry. A change to the stored data (entry data or options) bumps `MINOR_VERSION` (compatible) or `VERSION` (breaking) in `config_flow.py` and adds a migration step in `async_migrate_entry` with a test. Unique ids never change without a registry migration. A removed kind of entity is removed from `_ENTITY_KINDS`, so its registry entries are cleaned up. Every release adds its version to `tests/upgrade/stored_entries.json` (a test enforces it), or a new entry there when the stored data or the entities change. Anything a user has to know goes under "Upgrade notes" in the changelog.
- When a decision changes the design, update `docs/architecture.md` or add an ADR, **and** update the affected issues in the same step.
- New findings about the panel go into the specification first (with fixtures and evidence level), then into the docs and issues here, in the same step. A change in the specification is followed up here the same way.
- At the end of a milestone, compare specification, docs, ADRs, glossary and issues, report deviations, and look for test gaps: coverage, and "which test fails if this breaks?".
- Tests run against the specification's fixtures (copied by `scripts/sync_fixtures.py`, ADR 0004) and a fake panel; never against a real panel in CI.
- This repository is public: no installation-specific data (host names, IPs, codes, serial numbers, zone or room names), no credentials.

## Commands

Development uses [uv](https://docs.astral.sh/uv/) with Python 3.14 (`.python-version`).

```bash
uv sync                          # create .venv with the dev tools
uv run pytest                    # tests
uv run ruff check .              # lint
uv run ruff format .             # format
uv run mypy custom_components tests scripts  # type checks
uv run python scripts/sync_fixtures.py  # copy the fixtures from ../secvest-api (ADR 0004)
uv run scripts/render_icon.py          # render the brand PNGs from assets/icon.svg
```

The dev dependencies pin `pytest-homeassistant` to the current Home Assistant release (ADR 0003); CI tests older releases with its predecessor `pytest-homeassistant-custom-component`, so tests import Home Assistant's test helpers from `tests/ha/`. `uv.lock` is committed.

CI (`.github/workflows/ci.yml`) runs the same checks, the tests against the current and the previous Home Assistant release and the declared minimum (coverage of at least 95 % with the current one), hassfest and the HACS validation; actions are pinned by commit and Dependabot proposes updates weekly; `beta.yml` tests weekly against the upcoming release; `release.yml` creates the GitHub release when a tag `vX.Y.Z` is pushed, with the changelog section as notes (`scripts/release_notes.py`, which also checks the tag against the manifest). How to move the version window is described at the top of `ci.yml`.
