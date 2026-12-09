# Architecture

## Shape

```
iface/        FastAPI routes, Jinja pages, CLI
app/          application services: project/test lifecycle, assistant orchestration
domain/       immutable records and pure quality/parsing rules
ports/        Store, SourceImporter, PytestRunner, ModelClient protocols
adapters/     SQLite/SQLAlchemy, filesystem importer, subprocess runner, model HTTP, Fernet vault
migrations/   Alembic initial schema
```

The domain and application layers do not import FastAPI, SQLAlchemy, Jinja or the model SDK.

## Core objects

- `Project`: name, contract, summary, immutable defect/fixed `SourceRevision` references.
- `SourceRevision` / `SourceFile`: snapshot digest, relative path, SHA-256, text content.
- `BehaviorNode`: numbered expected behavior, type, priority, source path/line and optional parent.
- `TestCase` / `TestVersion`: stable case identity plus append-only test/fixture versions.
- `ValidationRun` / `RunCase`: bound project, test version, source revision, mode, target node ids, fixed command, result, idempotency key.
- `AssistantTask`: scope, selected snapshots/behavior, configuration generation, request count, trace, proposal, apply result.
- `AIConfig`: base URL, model, encrypted key, masked preview, `verified_at`.

## Import and transaction boundaries

`FileSystemSourceImporter` resolves a relative directory under `TEST_FOUNDRY_IMPORT_ROOT`, rejects escape attempts, counts at most 100 text files, caps each file at 200 KB, ignores binary files and hashes every included file. The project creation transaction writes both immutable revisions and their file rows; if the two revision digests are equal, the import is rejected before project rows are committed.

Saving a test uses compare-and-swap:

```
UPDATE ... WHERE case_id = ? AND version = expected_version
```

The service checks `expected_version` and raises `VersionConflict` instead of overwriting. Applying an assistant proposal uses the same rule against the captured target version and writes the case, version and task result in one transaction.

A run start must match the page confirmation: project, test version, test digest, source revision digest, mode, target ids and the current version. For assistant validation, the persisted confirmation plan is authoritative: the reservation transaction checks both red/green snapshot ids and digests plus budget/timeout/command, and the runner-start boundary plus `create_run` re-check the current project pointers atomically. A stale page, a changed confirmation plan or a version that is no longer current is rejected before a process starts. The same `run_key` with different project/version/snapshot/mode/targets is a `RunKeyConflict`, not a cached result. The confirmation page presents the same resource-limited, non-sandbox boundary described below; it does not claim filesystem or network isolation.

Source import checks every file, not just the top directory. File symlinks are read only when `resolve(strict=True)` stays inside the selected directory; file and directory links outside it are rejected before the snapshot is stored. POSIX uses directory descriptors plus `O_NOFOLLOW`; Windows performs resolved-path and inode checks and is documented as best effort rather than an atomic sandbox.

## Runs and evidence

`PytestRunner` copies the selected immutable snapshot to a temporary directory, keeps existing `tests/` files and fixtures, writes the selected test version into a fresh `tests/__tf_generated_<run>/test_regression.py`, and writes an optional generated fixture as `tests/__tf_generated_<run>/conftest.py`. The parent `tests/conftest.py` remains discoverable, so project fixtures can be used without overwriting them. It then executes:

```
python -m pytest tests/__tf_generated_<run>/test_regression.py::<target> -q -s --maxfail=5 -p no:cacheprovider --junitxml=...
```

No shell is used and the command is not model-controlled. Only the confirmed target node ids are selected; if none are persisted the runner derives them from the test source. stdout and stderr are drained by reader threads while the process runs, and each stream keeps at most 200 KB in memory; the rest is discarded and marked truncated. JUnit is read with a hard 200 KB limit. A timeout or interrupt terminates the process tree (`taskkill /F /T` on Windows, `killpg(SIGKILL)` on POSIX) and is reported as timed out, not as a test failure. JUnit is parsed into per-test outcomes.

Status rules:

- red + named target assertion failure => `reproduced`
- red + named target pass => `unexpected_pass`
- green + named target pass => `passed`
- green + named target failure => `still_failing`
- target missing/duplicate/skipped, non-target failure, all-skipped, empty or truncated JUnit, or an unparseable assertion => `unverified`
- collection/execution problem => `error`
- the test version changed while the run executed => `stale`
- the process was interrupted or timed out before a conclusion => `interrupted`/`error`, never pass

A case is `verified` only when its **current** version has, for the **same target set**, both a `reproduced` red run and a `passed` green run. The update is conditional on the observed current version, so a concurrent save of a newer version cannot inherit the old conclusion. Historical runs do not promote a newer version.

## Idempotency and recovery

- Run creation is keyed; retries with an identical identity return the original row, while a reused key with different parameters is rejected.
- A run is written as `queued` before the subprocess starts, `running` during execution and finalized after parsing. On startup, leftover `queued`/`running` runs are marked `interrupted` with a note that no conclusion was formed; they can be re-run. The stored test version and edits remain.
- Assistant tasks are persisted at each stage (`prepared` -> `running` -> `completed`/`error`/`cancelled`/`interrupted` -> `applied`). `execute_task` atomically claims `prepared`/`error` with a conditional update; only one concurrent caller proceeds. Startup recovery marks leftover `running` tasks `interrupted`.
- Applying a task is a single transaction with deterministic ids; a duplicate apply returns the original result and a moved target raises `VersionConflict`.
- Exports are built from the same stored run/project objects used by pages.

## Security boundary

The runner is a **resource-limited local subprocess**, not a security sandbox. It does not isolate the network, the user account or all filesystem reads available to the test. The help page and README state this; untrusted code should only be run inside an OS/container boundary provided by the operator. Process-tree termination improves cleanup on timeout; it does not make the runner a sandbox.

The model client only supports an HTTP(S) OpenAI-compatible Chat Completions endpoint, rejects embedded credentials, disables redirect following and sends Authorization only to the configured origin. The key is encrypted at rest by `KeyVault`; the page renders a 3+3 mask. Saving a config does not call the model; only an explicit connection test or an assistant task does. Assistant tasks store the configuration generation at preparation and re-check it before every request.

## Dependencies and migrations

FastAPI, Jinja2, SQLAlchemy, Alembic, Typer, httpx, cryptography and pytest, managed by `uv` with a lockfile. Python 3.10–3.12. pytest is a runtime dependency because the product's controlled runner invokes `python -m pytest`. The initial migration `22b925bd9b67_initial_schema.py` creates the schema; `9a1f4c2d7b30_adversarial_guards.py` adds `validation_runs.targets_json` and `assistant_tasks.config_generation`. Migration tests cover empty upgrade/downgrade in CI. The wheel job installs outside the source tree, checks that templates and prompts are packaged, and then runs the real service/runner red/green path in a clean environment with only the wheel's declared runtime dependencies.

## Known limits

- Single-user local install; no login, permissions or shared workspace.
- Python/pytest only; no arbitrary command runner.
- Model calls are optional; without a configured endpoint the manual flow still works.
- No background queue; a run holds a request until the subprocess finishes or times out.
- Browser evidence and project tests are verified in GitHub CI, not claimed from local execution.
