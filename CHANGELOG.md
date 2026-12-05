# Changelog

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
