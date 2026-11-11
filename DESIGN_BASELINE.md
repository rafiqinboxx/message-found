# Message Found — Design Baseline (frozen 2026-09-14)

Written by Claude Code (Opus 5) before any edit in the 2026-09-14 recovery session.
This supplements, and does not replace, `artifacts/live_validation/MESSAGE_FOUND_UI_PROTECTION_2026-09-10.md`
(standing rules, progress-screen specification, stylesheet token rule, exception register).

## 1. What is frozen

The **current live-data layout and readability behaviour of the production-connected
product (port 8126, launcher `artifacts/live_validation/full_product_20260913/serve.py`)
are frozen**: typography, colours, sidebar, cards, buttons, responsive behaviour, long-text
wrapping and Read More disclosure, evidence display, downstream input/output layouts,
exports/PDF, saved-demo input-first replay, historical project inputs and company understanding.

The 2026-09-10 hash table is superseded **as a hash list only** (AJ-72/AJ-73 legitimately
changed those files). The hashes below are the current baseline; they are change detectors,
not proof of visual equivalence.

## 2. Design sources (all under `src/audience_intelligence/app/`)

| File | Role |
|---|---|
| `workspace_views.py` | All workspace screens, New Research form, project header, findings, evidence, downstream input/output, stylesheet token (`approved-v17-locked-new-research` at checkpoint) |
| `static/message-found/workspace.css` | Only workspace stylesheet |
| `static/message-found/workspace.js` | Depth cards, Read More, progress poll, downstream forms |
| `web.py` | Routing; saved-output query and POST redirect; contains dead shadowed layout functions |
| `private_product.py`, `saved_demo.py` | Owner product facade; saved-demo designation and locked replay |
| `templates/message-found-{homepage,sign-in}.html`, `static/fonts/*`, `static/message-found/*` | Homepage/sign-in, fonts (OFL), logo/favicons/hero |

Checkpoint hashes: `artifacts/live_validation/claude_recovery_20260914/checkpoint/ui_hashes_before.txt`
(26 UI files) and `sha256_src_tests_config.txt` (all src/tests/config).

## 3. Representative screens (checkpoint)

`artifacts/live_validation/claude_recovery_20260914/checkpoint/screens_before/` — headless Chrome,
device scale 1, CSS viewport **1440×900** (the documented reference viewport) plus a **1440×2600**
long capture for long real text; New Research also at **1440×660** and **390×1400** (mobile).
Rendered from a SQLite backup copy with fake credentials and all external HTTP forbidden.

- `01_new_research` — pre-change form (Region; 1,000/2,000/3,000)
- `02_your_research`
- Saved paid demo `prj_a93ff18f66c84c399ab8`: `03_findings`, `05_evidence`,
  `06/07_messaging_gap_input/output`, `08/09_hooks_input/output`, `10/11_marketing_brief_input/output`
- Failed live project `prj_eb12c42651b14e7884ab`: `20_failed666_findings`, `21_failed666_evidence`
- `html/*.html` — server HTML for each screen with CSRF/nonce values normalised, for exact diffing

Older approved references remain: `var/qa/message_found_regression_repair/` (17 screens) and the
newer input-density set `var/qa/message_found_input_density_20260908/`.

## 4. Long-text protections that must survive

Read More / disclosure on long findings and evidence; wrapping of long verbatim quotes and URLs;
downstream output formatting fixes for long generated text; compact downstream input layout at
normal zoom; XLSX export of all analysed or used evidence with many-to-many finding associations;
existing PDF print workflow and logo/typography. Read More controls **visible text only** — it is
never a fix for request sizing and never justifies cutting original evidence.

## 5. The only approved UI changes (2026-09-14)

1. Remove **Region** from **new** research, reflowing the existing form locally (Topic takes the row).
2. Depth cards **500 / 1,000 / 2,000**, default **500**.
3. Only the adjacent copy/reflow those two changes make necessary.

Not approved: Budget field, testing labels, experimental launcher, new screens/modals/admin views,
global styling changes, broad template replacement, invented credit/time values. No 500-credit or
500-duration copy has been approved — do not extrapolate one.

Historical projects keep their stored Market/Region, inputs and labels.

