# Test Foundry

Turn one fixed Python defect into a regression test that can prove it would have caught the bug.

Test Foundry is a single-user local bench for maintainers who want more than an AI-written test
suggestion. Import a defect snapshot and a fixed snapshot, define the expected behavior, generate
or hand-write an editable pytest file, then run the **same test version** against both snapshots:
red on the defect, green on the fix. The run detail keeps the command, exit code, JUnit cases,
assertion message, source digest and test digest together.

## The complete path

1. Import two immutable source directories (defect and fixed).
2. Add a behavior node with an expected result and source line.
3. Ask the assistant for a source-referenced candidate, or write a test manually.
4. Edit and save a version. Old versions are never overwritten.
5. Confirm the exact test target and version, then execute the defect-red and fixed-green runs.
6. Inspect the actual assertion, download `junit.xml`, the pytest file and the project JSON.

The bundled demo is a member shipping threshold: a member at exactly 3,000 minor units should pay
zero shipping. The defect charges 300; the fix returns 0. The same test fails at that assertion on
the defect and passes on the fix.

## Run locally

```bash
uv sync --locked --extra dev
uv run test-foundry serve --host 127.0.0.1 --port 8000
```

For a wheel-only install, pytest is a declared runtime dependency; the clean-install command and
the external red/green acceptance are documented in `docs/INSTALL.md`.

The default import root is `./data`; the demo lives at `demo_project/buggy` and
`demo_project/fixed`. Runtime state goes to `data/runtime`, which is not committed.

```bash
uv run test-foundry add-project \
  --name "Member shipping boundary" \
  --summary "Members at 3000 should receive free shipping." \
  --defect demo_project/buggy --fixed demo_project/fixed
```

## AI boundary

The assistant uses an OpenAI-compatible Chat Completions endpoint configured with your own Base URL,
model and key. Saving configuration does not send a request. A connection test only runs when you
click it. The assistant first shows the exact project/behavior/file scope, then uses registered
read tools before producing a structured judgment, explanation, pytest candidate and plan trace.
Every source reference must resolve to a real `path:start-end` in the selected snapshot. Nothing is
applied without a user action, and applying only creates or revises a draft.

Model output is a candidate. Only the controlled pytest run creates a red/green conclusion, and only
when the same named test function actually produced the observed assertion failure and the observed
pass. A skipped, missing, duplicated or non-target result is `unverified`, never a pass.

## Verification boundary

The runner copies the selected immutable snapshot into a temporary directory, keeps the project's own
`tests/` files and fixtures intact, writes the selected test into a fresh
`tests/__tf_generated_<run>/test_regression.py` namespace, and runs only the confirmed targets:
`python -m pytest tests/__tf_generated_<run>/test_regression.py::<target> -q -s --maxfail=5 -p no:cacheprovider
--junitxml=...`. Parent `tests/conftest.py` fixtures remain available; generated files never overwrite
`tests/test_regression.py` or an existing fixture. Source imports accept file symlinks only when the
resolved target stays inside the selected directory; directory links and out-of-root file links are
rejected before any snapshot is stored. A 30-second timeout terminates the process tree
(`taskkill /T` on Windows, `killpg` on POSIX). stdout and stderr are drained while the process runs
and each stream is capped at 200 KB; excess is discarded, not buffered. A JUnit file over the cap is
marked truncated and the run is `unverified`. It does not accept model-supplied shell commands. A
normal subprocess is **not a security sandbox** and does not isolate the network; run only trusted
code.

On startup, leftover `queued`/`running` runs and assistant tasks are marked `interrupted` with an
explicit note and can be re-run. Saving a new test configuration prevents an older confirmed page
from starting a run, and a run that finishes after the test version changed is stored as `stale`.

## Project shape

- `test_foundry/domain`: status classification, JUnit parsing, test validation.
- `test_foundry/app`: project/version/run use cases and assistant planning.
- `test_foundry/ports`: store, importer, runner and model contracts.
- `test_foundry/adapters`: SQLite/SQLAlchemy, filesystem snapshots, pytest runner, BYOK model API.
- `test_foundry/iface`: FastAPI/Jinja routes and the Typer CLI.
- `migrations`: replayable empty-database migrations, including target/config-generation guards.
- `data/demo_project`: real defect/fixed pair used by the red-green proof.

Read `docs/PRODUCT_BRIEF.md`, `docs/PAGES.md`, `docs/AI_CAPABILITIES.md`,
`docs/ARCHITECTURE.md` and `docs/PRODUCT_STANDARD.md` before changing the product boundary.

## Author

Dazhao · GitHub [@wushiyi105-jpg](https://github.com/wushiyi105-jpg) · 17382987315

MIT licensed.
