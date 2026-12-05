# Build status

Updated: 2026-12-05 (Asia/Shanghai)

## Implemented

- Import of immutable defect/fixed source pairs with containment, size and text limits; identical pairs rejected.
- Project summary/contract; numbered behavior tree with source path/line and priority.
- Append-only test/fixture versions with compare-and-swap; history diff.
- Controlled pytest runner with fixed arguments, temporary workspace, 30s timeout, 200 KB output cap, JUnit parsing and idempotent runs.
- Same-version red/green verification and explicit `unexpected_pass` / `still_failing` / `error` states.
- Project JSON, JUnit, pytest, fixture and assistant-task exports.
- BYOK OpenAI-compatible client with encrypted key, masked display, no redirects, explicit connection test.
- Four assistant capabilities: scope preparation, registered-tool planning, referenced judgment/generation, apply-to-draft with conflict protection.
- FastAPI/Jinja product with landing, dashboard, import, workspace, run detail, history, assistant, profile, settings, AI settings, help, 404; desktop/tablet/mobile layout.
- Alembic initial migration, CLI, wheel packaging, GitHub Actions CI and synthetic model HTTP server.

## Verified locally (non-test checks)

- `uv lock --python 3.12` completed; `uv sync --locked --extra dev` completed.
- `ruff check .` passed.
- `mypy test_foundry` passed (22 source files).
- `python -m compileall test_foundry tests migrations` passed.
- `create_app()` instantiated 32 routes; 13 Jinja templates compiled.
- `scripts/synthetic_model.py` written but not run locally.

## Verified in GitHub Actions

The build is verified in the public repository's GitHub Actions run for this revision. The formal
report in `D:\agent-portfolio\reviews\test-foundry-20261205\DOUBAO_FINAL_REPORT.md` records the exact
commit, run/job IDs and artifact digests. At the time this file was written, the run had green
`test (3.10)`, `test (3.12)`, `wheel` and `ui-evidence` jobs.

- Pytest: the full defined suite executed on Python 3.10 and 3.12 with JUnit artifacts.
- Wheel: installed outside the source tree; `test-foundry --help`, module entry point, templates and prompts were checked.
- Browser: the full import -> behavior -> BYOK -> assistant -> apply -> edit -> red -> green -> history -> export flow ran in Chromium; 1280/768/390 screenshots and the 360 mobile screenshot (Firefox, because the observed headless Chromium layout floor was 380px) plus the evidence zip are uploaded.
- The browser flow's synthetic model recorded two read tools and three planner steps (the third is `finish`), 4 assistant requests, 5 model requests, a redirect probe with zero forwarded requests, and a masked key.
- The first red/green pair used the same test version: red `reproduced`, green `passed`.

## Not claimed

- No real third-party model endpoint or real user key was used in acceptance.
- The runner remains a resource-limited subprocess, **not a security sandbox**, and does not isolate the network.
- No team login, multi-tenant permissions or production hosted execution exists in 0.1.1.
- The author is Dazhao per the build instruction; the user's global preference says shiyi for all works. This conflict is recorded rather than silently resolved.

## Next gate

Tag the exact verified commit as `v0.1.1` and publish release notes. Do not move the tag or reuse the
version for later changes; use `0.1.2` and a new CI run.
