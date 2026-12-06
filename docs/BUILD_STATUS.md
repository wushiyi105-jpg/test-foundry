# Build status

Updated: 2026-12-06 (Asia/Shanghai)

## Implemented

- Import of immutable defect/fixed source pairs with containment, size and text limits; identical pairs rejected.
- Project summary/contract; numbered behavior tree with source path/line and priority.
- Append-only test/fixture versions with compare-and-swap; history diff.
- Controlled pytest runner with fixed arguments, temporary workspace, 30s timeout, streamed 200 KB per-stream capture, a run-wide JUnit collection budget and JUnit read limit, process-tree termination and idempotent runs.
- The JUnit plugin charges node ids, messages, exception text and collection errors against one budget; once exhausted it stops retaining reports and writes a truncation marker, so the result is `unverified` rather than a credible pass. Arbitrary `longrepr` objects are not stringified; pytest's own report construction remains outside this boundary.
- Target-bound red/green verification: only the named test function's actual assertion failure and actual pass count; missing/skipped/non-target/truncated evidence is `unverified`.
- Stale-page rejection, run-key identity conflict, mid-run version change as `stale`, and conditional current-version status recomputation.
- Startup recovery of `queued`/`running` runs and `running` assistant tasks as `interrupted`.
- BYOK OpenAI-compatible client with encrypted key, masked display, no redirects, explicit connection test.
- Four assistant capabilities: scope preparation, atomic registered-tool planning, referenced judgment/generation, and one-transaction idempotent apply. The planner also has a user-authorized, bounded `validate_candidate` tool for a stored current target (red/green, max two runs, deterministic run key); without authorization it returns a denial observation. Configuration generation is checked before every request; failures count; cancel wins over late completion.
- FastAPI/Jinja product with landing, dashboard, import, workspace, run detail, history, assistant (including cancel), profile, settings, AI settings, help, 404; desktop/tablet/mobile layout.
- Alembic initial and guard migrations, CLI, wheel packaging, GitHub Actions CI and synthetic model HTTP server.

## Verified locally (non-test checks)

- `uv lock --python 3.12` completed; `uv sync --locked --extra dev` completed.
- `ruff check .` passed.
- `mypy test_foundry` passed (23 source files).
- `python -m compileall test_foundry tests migrations` passed.
- `create_app()` instantiated 34 route objects; template compilation uses the app's registered Jinja filters.
- Alembic `upgrade head` -> `downgrade base` -> `upgrade head` passed for the new `9a1f4c2d7b30` migration.

## Verified in GitHub Actions

The build is submitted for the public repository's GitHub Actions run for the final `0.1.3` commit. The
formal overall report in `D:\agent-portfolio\reviews\test-foundry-20261205\DOUBAO_OVERALL_REPORT.md`
records the exact commit, run/job IDs and artifact digests. At the time this file is committed, the
same-SHA 0.1.3 run is the release gate; no local result is presented as that run.

- Pytest: the full defined suite executed on Python 3.10 and 3.12 with JUnit artifacts.
- Wheel: installed outside the source tree; `test-foundry --help`, module entry point, templates and prompts were checked.
- Browser: the full import -> behavior -> BYOK -> assistant -> apply -> authorized validation -> edit -> red -> green -> history -> export flow runs in Chromium; 1280/768/390 screenshots and new 360 Chromium workspace/settings/run screenshots plus the evidence zip are uploaded.
- The ordinary browser flow records `read_behavior` -> `search_existing_tests` -> `finish` (4 assistant requests); the separate authorized validation flow records red `validate_candidate` -> red `reproduced` -> green `validate_candidate` -> green `passed` -> `finish` (4 assistant requests, 2 validation runs). The synthetic model records the redirect probe with zero forwarded requests and a masked key.
- The first red/green pair uses the same test version and the same target function: red `reproduced`, green `passed`; the validation task uses the same target version and records both run ids. The browser run also audits 1280/768/390/360 horizontal overflow and keyboard skip-link focus.

## Not claimed

- No real third-party model endpoint or real user key was used in acceptance.
- The runner remains a resource-limited subprocess, **not a security sandbox**, and does not isolate the network. pytest may build a full `longrepr` before the plugin receives the report; that internal construction is not controlled by the budget.
- No team login, multi-tenant permissions or production hosted execution exists in 0.1.3.
- The author is Dazhao per the build instruction; the user's global preference says shiyi for all works. This conflict is recorded rather than silently resolved.

## Next gate

Tag the exact verified commit as `v0.1.3` and publish release notes after the same-SHA CI run is green.
Do not move an existing tag or reuse a version for later changes.
