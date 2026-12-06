# AI capabilities

The assistant is a **task chain on one regression**, not four unrelated chat endpoints. Code path: `test_foundry/app/assistant.py`, prompts in `test_foundry/prompts/`, client in `test_foundry/adapters/model_api.py`.

## 1. Scope preparation

Entry: the prepare form on `/app/assistant`, submitted to `POST /app/assistant/tasks`.

Before any request, `prepare_scope` builds:

- project name, summary and contract;
- the selected behavior node with expected result and source location;
- the defect snapshot's text-file inventory (names and hashes, not unreferenced contents);
- only the selected source line span;
- the explicit "send scope" shown to the user;
- whether the user authorized at most two controlled validation runs for a target case.

Request count is 0. The user must confirm before the model is called. Unselected file bodies, the API key and other projects are not included. `prepare_task` stores the current configuration generation, a hash of the base URL, model, encrypted key and update time; the task is bound to that generation.

## 2. Registered-tool planning

Entry: `POST /app/assistant/{task_id}/run`.

`execute_task` first claims the task with a conditional `UPDATE ... WHERE status IN ('prepared', 'error')`. Only one concurrent request can win; a second request does not run the model or overwrite the trace. `POST /app/assistant/{task_id}/cancel` sets a running task to `cancelled`; deletion or replacement of the AI configuration changes the generation and stops any further model call with `cancelled`.

The planner has at most **3 tool steps** and at most **4 total model requests**. It can only choose from:

| Tool | What the application returns |
|---|---|
| `read_behavior` | the selected behavior record and expected result |
| `search_existing_tests` | matching test names/content in the chosen snapshot |
| `read_source_span` | a validated line span from a chosen snapshot |
| `read_contract` | the project contract text |
| `validate_candidate` | only when the user checked validation authorization and supplied a current target case/version: one red or green run through the same service binding, with at most two runs per task |

`validate_candidate` accepts only `case_id`, `version_id` and `mode`; it rejects a mode other than
`red`/`green`, resolves the project and snapshot on the server, and never accepts a shell, URL or
source body from the model. An unauthorized call returns a denial observation and runs nothing.
The target and both snapshots are fixed by the persisted confirmation plan. The store re-reads that
plan in the same transaction as the budget reservation, checks the current test version/digest, both
red/green snapshot ids/digests, project pointers and budget/timeout/command, and rejects a mismatch
with a new-confirmation request. The runner-start boundary repeats the project-pointer check and
`create_run` binds both pointers atomically; a changed plan cannot start an old confirmation.
The run uses a deterministic, bounded `assistant:<binding-hash>:<mode>` key (the binding covers
task, case and version), so a duplicate tool call is idempotent and cannot bind a different target
or revision. The key stays under the store's 80-character column and the red/green keys cannot
collide by truncation. The observation includes the
run id, status, summary, exit code, duration, target node ids and bounded per-case results; it is
also written to the trace as type `validation`. A task can observe red then green and change its
next behavior from another validation to `finish` or to a source read. At most two validation runs
are allowed; the count is derived from the persisted trace, so a retry cannot reset it. A process
crash during a run is recovered by the normal interrupted-run/task path; the trace and run id are
the observable record. The model is never given a generic execution tool.

The application executes the tool and returns the observation to the model; the model chooses the next action from that observation. It cannot ask the runner to execute arbitrary code. If the model does not `finish` inside a tool step, the task is rejected rather than silently generating a proposal.

The confirmation page and persisted plan describe the execution boundary, not a sandbox guarantee: the platform copies the selected snapshot into a fresh temporary workspace and writes the selected test/fixture there; the pytest child is resource-limited (timeout, output cap, process-tree cleanup) but does not isolate the filesystem or network. The page says that tests or code under test may still write outside the temporary directory or access the network and that only trusted code should be run; it keeps showing the plan digest for the authorization fields.

`request_count` is incremented and persisted **before** each model request is sent, so timeouts, 429s and network failures are counted; a request that never leaves the process is not. Each request re-checks the captured configuration generation and refuses to send after a change or deletion.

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

The generated test is always shown as an editable draft. It is never auto-run. A separately authorized
`validate_candidate` call can run an already stored/current target version, which is how the planner
observes real red/green results without turning the generated draft into an automatic execution.

## 4. Apply to a test draft

Entry: `POST /app/assistant/{task_id}/apply`.

`draft_new` creates a version 1 draft; `revise_existing` appends a new version to the captured case. `apply_assistant_task` writes the case, version and `applied_version_id` in one transaction using deterministic UUIDv5 ids derived from the task. Re-applying a completed task returns the same result, including after a retry or concurrent duplicate; there is no half-applied state. If another edit advanced the target version, apply returns `VersionConflict` and rolls back rather than overwriting.

The operator then reviews the test text and explicitly runs red/green on the project workbench. AI output and run evidence are separate; a generated test is not "verified" until the same current version has both a red run whose named target assertion failed and a green run whose same named target passed.

## BYOK and failure handling

`OpenAICompatibleClient` supports only OpenAI-compatible Chat Completions. It requires HTTP(S), rejects embedded credentials, sets `follow_redirects=False`, and reports 3xx as an error so Authorization is not forwarded to another destination. 401/403, 429, timeout, network failure, non-JSON and non-object responses get distinct readable messages.

Keys are encrypted by `KeyVault` with a locally generated Fernet key. The page shows a `sk-...abc` 3+3 mask. Saving a new config clears `verified_at`; "verified" is written only after the user actively tests the connection. Deleting a config does not delete tests or runs. A config generation change or deletion after scope confirmation cancels the task before its next request; it does not silently use the new endpoint.

## Demo evidence

`scripts/synthetic_model.py` is a local OpenAI-compatible server with `/metrics` and a deliberate `/redirect` probe. `scripts/ui_evidence.py` uses it to exercise the real HTTP path, records the assistant task trace, exports the test and JUnit, and captures four viewport classes. It is intended for CI and does not use a real model key.

Expected synthetic browser traces: the ordinary assistant is `read_behavior` -> `search_existing_tests` -> `finish` (two read tools, three planner steps; request count 4). The separate authorized validation task is `validate_candidate(red)` -> observe `reproduced` -> `validate_candidate(green)` -> observe `passed` -> `finish` (two validation runs, request count 4). It proves the next tool depends on the real run status, not a canned trace. The `BranchModel` unit test separately drives an empty search to `read_source_span` and a non-empty search to `read_contract`; the validation unit tests cover an unauthorized denial and an `unexpected_pass` observation that changes the next tool. Redirect probe: target requests 0, no Authorization received at the target.

## Limits

- Not a code-writing agent with arbitrary tools; the tool list is closed.
- Not a general test executor: pytest runs only from the explicit workspace button or a separately authorized `validate_candidate` tool, never from arbitrary model input.
- Model quality is not guaranteed; references make review possible, not correctness automatic.
- The endpoint is user-supplied. The app cannot verify that a third-party provider will not retain prompts.
