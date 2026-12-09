# Changelog

## 0.1.7 — 2026-12-09

- TF-P1: pytest is now a declared runtime dependency (`pytest>=8.2,<9`) instead of a dev-only extra. A wheel-only install can therefore start the product's controlled runner and complete the red/green path without installing the dev extra.
- The wheel CI job now installs in a fresh environment outside the checkout with only the wheel and its declared runtime dependencies, clears `PYTHONPATH`, and runs the real service/runner against the same test on defect and fixed snapshots. It records interpreter, site-packages, pytest version, installed package digest, both exit codes, JUnit XML and a result JSON.
- The existing entry-point, packaged-template and prompt checks remain; the clean runtime red/green check is additional evidence, not a substitute for those checks.

## 0.1.6 — 2026-12-06

- TF-O5: the confirmation plan and assistant scope now state the real boundary: the platform creates a fresh temporary workspace, copies the selected snapshot and writes the selected test/fixture there; the pytest child is resource-limited but is not a filesystem or network sandbox. Tests or code under test may still write outside the temporary directory or access the network; only trusted code should be run.
- The confirmation page labels the validation as resource-limited, not sandboxed, and continues to show the persisted plan digest. The plan digest still covers `write_scope` and `network`; tests assert the confirmation text, the digest match, and the absence of the old absolute no-network claim.

## 0.1.5 — 2026-12-06

- TF-O3b: the persisted confirmation plan is now the only validation authorization source. The store re-reads the task plan in the same transaction as the budget reservation and checks the test version/SHA-256, both red/green snapshot ids and digests, the current project pointers, and the run budget/timeout/command. A mismatch is rejected before a runner starts and requires a fresh confirmation.
- The runner-start boundary also receives the confirmed plan and performs an atomic project-pointer check on `create_run`; the confirmation page displays the plan digest.
- Added barrier and regression tests for changed red/green pointers, changed snapshot digests, changed resource limits, stale case/version, cancellation before the durable start marker, and cancellation after the marker (the marker is the cancel/start linearization point; the started run may finish and its terminal evidence remains visible).
- `validation_plan_digest` hashes only authorization fields, not display labels. Version and UI evidence labels move to `0.1.5`; old tags stay at their original commits.

## 0.1.4 — 2026-12-06

- TF-O3a: assistant cancellation now closes the model-return-to-tool window; the returned tool is checked against the live task, and validated tools re-check running state before and after the atomic reservation.
- TF-O3a: target version id/digest, both snapshot digests, mode, run budget, timeout, command, write scope and network policy are bound at preparation and revalidated in the store transaction. Reservations are idempotent per mode and budget-charged atomically.
- TF-O3a: validation trace entries (`validation_reserved`, `validation_started`, terminal `validation`) are persisted at each stage, so cancellation or interruption after start leaves a durable run id and terminal writes remain idempotent.
- TF-O4: confirmation page now shows the exact target test version and SHA-256, red/green snapshot digests, budget, timeout, command, write scope and network policy.
- Version and evidence labels move to `0.1.4`; `v0.1.0`–`v0.1.3` stay at their original commits.

## 0.1.3 — 2026-12-06

- TF-O1: generated tests now live in a fresh `tests/__tf_generated_<run>/` namespace. Existing `tests/test_regression.py`, `tests/conftest.py` and project fixtures are preserved; parent fixtures remain discoverable. The runner never calls `tests_dir.mkdir()` on an existing directory.
- TF-O2: every imported file is bounded to the selected directory; internal file links are accepted, out-of-root file links and directory links are rejected before persistence. POSIX uses dirfd + `O_NOFOLLOW`; Windows documents resolved-path/inode checks as best effort.
- TF-O3: added user-authorized `validate_candidate` planning tool for a stored current target: red/green only, at most two runs, deterministic idempotent run keys, bounded observations written to the trace, denial without authorization. The synthetic HTTP/browser flow shows red `reproduced` -> green `passed` -> finish; unit tests cover denial and an `unexpected_pass` branch to `read_source_span`.
- TF-O4: UI evidence is Chromium-only at 1280/768/390/360, including new 360 workspace/settings/run screenshots; the run audits horizontal overflow and keyboard focus/skip-link behavior.
- Version and evidence labels move to `0.1.3`; `v0.1.0`, `v0.1.1` and `v0.1.2` tags/Releases stay at their original commits.

## Unreleased

- TF-R3b: the JUnit subprocess plugin now charges node ids, messages, exception text and collection errors against one run-wide byte budget. Once the budget is exhausted it retains no further reports and writes a truncation marker, so the service reports `unverified` instead of a credible pass. The plugin no longer stringifies arbitrary `longrepr` objects; pytest's own internal report construction remains outside this boundary and is not claimed to be a full memory sandbox.

## 0.1.2 — 2026-12-05

- TF-R1: bind red/green conclusions to a named target test function; missing, skipped, duplicate, non-target, empty and unparseable JUnit results are `unverified`, not pass. Verification requires the same current version and same target set.
- TF-R2: confirmation now binds project, current test version, test digest, revision digest, mode and targets; stale pages and non-current versions are rejected. Reused `run_key` with different parameters is a conflict; a version changed mid-run becomes `stale`; status recomputation uses a conditional current-version update.
- TF-R3: stdout/stderr are drained and bounded while the process runs; JUnit has a hard read cap; timeouts terminate the process tree; startup recovers `queued`/`running` runs as `interrupted`. The runner is still not a security sandbox.
- TF-R4: atomic assistant-task claim; configuration generation captured at preparation and checked before every request; request count increments before sending and includes failures; cancel/delete-config paths stop further calls; apply writes case, version and task result in one idempotent transaction.
- New migration `9a1f4c2d7b30` adds run targets and assistant configuration generation; adversarial tests cover stale pages, key conflicts, target mismatch, truncation, recovery, concurrent claim/apply and failure counting.
- Version and evidence labels move to `0.1.2`; the `v0.1.0` and `v0.1.1` tags and Releases stay at their original commits.

## 0.1.1 — 2026-12-05

- Documentation/evidence correction only; product behavior and API are unchanged from 0.1.0.
- Clarified the synthetic browser trace: two read tools (`read_behavior`, `search_existing_tests`) then `finish`; the result-dependent branch is covered separately by `BranchModel`.
- Fixed mobile evidence overflow at 390/360 and isolated runtime keys/databases from the uploaded artifact.

## 0.1.0 — 2026-12-05

- First build: immutable defect/fixed source snapshots, behavior tree, versioned pytest and fixture editor.
- Real controlled pytest runner with 30s timeout, 200 KB output cap, JUnit parsing and idempotent runs.
- Red/green evidence binds the same test version to the corresponding snapshots; exports JUnit, test, fixture and project JSON.
- OpenAI-compatible BYOK model configuration with encrypted key, explicit connection test and no redirect following.
- Four AI capabilities on one regression task: source-referenced judgment, explanation, editable pytest generation, and a registered-tool planning trace with result-dependent next actions.
- FastAPI/Jinja single-user local bench, four width-class browser evidence, Alembic initial migration and wheel packaging.