## 6. Verification rule

After any change that could affect rendering: re-capture the screens in §3 with the same viewports,
diff the normalised HTML of unaffected screens (must be identical), inspect affected screens visually,
and report any mismatch explicitly. Tests alone do not establish design fidelity.

## 7. Post-change comparison (2026-09-14, same session)

`artifacts/live_validation/claude_recovery_20260914/screens_after/` (same viewports). Result: the 11
non-form screens are server-HTML identical to the checkpoint apart from one inert inlined JS entry
(`'500': 'Sources: X and YouTube'`); CSS unchanged, stylesheet token unchanged; long Findings capture
pixel-identical. New Research differs only by the approved changes (Region removed, Topic full row,
lead copy "Define your company and topic.", 500/1,000/2,000 default 500). Open copy decision: the 500
card's credit/time slot shows "—" because no value is approved. The 390px headless capture clips on the
right identically before and after (capture artefact, not a regression).

## 8. Approved exception — Messaging Gap loading card (2026-09-14)

Founder-approved, Messaging Gap generating state only: centered native `.card` inside the existing
content area with heading "Reviewing your brand messages", supporting text "Comparing your messaging
with the audience findings. This may take a moment." and three teal dots reusing the approved
`mf-dot2/mf-dot3` keyframes (dot one static; static under reduced motion). No timer, countdown,
percentage or stages. If status checks fail 8 times in a row the card shows an actionable Refresh
message; a failed generation still returns to the input form with the existing notice. Hooks and
Marketing Brief loading states are unchanged. Stylesheet token `approved-v19-gap-loading-card`.
Verified in browser preview at 1440×900 and 375 px; other screens' HTML unchanged apart from token/script.

## 9. Approved changes — loading cards, website field (2026-09-14)

- The §8 loading card is shared by Hooks ("Creating your hooks" / "Turning audience findings into hooks for your
  chosen format. This may take a moment.") and Marketing Brief ("Preparing your marketing brief" / "Bringing your
  audience findings and campaign inputs together. This may take a moment."). No CSS change beyond §8.
- Messaging Gap "Company website" helper text for live projects: "We read the headlines and main text on this one
  page." The saved demo keeps "Stored as context. We do not crawl it." New Gap output version lines may append
  "Website page checked: <host/path>" or "Website not checked successfully"; historical outputs show neither.

## 10. Approved changes — Marketing Brief (2026-09-14)

- Input label "Who is this for?" → "Who will use this brief?" (label only; layout unchanged).
- Brief contract v2 outputs render the model's own "Audience definition" and "Success metrics" sections (metric first,
  then measurement gaps) and one verbatim quote. v1 outputs and the saved demo keep their original rendering.

## 11. Approved changes — Brief v3 and Evidence sets (Rafiq, 2026-09-15)

- Marketing Brief contract v3 outputs render 15 sections (no standalone "What people say, verbatim" section) using the
  existing `.bsec` layout; "Recommended next actions" renders its separate items as a numbered list
  (`.brief-actions`, same font/colour as `.brief-body`, print variant at 10pt). v1/v2 outputs and the saved demo render
  byte-identically to before (verified by HTML diff). Stylesheet token `approved-v20-brief-actions-list`.
- Evidence tab for screened projects: "All conversations · N" lists qualified first-person experiences only; "Used in
  findings" is its linked subset; the lead line appends "N qualified first-person experiences from M screened
  conversations." Screened-but-not-qualified records are not listed or exported (kept in the database). All-scope
  export filename stem `all-conversations`. Projects without qualification records (saved demo) are unchanged.
- Earlier same-day copy (2026-09-14, founder-selected demo estimates): depth cards 40 credits · 45 min /
  74 credits · 60 min / 148 credits · 90 min; progress notice after screening. No layout change.

## 12. Approved change — country-free Market placeholder hidden (Rafiq, 2026-09-15)

- When the stored market is exactly "Not country-specific", the Market label/value is not rendered in the project
  top strip (3 cells; `.ctx-strip.ctx-no-market` uses the existing grid with three columns, and the existing
  2-column wrap on narrow screens), in Your Research cards, or in the Marketing Brief print-cover context. Real
  stored markets (e.g. India) render as before. Stored data unchanged. Token `approved-v21-country-free-market-hidden`.

