# AI capabilities

The assistant is a **task chain on one regression**, not four unrelated chat endpoints. Code path: `test_foundry/app/assistant.py`, prompts in `test_foundry/prompts/`, client in `test_foundry/adapters/model_api.py`.

## 1. Scope preparation

Entry: the prepare form on `/app/assistant`, submitted to `POST /app/assistant/tasks`.

Before any request, `prepare_scope` builds:

- project name, summary and contract;
- the selected behavior node with expected result and source location;
- the defect snapshot's text-file inventory (names and hashes, not unreferenced contents);
- only the selected source line span;
- the explicit "send scope" shown to the user.

Request count is 0. The user must confirm before the model is called. Unselected file bodies, the API key and other projects are not included.

## 2. Registered-tool planning

Entry: `POST /app/assistant/{task_id}/run`.

The planner has at most **3 tool steps** and at most **4 total model requests**. It can only choose from:

| Tool | What the application returns |
|---|---|
| `read_behavior` | the selected behavior record and expected result |
| `search_existing_tests` | matching test names/content in the chosen snapshot |
| `read_source_span` | a validated line span from a chosen snapshot |
| `read_contract` | the project contract text |

The application executes the tool and returns the observation to the model; the model chooses the next action from that observation. It cannot ask the runner to execute arbitrary code. If the model does not `finish` inside a tool step, the task is rejected rather than silently generating a proposal.

The branch is observable: with `BranchModel`, an empty `search_existing_tests` observation leads to `read_source_span`; a non-empty one leads to `read_contract`. CI runs both branches.

## 3. Judgment, explanation and test generation

The proposal call returns four sections:

- `judgment`: whether the observed behavior is a defect and why;
- `explanation`: concise reasoning for a reviewer;
- `generated`: `test_name`, `test_content`, `fixture_content`, `repro_steps`, `refs`, `plan`;
- `plan`: `draft_new` or `revise_existing` plus the target.

Validation is strict:

- every `refs` entry is a non-empty `path:start-end` string;
- the path must belong to the selected snapshot;
- start/end must be positive and within the real file line count;
- a missing/empty ref, an out-of-scope file or an invalid span moves the task to `error` and creates no candidate.

The generated test is always shown as an editable draft. It is never auto-run.

## 4. Apply to a test draft

Entry: `POST /app/assistant/{task_id}/apply`.

`draft_new` creates a version 1 draft; `revise_existing` appends a new version to the captured case. The apply records the resulting case/version and changes the task to `applied`. Re-applying the same task returns the original result. If another edit advanced the target version, apply returns `VersionConflict` rather than overwriting.

The operator then reviews the test text and explicitly runs red/green on the project workbench. AI output and run evidence are separate; a generated test is not "verified" until the same version passes both checks.

## BYOK and failure handling

`OpenAICompatibleClient` supports only OpenAI-compatible Chat Completions. It requires HTTP(S), rejects embedded credentials, sets `follow_redirects=False`, and reports 3xx as an error so Authorization is not forwarded to another destination. 401/403, 429, timeout, network failure, non-JSON and non-object responses get distinct readable messages.

Keys are encrypted by `KeyVault` with a locally generated Fernet key. The page shows a `sk-...abc` 3+3 mask. Saving a new config clears `verified_at`; "verified" is written only after the user actively tests the connection. Deleting a config does not delete tests or runs.

## Demo evidence

`scripts/synthetic_model.py` is a local OpenAI-compatible server with `/metrics` and a deliberate `/redirect` probe. `scripts/ui_evidence.py` uses it to exercise the real HTTP path, records the assistant task trace, exports the test and JUnit, and captures four viewport classes. It is intended for CI and does not use a real model key.

Expected synthetic browser trace: `read_behavior` -> `search_existing_tests` -> `finish` (two read tools, three planner steps); request count 4, with five model requests total including the explicit connection test. The `BranchModel` test separately drives an empty search to `read_source_span` and a non-empty search to `read_contract`, proving that the next action depends on the observation. Redirect probe: target requests 0, no Authorization received at the target.

## Limits

- Not a code-writing agent with arbitrary tools; the tool list is closed.
- Not a test executor: only the user's explicit run button invokes pytest.
- Model quality is not guaranteed; references make review possible, not correctness automatic.
- The endpoint is user-supplied. The app cannot verify that a third-party provider will not retain prompts.
