# UI design

## Direction

A **precision test-engineering studio**, not a generic SaaS dashboard and not Spec Loom's three-card layout. The page reads like a workbench: warm paper, fine grid lines, a charcoal code table and a vermilion signal color.

The visual hierarchy follows the job:

1. **Behavior tree** — what the product must do, numbered and prioritized.
2. **Editor** — the actual pytest/fixture text, editable.
3. **Verification result** — a dark evidence bench with command, snapshot, JUnit result and assertion excerpt.

The result bench is deliberately darker than the editing surface so a screenshot cannot be mistaken for editable code. Red/green results get a rotated stamp plus text; status is never encoded only by hue.

## Tokens

From `test_foundry/static/app.css`:

- paper `#e9e3d5`, raised paper `#f7f3e8`, deep paper `#ded6c5`
- ink `#18211c`, muted `#5e685f`, line `#b9b19f`
- signal vermilion `#c54b30`, pass green `#236647`, fail red `#a43223`, warn ochre `#9b661b`
- code charcoal `#121a16` with pale code ink `#dfe8dd`
- mono stack IBM Plex Mono/Cascadia Code/Consolas; sans stack Noto Sans SC/Source Han Sans SC/Microsoft YaHei
- 8px spacing step, 2px control radius, a 44px minimum control height

## Layout

### Desktop (1280)

Three-column bench: tree, editor, result. The tree and editor share a horizontal rule; the result sits in the dark bench. A sticky top bar keeps project/assistant/settings navigation and the local-state indicator visible.

### Tablet (768)

At `1180px` the result bench drops below the editor; the behavior tree remains visible. At `860px` the overall bench becomes one column, and a sticky section nav appears for `#tree`, `#editor`, `#result`. No wide table is squeezed into a phone viewport.

### Mobile (390/360)

One column with vertical section jumps. Buttons and form fields remain at least 44px high. Long pytest lines wrap inside the code block instead of forcing horizontal page scroll. The run detail's command and assertion are separate labeled blocks. The 404 and help pages keep the same margins and focus behavior.

## States

- Empty: explains the first import or the missing test; never shows fabricated counts.
- Pending: a run card says it is running and does not show a pass/fail stamp.
- Error: a readable error banner with the failing stage; raw stack output stays inside a code block.
- Success: a stamp plus text (`REPRODUCED`, `PASSED`, `UNEXPECTED_PASS`, `STILL_FAILING`, `UNVERIFIED`, `STALE`, `INTERRUPTED`, `ERROR`) and the same status in the export.
- Conflict: version conflict is surfaced as "reload and reapply", not silently overwritten.
- Long list: project rows and behavior rows are filters, not endless cards.

## Accessibility and content

- Skip link, visible focus ring (`3px` vermilion), semantic headings, table headers.
- Status text is adjacent to color; stamps have a border and label.
- Forms have explicit `<label>` elements; destructive actions are separated and named.
- Reduced-motion media query disables the small transitions.
- The help page states the runner is not a sandbox, where data lives and how to recover from failures, including `interrupted` runs after a crash.
- No invented customer logos, usage counts or testimonials; no fake "AI magic" copy. The landing page says what the product does and where it stops.

## Four-width evidence

`scripts/ui_evidence.py` captures 1280 desktop, 768 tablet, 390 and 360 mobile, all in Chromium. The 360 shots are `25-workspace-360.png`, `26-settings-360.png` and `27-red-run-360.png`; no Firefox image is presented as Chromium evidence. The same run audits `scrollWidth <= innerWidth` at 1280/768/390/360 and records keyboard focus: first Tab lands on the visible skip link, its computed outline is not `none`, and Enter reaches `#main`. The screenshots are generated in GitHub Actions after the real browser flow; local captures are not claimed as CI evidence. `artifacts/ui-evidence/ui-summary.json` records dimensions, SHA-256, page URLs, project/case/run IDs, the assistant trace, the model redirect probe, layout audits and accessibility facts.