## 13. Approved change — optional Company website on New Research (Rafiq, 2026-09-15)

- Owner product form: "Company website (optional)" sits beside "Company or brand" in the existing `.request-fields-row`
  (two columns on desktop, stacked on mobile), helper "E.g. amura.ai or https://amura.ai". An invalid address shows the
  message under the field with the existing `[aria-invalid]` style; entered values are kept. Topic, depth cards and
  approved credit/time copy unchanged; Region not restored; no stylesheet change.
- Messaging Gap version line may read "Website not used: different site from this research’s company website" when the
  Gap website conflicts with the research company's website.

## 14. Approved changes — screened/qualified count labels and progress activity (Rafiq, 2026-09-15)

- Projects with a screened-depth contract (`research_depth_contracts`): project top strip and progress count read
  "Conversations screened"; the partial-coverage notice says "screened". The Evidence tab and all-scope download read
  "Qualified experiences · N" / "Qualified experiences (.xlsx)"; the all-scope export filename stem is
  `qualified-experiences`; "Used in findings" and the lead line ("N qualified first-person experiences from M screened
  conversations.") are unchanged. Owner New Research depth cards read "conversations screened" under each depth; the
  approved credit/time copy is unchanged. The saved demo and projects without a screened-depth contract keep
  "Conversations analysed" / "All analysed conversations" / "public conversations". Underlying sets unchanged.
- Existing progress notice, live owner runs only: the existing cycling dots stay visible while research is active
  (warm-up, screening, synthesis, support check) and are dropped on operational or terminal states; when the screened
  target is reached (or synthesis/support checking runs) while work continues the same notice takes the brand ink ground
  with white text (`.progress-status[data-target-reached]`). Wording stays the stage copy; no timers, percentages or
  countdowns; reduced motion keeps the dots static; layout unchanged; demo keeps warm-up-only dots. A 0.2em gap (`.dots.dots-gap`, after the first admission) separates
  the dots from a sentence's full stop. Token `approved-v22-progress-target-reached`.

## 15. Approved change — All screened conversations Evidence tab (Rafiq, 2026-09-15)

- **Scope:** screened-depth projects with stored screening records. The saved demo and projects without them keep two tabs and their current default.
- **Tabs:** the Evidence tab row shows three existing-style tab buttons: "Used in findings · N", "Qualified experiences · N" and "All screened conversations · N", with counts derived from stored data.
  - Opening Evidence without a scope selects Qualified experiences.
  - Explicit `?scope=` links and finding filters are preserved.
- **All screened view:** lists every screened record.
  - Each record carries its existing qualification tag ("Qualified audience experience" / "Not qualified as supporting evidence").
  - Its Analysis detail shows the stored screening labels verbatim (relevance class and qualification dimensions); no explanation is derived.
  - Search, the platform filter and pagination work as in the other tabs.
- **Download menu:** adds "All screened conversations (.xlsx)".
  - The screened-scope CSV/XLSX carries `export_scope`, `qualification_status` and `screening_labels` (CSV) or matching columns (XLSX).
  - The sheet is named "All screened conversations" and the file stem is `all-screened-conversations`.
  - Other exports are unchanged.
- **Layout:** the tab row and each record's detail/source row gained `flex-wrap:wrap` (inline style), so three tabs and longer label text wrap at phone width instead of overflowing. No stylesheet change and no token bump.
- **Unaffected:** finding links, support checks and downstream evidence packs never read unqualified records.
- **Addendum (2026-09-15 ~19:00 IST, Rafiq):** All screened conversations is ordered from stored labels, before filtering and pagination:
  1. qualified records;
  2. relevance PRIMARY;
  3. relevance SECONDARY on a matching or uncertain topic;
  4. relevance LOW, topic EXCLUDED or missing labels.

  Ties break by evidence ID. The screened-scope CSV/XLSX follow the same order. A muted helper line under the tabs (screened tab only) reads: "Qualified experiences appear first, then other records by stored relevance (primary, secondary, then low or off-topic). Records that did not qualify remain included." No score is invented, and the Qualified experiences tab stays the default.
