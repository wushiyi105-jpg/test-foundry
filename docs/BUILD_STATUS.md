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
- TF-O3b: the persisted confirmation plan is the only validation authorization. The store re-reads it inside the reservation transaction and checks the target version/test digest, both red/green snapshot ids and digests, current project pointers, and budget/timeout/command; the runner-start boundary repeats the project-pointer check and `create_run` binds both pointers atomically. Mismatch requires a fresh confirmation.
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

The build is verified in the public repository's GitHub Actions run
[47627053253](https://github.com/wushiyi105-jpg/test-foundry/actions/runs/47627053253) at
`8cfb67353791cfd6905ddae5d8368b207672391d`. The formal overall report in
`D:\agent-portfolio\reviews\test-foundry-20261205\DOUBAO_OVERALL_REPORT.md` records the same commit,
job IDs and artifact digests. This file is committed after that run; the report cites the final
documentation commit's same-SHA run as the release gate.

- Pytest: 122 tests passed on Python 3.10 (job `146010790134`) and 3.12 (job `146010789934`), with JUnit artifacts `junit-3.10` (`sha256:fe08bcefabc023229c65602de3eb2a52a1938aefbc6f85d880db0e783c3cd3aa`) and `junit-3.12` (`sha256:1139f976870e6c88e5313e9e81af0a1d9fcc120eed898bd405b2d63ddad99cac`).
- Wheel: job `146010790090` installed the wheel outside the source tree and checked `test-foundry --help`, the module entry point, templates and prompts.
- Browser: job `146011023638` ran the full import -> behavior -> BYOK -> assistant -> apply -> authorized validation -> edit -> red -> green -> history -> export flow in Chromium; 28 state/viewport screenshots (including the authorized validation scope and trace) plus the evidence zip are uploaded.
- The ordinary browser flow records `read_behavior` -> `search_existing_tests` -> `finish` (4 assistant requests); the separate authorized validation flow records red `validate_candidate` -> red `reproduced` -> green `validate_candidate` -> green `passed` -> `finish` (4 assistant requests, 2 validation runs). The synthetic model records the redirect probe with zero forwarded requests and a masked key.
- Layout audits at 1280/768/390/360 all report `scrollWidth == innerWidth`; first Tab lands on the visible `.skip-link` with a 3px outline and Enter reaches `#main`.
- UI artifact: id `15978013239`, size `11,492,130` bytes, digest `sha256:b41f4577bbcf1931e0c19505feadd42b0b43e428ada34f4fda7861b2b9383e1d`.

## Not claimed

- No real third-party model endpoint or real user key was used in acceptance.
- The runner remains a resource-limited subprocess, **not a security sandbox**, and does not isolate the network. pytest may build a full `longrepr` before the plugin receives the report; that internal construction is not controlled by the budget.
- No team login, multi-tenant permissions or production hosted execution exists in 0.1.5.
- The author is Dazhao per the build instruction; the user's global preference says shiyi for all works. This conflict is recorded rather than silently resolved.

## Next gate

Tag the exact verified commit as `v0.1.5` and publish release notes after the same-SHA CI run is green.
Do not move an existing tag or reuse a version for later changes.
