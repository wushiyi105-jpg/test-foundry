# Install and operate

## Requirements

- Python 3.10, 3.11 or 3.12
- `uv`
- Linux/macOS or Windows; the runner command uses `sys.executable`
- For the browser evidence only: Playwright Chromium

## Install

For a wheel-only install, the platform's runtime dependencies include pytest, so the controlled
red/green runner works without the dev extra:

```bash
uv build --wheel
uv venv .venv
uv pip install --python .venv/bin/python dist/*.whl
.venv/bin/alembic upgrade head
.venv/bin/test-foundry serve --host 127.0.0.1 --port 8000
```

On Windows, use `.venv\Scripts\python.exe`, `.venv\Scripts\alembic.exe` and
`.venv\Scripts\test-foundry.exe`. An install from the source checkout for development can instead
use `uv sync --locked --extra dev`; the dev extra is not required for product execution.

The CI wheel job installs in a fresh environment outside the checkout with only the wheel and its
declared runtime dependencies, clears `PYTHONPATH`, and runs the real service/runner red/green path.
Its `wheel-runtime` artifact contains JUnit XML and a result JSON with both exit codes, interpreter,
site-packages path, pytest version and installed package digest.

Open `http://127.0.0.1:8000`. The default database is `data/runtime/test-foundry.db`; the default import root is `data`.

## Demo

In the UI choose **新建**, then:

- name: `会员免运边界`
- summary: `会员在 3000 分应免运，缺陷版仍收 300。`
- contract: `2999 分收 300；3000 分收 0；普通用户从 5000 分免运。`
- defect path: `demo_project/buggy`
- fixed path: `demo_project/fixed`

Add a behavior at `src/demo_shop/shipping.py:5`, then use the test editor or the assistant. The demo test is:

```python
from demo_shop.shipping import shipping_fee


def test_member_shipping_boundary(member_cases):
    for points, expected in member_cases:
        assert shipping_fee("member", points) == expected
```

with fixture:

```python
import pytest


@pytest.fixture
def member_cases():
    return [(2999, 300), (3000, 0), (5000, 0)]
```

The defect charges 300 at 3000, so the second assertion fails (`assert 300 == 0`); the fix returns 0 and passes.

## CLI

```bash
uv run test-foundry --help
uv run test-foundry add-project --name "..." --summary "..." --defect demo_project/buggy --fixed demo_project/fixed
uv run test-foundry validate
uv run test-foundry export-project <project_id> --output project.json
```

## Configuration

Environment variables (see `.env.example`):

- `TEST_FOUNDRY_DATA_DIR` — runtime directory, default `data/runtime`
- `TEST_FOUNDRY_DATABASE_URL` — SQLAlchemy URL, default SQLite in the runtime directory
- `TEST_FOUNDRY_IMPORT_ROOT` — the only root from which source directories may be imported
- `TEST_FOUNDRY_RUN_TIMEOUT` — seconds, default 30

The Fernet key is generated under the runtime directory on first use. Do not commit it. The model key is entered in **设置 → 模型接入**, encrypted at rest and never echoed in full.

## Supported inputs and exports

Inputs are text source trees; binary files are skipped, maximum 100 files per snapshot and 200 KB per file. File symlinks are accepted only when their resolved target stays inside the selected directory; directory links and out-of-root links are rejected. Pytest is the only test framework in 0.1.7 and is a runtime dependency of the platform, so a wheel-only install can execute the controlled red/green runner without the dev extra. A run selects only the confirmed test function in a fresh `tests/__tf_generated_<run>/test_regression.py` namespace, so an existing `tests/` tree and its `conftest.py` fixture remain intact; output is bounded while it streams rather than clipped after completion.

Exports:

- project JSON (`/exports/projects/{id}.json`)
- JUnit (`/exports/runs/{run_id}/junit.xml`)
- test source (`/exports/cases/{case_id}/test.py`)
- fixture source (`/exports/cases/{case_id}/conftest.py`)
- assistant task JSON (`/exports/assistant/{task_id}.json`)

## Recovery

- A failed migration: inspect `alembic current`, then `alembic upgrade head`; do not delete the database without a backup.
- A failed run: open the run detail, read `error`/`stderr`; the test version and source snapshot remain.
- An interrupted run or assistant task left by a crash: application/CLI startup marks it `interrupted` with a note that no conclusion was formed; re-run it. It is never converted to `passed`.
- A version conflict: reload the workspace, copy your edit, save against the new version.
- A page opened before a newer test version was saved: the run is rejected; reload and confirm the current version.
- A model failure: the task is persisted as `error`; the manual editor still works.
- A changed or removed model config after confirmation: the task becomes `cancelled` before the next request; re-prepare the scope to use the new config.
- A removed model config does not remove tests or runs.

## Verification boundary

The runner is a subprocess with a 30-second timeout, streamed 200 KB per-stream caps, process-tree termination and JUnit parsing, **not a security sandbox** and not network-isolated. Use a container or VM for untrusted source. Do not use real production credentials in a test. The project's own tests and the browser flow are designed to run in GitHub Actions; until the CI run is green, no test-pass claim is made.
