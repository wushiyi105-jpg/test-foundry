# Build status

Updated: 2026-12-09 (Asia/Shanghai)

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
- TF-O3b: the persisted confirmation plan is the only validation authorization. The store re-reads it inside the reservation transaction and checks the target version/test digest, both red/green snapshot ids and digests, current project pointers, and budget/timeout/command; the runner-start boundary repeats the project-pointer check and `create_run` binds both pointers atomically. Mismatch requires a fresh confirmation.
- TF-O5: the confirmation page and plan state that the platform copies the selected snapshot into a temporary workspace and writes the selected test/fixture there; the pytest child is resource-limited but not a filesystem or network sandbox. Tests/code under test may still write outside the temporary directory or access the network, so only trusted code should be run. The old absolute no-network promise was removed; the page still shows the plan digest.
- FastAPI/Jinja product with landing, dashboard, import, workspace, run detail, history, assistant (including cancel), profile, settings, AI settings, help, 404; desktop/tablet/mobile layout.
- Alembic initial and guard migrations, CLI, wheel packaging, GitHub Actions CI and synthetic model HTTP server.

## Verified locally (non-test checks)

- `uv lock --python 3.10` and `uv lock --check --python 3.10` completed after moving pytest to runtime dependencies.
- `ruff check .`, `python -m py_compile scripts/wheel_runtime_check.py` and `git diff --check` passed.
- Test counts and runtime red/green counts are taken from the same-SHA GitHub Actions run and the submitted report; this file does not claim a local pytest run for the TF-P1 change.

## Verified in GitHub Actions

The exact same-SHA run, job IDs and artifact digests for the submitted build are recorded in
`D:\agent-portfolio\reviews\test-foundry-20261205\DOUBAO_OVERALL_FIX_REPORT.md`. That report is
authoritative and is written after the final documentation commit is rerun; this file does not
duplicate a moving commit id.

- Pytest: 129 tests passed on Python 3.10 and 3.12, with JUnit artifacts `junit-3.10` and `junit-3.12`.
- Wheel: the job installs the wheel in a fresh environment outside the source tree and checks `test-foundry --help`, the module entry point, templates and prompts. A separate clean runtime step clears `PYTHONPATH`, records the installed site-packages and pytest version, and runs the product service/runner against the defect and fixed snapshots; it retains both JUnit files, exit codes, package digest and result JSON as the `wheel-runtime` artifact.
- Browser: the full import -> behavior -> BYOK -> assistant -> apply -> authorized validation -> edit -> red -> green -> history -> export flow runs in Chromium; 28 state/viewport screenshots, including the validation scope and trace, are uploaded.
- The ordinary browser flow records `read_behavior` -> `search_existing_tests` -> `finish`; the separate authorized validation flow records red `validate_candidate` -> red `reproduced` -> green `validate_candidate` -> green `passed` -> `finish` (4 assistant requests, 2 validation runs). The synthetic model records the redirect probe with zero forwarded requests and a masked key.
- Layout audits at 1280/768/390/360 all report `scrollWidth == innerWidth`; first Tab lands on the visible `.skip-link` with a 3px outline and Enter reaches `#main`.

## Not claimed

- No real third-party model endpoint or real user key was used in acceptance.
- The runner remains a resource-limited subprocess, **not a security sandbox**, and does not isolate the network. pytest may build a full `longrepr` before the plugin receives the report; that internal construction is not controlled by the budget.
- No team login, multi-tenant permissions or production hosted execution exists in 0.1.7.
- The author is Dazhao per the build instruction; the user's global preference says shiyi for all works. This conflict is recorded rather than silently resolved.

## Next gate

Tag the exact verified commit as `v0.1.7` and publish release notes after the same-SHA CI run is green.
Do not move an existing tag or reuse a version for later changes.
