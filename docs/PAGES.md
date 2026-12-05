# Page map

The app exposes 31 business routes (plus health check, OpenAPI and static mount) and 13 Jinja pages. All write actions are ordinary HTML forms; no client-side state is required for the main flow.

| Template | Route | Role | Main action | Empty / error / success states | Mobile treatment |
|---|---|---|---|---|---|
| `landing.html` | `/` | Explains the defect-to-regression promise | Open the bench, read limits | "not a sandbox" boundary note; no fake customer counts | Single column; hero and example findings stack |
| `dashboard.html` | `/app` | Project work queue | New import; open project; settings | Empty state explains first import; project cards show verified/draft counts | Cards become a vertical list; actions remain 44px targets |
| `project_new.html` | `/app/projects/new` | Import a defect/fixed pair | Read and build immutable snapshots | Invalid relative path, too many files, oversized file, identical snapshots all render a form error | One column; source path fields stack |
| `workspace.html` | `/app/projects/{project_id}` | Dedicated behavior tree / editor / result bench | Add behavior; save test version; confirm target and run red or green; export | Empty tree, no test, stale page, version conflict, pending/interrupted run, `reproduced`/`passed`/`unexpected_pass`/`still_failing`/`unverified`/`stale`/`error` stamps | ≤1180 result bench moves below; ≤860 shows `#tree/#editor/#result` section nav and single column |
| `run_detail.html` | `/app/runs/{run_id}` | Evidence for one controlled run | Read target, command, snapshot, JUnit result and assertion excerpt; export JUnit | Missing run is 404; error has a readable reason and no fake pass | Command and assertion lines wrap; result table becomes stacked rows |
| `history.html` | `/app/projects/{project_id}/history` | Version and run diff | Pick two versions; inspect diff; return to case | No versions or no changes has an explicit empty state | Version selectors stack; diff stays vertically scrollable |
| `assistant.html` | `/app/assistant` | Prepare, plan, generate and apply a draft | Prepare scope; confirm model request; cancel a running task; apply candidate | No model config, no behavior, missing refs, model error, cancelled/interrupted task, version conflict | Scope, trace and proposal stack; apply remains a clear primary action |
| `profile.html` | `/app/me` | Local operator identity | Save display name and bench label | Says plainly there is no login or team permission | Form is one column |
| `settings.html` | `/app/settings` | Local preferences | Change display density and default import path view | Only connected settings are shown | One column |
| `ai_settings.html` | `/app/settings/ai` | BYOK model endpoint | Save config; test connection; clear config | Masked key, no-request-on-save notice, verified only after active test, 401/403/429/timeout/redirect errors | Form and limits stack; key field never echoes full key |
| `help.html` | `/help` | Data location, failure recovery, boundaries | Read export and recovery steps | States runner is not a security sandbox and network is not isolated | Long prose wraps at 360px |
| `404.html` | unknown route / missing object | Recover from a stale link | Return to bench | Shows the missing object type without leaking internals | Single column |

## Desktop and mobile

- Desktop 1280: behavior tree (left), pytest editor (middle), verification result bench (right). The result bench is visually dark so the evidence is not mistaken for editable code.
- Tablet 768: the result bench moves below the editor; the behavior tree stays visible until 860.
- Mobile 390/360: one column; a sticky section nav jumps to tree, editor or result. Tables are not forced into a wide grid; rows stack with labels.
- Status always has text plus a colored marker/stamp, so color is not the only signal. Focus rings are visible, buttons are at least 44px high, and form labels are explicit.

## Deliberate omissions

No sign-in page, team invitation, billing page, fake analytics dashboard or chat-only assistant. `/app/me` is a local profile, not an account system; the product brief and help page say so.
