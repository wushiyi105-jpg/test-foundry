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
- `ValidationRun` / `RunCase`: bound project, test version, source revision, mode, fixed command, result, idempotency key.
- `AssistantTask`: scope, selected snapshots/behavior, request count, trace, proposal, apply result.
- `AIConfig`: base URL, model, encrypted key, masked preview, `verified_at`.

## Import and transaction boundaries

`FileSystemSourceImporter` resolves a relative directory under `TEST_FOUNDRY_IMPORT_ROOT`, rejects escape attempts, counts at most 100 text files, caps each file at 200 KB, ignores binary files and hashes every included file. The project creation transaction writes both immutable revisions and their file rows; if the two revision digests are equal, the import is rejected before project rows are committed.

Saving a test uses compare-and-swap:

```
UPDATE ... WHERE case_id = ? AND version = expected_version
```

The service checks `expected_version` and raises `VersionConflict` instead of overwriting. Applying an assistant proposal uses the same rule against the captured target version.

## Runs and evidence

`PytestRunner` copies the selected immutable snapshot to a temporary directory, writes the selected test version as `tests/test_regression.py` and optional fixture as `conftest.py`, then executes:

```
python -m pytest tests -q --maxfail=5 -p no:cacheprovider --junitxml=...
```

No shell is used, the command is not model-controlled, output is truncated at 200 KB and the process timeout is 30 seconds. JUnit is parsed into per-test outcomes. The run key is a hash of project, case version, source revision, mode and command; a repeated key returns the stored run rather than launching another process.

Status rules:

- red + target failure => `reproduced`
- red + target pass => `unexpected_pass`
- green + pass => `passed`
- green + failure => `still_failing`
- collection/execution problem => `error`

A case is `verified` only when its **current** version has both a `reproduced` red run and a `passed` green run. Historical runs do not promote a newer version.

## Idempotency and recovery

- Run creation is keyed; retries with the same key return the original row.
- A run is written as pending before the subprocess starts and finalized after parsing. A crash leaves a pending record that is visible as pending, not silently passed.
- Assistant tasks are persisted at each stage (`prepared` -> `running` -> `completed`/`error` -> `applied`). A duplicate apply returns the existing version only if it is the same proposal; a moved target is rejected.
- Exports are built from the same stored run/project objects used by pages.

## Security boundary

The runner is a **resource-limited local subprocess**, not a security sandbox. It does not isolate the network, the user account or all filesystem reads available to the test. The help page and README state this; untrusted code should only be run inside an OS/container boundary provided by the operator.

The model client only supports an HTTP(S) OpenAI-compatible Chat Completions endpoint, rejects embedded credentials, disables redirect following and sends Authorization only to the configured origin. The key is encrypted at rest by `KeyVault`; the page renders a 3+3 mask. Saving a config does not call the model; only an explicit connection test or an assistant task does.

## Dependencies and migrations

FastAPI, Jinja2, SQLAlchemy, Alembic, Typer, httpx and cryptography, managed by `uv` with a lockfile. Python 3.10–3.12. The initial migration `22b925bd9b67_initial_schema.py` creates the schema and indexes; migration tests cover empty upgrade/downgrade in CI. The wheel job installs outside the source tree and checks that templates and prompts are packaged.

## Known limits

- Single-user local install; no login, permissions or shared workspace.
- Python/pytest only; no arbitrary command runner.
- Model calls are optional; without a configured endpoint the manual flow still works.
- No background queue; a run holds a request until the subprocess finishes or times out.
- Browser evidence and project tests are verified in GitHub CI, not claimed from local execution.
