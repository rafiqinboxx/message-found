# Message Found local asset inventory

## Design package

Integration source: `<local-checkout>`

Verified package SHA-256:
`40d98508c82ed03cc1940af0d78b9c09eb22532cef0f67565f82bb3459603d1f`

The verified archive contains 34 entries. Its homepage, sign-in, workspace,
mobile preview, integration notes, and supplied QA references were used as the
visual authority for the local release candidate. Prototype-only state and
navigation were not shipped: the integrated workspace is rendered by the
existing Python application using real authentication, routes, SQLite records,
and persisted demo outputs.

Only production assets needed by the integrated product were copied into
`src/audience_intelligence/app/static/message-found/`. QA screenshots, PDFs, and
prototype-only files were not copied into the application.

| File | Bytes | SHA-256 |
|---|---:|---|
| `favicon.ico` | 960 | `58e633b31288eae78785d602989f95a12a64f12beb5741373886c654f536b9b4` |
| `hero-primary-1x.jpg` | 59,888 | `03dbdb604fc26e96ef373c0ef6c4b3a8a94a8f77747ee843b4ccbcaefad7656b` |
| `hero-primary-2x.jpg` | 154,849 | `2345dd1bdc5c369714b62da9ca3ab672ed220aea0ec5c2010966e0a6c07918ae` |
| `hero-secondary-1x.jpg` | 32,087 | `c0d737f86582bf049ffebe6bdf049b28e94f20125d5298d8f4b0f7264f62b8b2` |
| `hero-secondary-2x.jpg` | 80,249 | `1d4eb2236b73cf8ecd9e2cc05b7fce7ab45bf3a69a17835657f59d63b5284a52` |
| `message-found-favicon-16.png` | 378 | `83c43ea71ef2bb985ed4e025c497e4dbf39773afab0b2577d7c46a300fb491e6` |
| `message-found-favicon-16.svg` | 381 | `463f8ce737c422f97ecbb4b771dd5ee6239d8b915cc09a9894c7784fb42db7a7` |
| `message-found-favicon-32.png` | 544 | `0e87e9dcacdcb7cfac99302553ebed3e69c99f0338d1f127a12001a0a2ef24f8` |
| `message-found-favicon-32.svg` | 455 | `7473068caefee282b647f3c9e42cf423c998e10d50e3c402c60ec77a1e66b9fd` |
| `message-found-icon-primary.svg` | 493 | `af8b66259d5a6337a7f2ee5f803547e998eeb6ce7546c0db0ffd62e4582e4390` |

### Production-release blocker

The design package did not include independently verifiable photography source
provenance or model-release documentation for the two hero photographs. They are
acceptable for this local release candidate because they were explicitly supplied
as approved design assets, but ownership/license and any required model releases
must be confirmed before public production deployment.

## Instrument Sans

The locally hosted font files cover variable weights 400–700 in Google Fonts'
Latin and Latin Extended subsets. The original subset unicode ranges are preserved
in `src/audience_intelligence/app/static/fonts/instrument-sans.css`.

Full source URLs, byte sizes, SHA-256 hashes, and binary verification are recorded
in `src/audience_intelligence/app/static/fonts/INSTRUMENT_SANS_SOURCES.txt`.
The SIL Open Font License 1.1 is stored alongside the binaries as `OFL.txt`.

## Superseded QA references — approved input-form exception (2026-09-08)

Rafiq approved a design-freeze exception covering the three **input** forms:
Messaging Gap, Hooks and Marketing Brief. An initial attempt that compressed
spacing was rejected and fully reverted; what is recorded here is the final
state after the rebalance and the consistency pass.

**Changes**

1. *Structural rebalance (Marketing Brief).* "Who is this for?" moved from the
   left column to the right, giving three blocks left (Included automatically,
   Include Messaging Gap, "What is this brief for?") and audience + Success
   metrics + estimate + Generate right. Generate remains last in its column.
   Measured columns: left 270px, right 335px (65px apart, previously ~200px).
2. *Minimal spacing trim*, six scoped declarations only: `.main` padding,
   `.lead` margin-bottom, `.field` margin-bottom, `.estimate` margin-bottom.
   Card padding, label margins, input/select/textarea padding, textarea
   `min-height` (74px) and the hook-count control keep their approved values.
3. *Consistency fixes.* The Messaging Gap input gained the **"MESSAGING GAP"**
   eyebrow its two siblings already had (11.5px/700/.16em/teal/uppercase,
   10px margin-bottom). The Marketing Brief primary button had a 44px
   `min-height` override against the shared 46px; the override was removed so
   all three Generate buttons match.
4. *Copy.* The redundant static line "6 credits per five hooks." was removed
   from the Hooks input: it did not update when 10 hooks were selected, so it
   read "6 credits" while the estimate and button both read 12 credits — a V1
   contract violation. The credit figure remains in the estimate line and on the
   button. One helper line was shortened: "Your words. Role, life stage, market
   and situation are all useful." became "Your words. Role, life stage and
   market all help."
5. *Overflow guard.* `maxlength="300"` added to the demo Marketing Brief
   purpose/audience/metrics textareas, matching the live variant and the V1
   contract cap. No counter and no visual change.

Deliberate differences that were left alone because they are content-driven or
frozen typography: Messaging Gap's repeatable brand-message sub-card, Marketing
Brief's "Included automatically" block, Hooks having no sub-card, Marketing
Brief's 31px heading and 14.5px lead, and its 24px card padding.

Scoped by form action and to `@container app (min-width:1200px)`, so no output
screen, no other screen and no phone layout is affected. Mobile stacking order
at 390px is unchanged.

**Known limitation:** at a 660px viewport all three Generate buttons are fully
visible, but on Hooks and Marketing Brief the card's bottom edge is not — the
page still scrolls. Closing that gap requires the compression that was rejected,
so it was not attempted. At 810px all three fit completely.

Preserved historical references — do not delete, move or overwrite:

| Superseded reference | SHA-256 | Status |
|---|---|---|
| `var/qa/message_found_regression_repair/08_hooks_input.png` | `c410c271cea19d30a5b3c8efd099c41707309facc3f34cdfa71511805bba2ff2` | SUPERSEDED 2026-09-08 |
| `var/qa/message_found_regression_repair/10_marketing_brief_input.png` | `c1fdc45fa061374794588d54170967e76c61099b6f686f3996cf7d90da2c5306` | SUPERSEDED 2026-09-08 |
| `var/qa/message_found_regression_repair/06_messaging_gap_input.png` | `0b1f34092617bb3c459f021aeba3c833ad2f72eb10a0b7966331275619f2ca24` | SUPERSEDED 2026-09-08 (eyebrow added) |

Note: the superseded Hooks reference shows "Choose one or more findings". That
wording is superseded by the V1 downstream contract, which requires exactly one
Finding. The current approved copy is **"Choose one finding"** and must not be
reverted.

Current approved references, in `var/qa/message_found_input_density_20260908/`,
captured at 2x device pixel ratio:

- `messaging_gap_input_1440x660_v4.png`, `messaging_gap_input_1440x810_v4.png`
- `hooks_input_1440x660_v4.png`, `hooks_input_1440x810_v4.png`
- `marketing_brief_input_1440x660_v4.png`, `marketing_brief_input_1440x810_v4.png`

Captures ending `_v2.png` (rejected compression) and `_v3.png` (rebalance before
the consistency pass) are retained only as history.

All other screens in `var/qa/message_found_regression_repair/` remain the current
approved visual authority and are unchanged.
