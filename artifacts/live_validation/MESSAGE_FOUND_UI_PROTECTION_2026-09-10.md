# Message Found — UI Protection

**Standing instruction to Codex.** Written 2026-09-10 by Claude Code (Opus 5).

## CORRECTION NOTICE — verification accepted, 2026-09-10

**No design correction or new UI exception was authorized.** Codex verified every
§2 baseline hash (20/20), the 93-path working-tree inventory, and the presence of
§3 reference assets. These hashes and all standing UI rules remain unchanged.

**CORRECTION C01 (operational, not visual):** the application's `--read-only` flag
disables provider capability and restricts POST routes; it does not make SQLite
read-only. Startup calls `database.migrate()` and downstream recovery can mark
unfinished generations failed; login/logout write session rows. Evidence:
`src/audience_intelligence/app/{service.py,database.py,repository.py,web.py}` and
`ReadOnlyTransports` in `phase2c_transports.py`. Preview saved output from a SQLite
backup copy only, preserving the paid original and its saved projects.

**CORRECTION C14 (dated process state):** no replay listener remained on port 8097
at verification, nor were listeners found on 8095/8096/8099. The old process claim
was stale. A newly authorized replay is a separate process and must be documented.

The handover's correction register C01–C14 records the corrected authorization,
ceilings, recovery cost, synthesis measurements/state, dependency manifest, failure
scopes, trigger limits, thread pools, Hooks bounds, credential paths, attempt/file
counts and backup inventory. It supersedes conflicting descriptions; none warrants
a UI edit. Architecture changes are corrected in the companion architecture file.
The current progress screen still has no approved screenshot; §4 remains its visual
specification. The existing replay starts only when the user submits New Research.

## Why this file exists

Rafiq lost **two days** repairing the UI when work moved from Claude Design to
Codex, and **another full day** when it moved from Codex to Claude Code. **Every
migration so far has damaged the approved design.**

This is the third migration. It must not happen again.

Nothing in this file is a description of how things happen to look. It is an
instruction about what you may and may not do.

---

# 1. THE STANDING RULES

**1. The UI is approved and frozen.** Do not redesign, improve, tidy, refactor,
reinterpret or "align" any screen. Not as a side effect of another change, not as
cleanup, not because a pattern looks inconsistent with the rest of the codebase.

**2. Do not substitute your own interpretation of the design.** If something looks
wrong to you, **report it and wait.** Do not fix it. The thing that looks wrong is
frequently a decision someone made deliberately, and several of them are recorded in
§4 precisely because they look wrong without their history.

**3. Change a UI file only when one of these is true:**
   - Rafiq has explicitly asked for **that specific change**, or
   - a visible defect has been reported **and he has approved fixing it**.

   "It was in scope of the feature I was building" is not one of these.

**4. After any change that could affect rendering, re-render the affected screens
and compare against the approved references** (§3). **Report before and after.** Not
"the tests pass" — actual rendered output.

**5. Never mix versions.** If a file's hash does not match the baseline in §2,
**establish why before changing anything.** A mismatch means the file is not what
this document describes, and every statement here about it may be wrong.

**6. Any CSS change requires bumping the stylesheet version token.** See §5. This
has caused two false diagnoses already.

---

# 2. BASELINE HASHES

**Verified 2026-09-10.** These are the baseline. Divergence means something changed.

## 2.1 Code that renders the UI

| SHA-256 | File |
|---|---|
| `72b6d2d3259cc715efd44de63fdaa9b792774446e8cd4f6149270d0170dff467` | `src/audience_intelligence/app/static/message-found/workspace.css` |
| `2a709aed0dbd029e4e0692cad8d0dbfcaf1702de372022c6506c52930b8a81c9` | `src/audience_intelligence/app/static/message-found/workspace.js` |
| `b1b4abd6782ade06613568b7c24e03a807e215d71422a47da755ed5080f216c5` | `src/audience_intelligence/app/workspace_views.py` |

## 2.2 Templates

| SHA-256 | File |
|---|---|
| `c2384a0f806d02453ccb1ba3e470dcc3afa95f9182e7ab7bae01947a9b0c29c2` | `src/audience_intelligence/app/templates/message-found-homepage.html` |
| `d773a49524ce3ef4a6e3cbc8ba701ce3de3b46fe4e8e1507ead7ed58da216b29` | `src/audience_intelligence/app/templates/message-found-sign-in.html` |

## 2.3 Fonts and licences

| SHA-256 | File |
|---|---|
| `5cfcb543863b876c5a2dab9adf51fc28d5ae911f9bf60e576100d8ddfac54c61` | `static/fonts/instrument-sans.css` |
| `6219bc4bfdfc5d9b2201dcdf046218b122a758f932e25ed5f168f929b7ca2311` | `static/fonts/instrument-sans-latin-wght-400-700.woff2` |
| `21fac8da552a915e7a9fb84c5afaeb85d35507b2616346d592e78128c1cfe3e0` | `static/fonts/instrument-sans-latin-ext-wght-400-700.woff2` |
| `9e27a72ed30eb49a08678f6a5d6ed98ec7ba5368f541637ee0683ec9134ef966` | `static/fonts/OFL.txt` |
| `7b29cce3f7c1e12297b60146c0a2ed5f9cf2d8e0e7b4948bdb3f688dc101a8a5` | `static/fonts/INSTRUMENT_SANS_SOURCES.txt` |

`OFL.txt` is the SIL Open Font Licence. **Do not delete it and do not detach it
from the font files** — the licence requires it to travel with them.

## 2.4 Icon and favicons

| SHA-256 | File |
|---|---|
| `af8b66259d5a6337a7f2ee5f803547e998eeb6ce7546c0db0ffd62e4582e4390` | `static/message-found/message-found-icon-primary.svg` |
| `58e633b31288eae78785d602989f95a12a64f12beb5741373886c654f536b9b4` | `static/message-found/favicon.ico` |
| `83c43ea71ef2bb985ed4e025c497e4dbf39773afab0b2577d7c46a300fb491e6` | `static/message-found/message-found-favicon-16.png` |
| `463f8ce737c422f97ecbb4b771dd5ee6239d8b915cc09a9894c7784fb42db7a7` | `static/message-found/message-found-favicon-16.svg` |
| `0e87e9dcacdcb7cfac99302553ebed3e69c99f0338d1f127a12001a0a2ef24f8` | `static/message-found/message-found-favicon-32.png` |
| `7473068caefee282b647f3c9e42cf423c998e10d50e3c402c60ec77a1e66b9fd` | `static/message-found/message-found-favicon-32.svg` |

## 2.5 Hero images

| SHA-256 | File |
|---|---|
| `03dbdb604fc26e96ef373c0ef6c4b3a8a94a8f77747ee843b4ccbcaefad7656b` | `static/message-found/hero-primary-1x.jpg` |
| `2345dd1bdc5c369714b62da9ca3ab672ed220aea0ec5c2010966e0a6c07918ae` | `static/message-found/hero-primary-2x.jpg` |
| `c0d737f86582bf049ffebe6bdf049b28e94f20125d5298d8f4b0f7264f62b8b2` | `static/message-found/hero-secondary-1x.jpg` |
| `1d4eb2236b73cf8ecd9e2cc05b7fce7ab45bf3a69a17835657f59d63b5284a52` | `static/message-found/hero-secondary-2x.jpg` |

All paths above are under `src/audience_intelligence/app/`.

**Note:** the logo mark is **also generated in Python**, by `_logo(size)` in
`workspace_views.py` — five horizontal rounded rects, three in `#B6C4CB` and two in
`#1F5F5B`. Changing that function changes the wordmark everywhere without touching
any SVG file.

---

# 3. APPROVED REFERENCE MATERIAL — WHAT EXISTS AND WHAT DOES NOT

**Every path below was verified present on 2026-09-10.** Anything a previous
document referred to that is *not* here is flagged as missing.

## 3.1 The full approved screen set — `var/qa/message_found_regression_repair/`

**17 screenshots.** This is the primary reference set:

```
00_homepage.png              00_sign_in.png              01_new_research.png
02_your_research.png         02a_research_progress.png   03_findings_expanded.png
04_findings_collapsed.png    05_evidence.png             06_messaging_gap_input.png
07_messaging_gap_output.png  08_hooks_input.png          09_hooks_output.png
10_marketing_brief_input.png 11_marketing_brief_output.png
12_profile_workspace.png     13_usage.png                14_usage_add_credits.png
```

Alongside them:
- `marketing_brief_print_qa.pdf` — **the only Brief PDF in the repository**
- `capture_manifest.json`, `copy_interaction_checks.json`,
  `browser_console_errors.json`
- `responsive/` — responsive captures

## 3.2 Input-density revisions — `var/qa/message_found_input_density_20260908/`

12 files, later revisions of three input screens at two viewport heights:

```
08_hooks_input_v2.png                    10_marketing_brief_input_v2.png
hooks_input_1440x{660,810}_v{3,4}.png
marketing_brief_input_1440x{660,810}_v{3,4}.png
messaging_gap_input_1440x{660,810}_v4.png
```

**Where these two sets disagree, the input-density set is newer** for the three
input screens it covers. It does not cover any other screen.

## 3.3 Other reference material

- `artifacts/homepage-final-100.png` — final homepage reference
- `artifacts/design_reference/approved_ui_2026-09-07/Message_Found_Product_Architecture_v2_2026-09-06.png`
  — **this is an architecture diagram, not a UI reference**, despite living under
  `design_reference/approved_ui_2026-09-07/`. Do not treat it as an approved screen.
- `Report B.pdf` at the repository root — **unidentified**. It is not referenced by
  any code or document found in this repository. Its provenance is unknown to this
  session. **Flagged rather than assumed relevant.**

## 3.4 MISSING — referenced but not present

- **No approved reference exists for the progress screen in its current form.**
  `02a_research_progress.png` predates every Phase 2C progress change (AJ-28, AJ-35,
  AJ-36, AJ-38, AJ-39, AJ-40) and shows a **six-stage** list with the old status
  copy. **It is superseded and must not be used as the comparison target for the
  progress screen.** §4 is the specification instead.
- **No before/after screenshots exist for the downstream presentation work** — that
  work was never done (handover §9.1).
- **No regenerated Marketing Brief PDF exists.** `marketing_brief_print_qa.pdf` is
  the pre-Phase-2C capture.

---

# 4. THE PROGRESS SCREEN, IN FULL

**This screen changed more than any other, and it has no current approved
screenshot.** This section is its specification. Treat it as the reference.

## 4.1 Five stages, driven by real execution events

The list is **five stages**, all of which occur on every run and complete in order.
Each advances on a real event written to the append-only `execution_ledger`:

| # | Label | Advances on | NOW copy |
|---|---|---|---|
| 1 | Understanding your topic | `SOURCE_PLAN_CREATED` | Reading your topic and planning where to look |
| 2 | Finding relevant conversations | `LIVE_SHARED_INTERPRETATION` | Finding conversations that match your market |
| 3 | Reading audience conversations | `LIVE_AUDIENCE_TEXT_RETRIEVED` | Reading audience conversations in detail |
| 4 | Spotting real experiences | `LIVE_EXPERIENCE_CLASSIFICATION_STARTED` | Spotting experiences that repeat |
| 5 | Finding what repeats | `COMBINED_CORPUS_FROZEN` | Confirming what repeats across independent sources |

Rules that hold and must keep holding:

- **Furthest reached, not minimum.** `execution_stage` is a high-water mark; stages
  never move backwards, and the client clamps forward-only against out-of-order
  polls.
- **Never elapsed time.** No stage advances on a timer.
- **Search planning is not Stage 3.** A plan says where to look, not that anything
  was found.
- **Market filtering is not Stage 4.** Eligibility to read is not reading.
- **`current_stage` and `source_jobs.stage_seq` are untouched** and still drive
  resume. The display no longer depends on them.
- **A demonstration or frozen replay writes no ledger events** and falls back to
  `current_stage` via `_LEGACY_STAGE_TO_DISPLAY`. Removing that fallback breaks the
  approved demonstration silently — it has happened once.

## 4.2 Why Stage 5 was removed

**Founder decision, Rafiq, 2026-09-10.** "Going deeper where it is working" was
adaptive top-up — a **background optimisation that does not run on every run**. A
run that legitimately never topped up showed a permanently greyed sixth row, and
refusing to tick it (which was correct) still read as a skip. The stage was removed
from the list; **the top-up itself still runs, still logs
`LIVE_ADAPTIVE_TOPUP_STARTED`, and still counts toward depth.**

**Do not re-add it to the list.**

## 4.3 The warm-up banner

Before the first confirmed admission the status box shows **one line with three dots
cycling like a typing indicator**:

```
Warming up the engine.
Warming up the engine..
Warming up the engine...
```

Exact copy: **`Warming up the engine`** plus the three dots.

- Set at **23px** — the existing heading step in the scale (`.ac-head h2`), chosen
  over 31px because 31px is a numeric-display size, not a text step. It reads as a
  banner that owns the box; at body size the cycling dots were barely visible.
- The dots sit **inside** the line and inherit its size, so they scale with it.
- **Dot one never animates.** Only dots two and three change opacity. This is why
  the line never changes width and nothing reflows. **Do not animate dot one.**
- All three share one **1.5 s** cycle so they reset together: `.` → `..` → `...` → `.`
- Keyframes: `mf-dot2` (`0%,33%{opacity:0} 34%,100%{opacity:1}`) and `mf-dot3`
  (`0%,66%{opacity:0} 67%,100%{opacity:1}`).
- Rationale for the words: dots convey activity **without the copy claiming any step
  finished**. Copy stating a product principle may appear at any time; copy asserting
  a completed event must fire on that real event or it is theatre.

## 4.4 The switch on first admission

On the **first confirmed admission** — `conversations_analyzed > 0`, the same
trigger throughout, **never a timer** — the box switches to the approved copy:

> This takes a little while. Grab a coffee or watch something short. We'll keep
> working. Check back shortly.

That copy then stands for the rest of the run. **It does not rotate and it is not
resized** — it is three lines of guidance, not a banner. The size difference from
the warm-up banner is deliberate, not an inconsistency.

**On refresh mid-run, whichever state is currently correct is rendered** — the
server emits the dots only while warming up, so a refresh after the first admission
opens in the settled state rather than replaying the introduction.

## 4.5 Reserved height — do not undo this

| State | Height |
|---|---|
| Warm-up banner | **91 px** |
| Post-admission copy | **91 px** |
| Difference on switch | **0 px** |

The box reserves `min-height: 91px`. That is the taller of the two natural heights:
the approved copy sets three 20.25px lines plus 28px padding and 2px border =
90.75px, while the banner needs 58.75px. The previous 86px floor produced a
**4.75px jolt** on the switch — a jolt that was **pre-existing, not introduced by
the banner**. Lowering `min-height` reintroduces it.

## 4.6 Reduced motion and operational overrides

- **`prefers-reduced-motion: reduce`** — the line shows with **static dots**, no
  cycling. Stage transitions still communicate progress, so nothing is lost.
- **Operational messages override the box entirely**: connection loss, expired
  session, failure, cancellation, interruption, slowdown. The illustration/dots are
  **not rendered at all** in those states (`data-operational`), and the box yields
  to the message. Verified for `FAILED`, `CANCELLED`, `RESUMABLE` and slowdown.

## 4.7 TWO REJECTED ATTEMPTS — do not rebuild either

**Rejected attempt 1 — the fabricated ETA.** An estimated-time-remaining figure was
shown before any throughput existed. It was invented. **Rejected because a number
the run has not earned is worse than no number.** The ETA slot now stays empty until
the first confirmed admission gives real throughput, and `eta_seconds` is `null`
until then.

**Rejected attempt 2 — the mark-field illustration.** A bounded field of drifting
marks derived from the logo (three fragment rules, two resolved teal rules, with
non-accumulating teal emphasis) occupied the status box during warm-up. It was
built, tested and shipped to review.

**Rafiq rejected it, 2026-09-10, verbatim:** *"The mark animation is rejected. It
reads as a loading skeleton — grey placeholder dashes — which makes the screen look
unfinished rather than busy. Worse than the copy it replaced."*

It was removed completely — CSS, JS and markup. **Do not rebuild it.** No
`mark-field`, no `mf-drift`, no `mf-resolve`. If you find those tokens in the
codebase, something has been reverted.

**A third failure mode, recorded because it wasted three attempts:** the same fix
was reported as built three times and was invisible each time, because the change
lived **only in the server-rendered view** while the 900 ms poll overwrote it. The
server render and `applyProgress` in `workspace.js` **must agree**. Any progress
change must be made in both paths and verified in a browser across at least five
poll cycles.

---

# 5. THE STYLESHEET VERSION TOKEN

The stylesheet is linked with a **hardcoded** cache-busting token in
`workspace_views.py`:

```
/static/message-found/workspace.css?v=approved-v10-five-stages
```

It is a literal string in the layout function. It does **not** derive from the
file's contents or mtime.

**Consequence:** if you change `workspace.css` and do not change this token, a
browser that has already loaded the page **keeps serving the old stylesheet**. Your
change appears not to work.

**This has caused two false diagnoses.** In one, a correctly-applied animation was
reported as broken; the served CSS was verified correct while the browser held a
cached copy.

**Rule: any change to `workspace.css` requires bumping the token in the same
change.** The current value ends `v10`; increment and name the change.

`web.py` contains two further hardcoded `?v=rc1` links in **dead, shadowed** layout
functions (overridden by the `from .workspace_views import` at line 781). Confirm
which definition is live before assuming a change there has any effect.

---

# 6. RECORDED DESIGN-FREEZE EXCEPTIONS

Every exception granted so far, with its scope and approval source. **A granted
exception covers only what it says.**

| # | Exception | Scope | Approved by / when |
|---|---|---|---|
| 1 | Sign-in lands on `/research` (the library) instead of `/research/new` | The `POST /login` redirect only | Rafiq, 2026-09-09 (AJ-23) |
| 2 | Progress screen may change beyond the approved screenshot | **The progress screen only.** The one screen with an explicit design exception, granted because it was demonstrably dishonest | Rafiq, 2026-09-09 and 2026-09-10 (AJ-28, AJ-35, AJ-36, AJ-38, AJ-39, AJ-40) |
| 3 | Warm-up banner set at 23px, above body size | The warm-up line only. **The post-admission copy is explicitly excluded** | Rafiq, 2026-09-10 (AJ-39) |
| 4 | Stage list reduced from six to five | The stage list only | Rafiq, 2026-09-10 (AJ-40) |
| 5 | Status box `min-height` 86px → 91px | The status box only | Implied by Rafiq's instruction to remove the jolt, 2026-09-10 (AJ-39) |

**No other screen has an exception.** Findings, Evidence, Messaging Gap, Hooks,
Marketing Brief, homepage, sign-in, library, account and usage are all frozen as
captured in §3.1 and §3.2.

The downstream presentation defects listed in handover §9.1 are **reported defects
awaiting approval**, not granted exceptions. Do not fix them until Rafiq approves
the specific change.

---

# 7. BEFORE YOU TOUCH A UI FILE — CHECKLIST

1. Has Rafiq asked for **this specific change**, or approved fixing **this specific
   reported defect**? If no, stop.
2. Does the file's hash match §2? If no, establish why before proceeding.
3. Is the screen under a recorded exception (§6)? If not, it is frozen.
4. If CSS: have you bumped the version token (§5)?
5. If the progress screen: does your change live in **both** the server render and
   the poll?
6. After the change: re-render the affected screens, compare against §3, and
   **report before and after**.

**Preview observation, 2026-09-10:** the authorized copied-database preview opened
all five saved-output sections, and the unchanged replay opened on New Research
without submitting it. All 20 UI hashes still match. An existing library copy issue
was observed (“9 completed projects” includes FAILED projects), reported and left
unchanged. No new visual baseline or design approval is implied. See the handover's
AUTHORIZED PREVIEW section for current local URLs and database integrity evidence.

**End of standing instruction.**

---

# ADDENDUM 2026-09-14 — design freeze re-confirmed (Claude Code, Opus 5)

All rules above stand. The §2 hash table is superseded as a *hash list only* by
`DESIGN_BASELINE.md` (AJ-72/AJ-73 legitimately changed those files); current hashes and
1440×900 / 1440×2600 / 390px screenshots live in
`artifacts/live_validation/claude_recovery_20260914/checkpoint/`.

The current live-data layout and readability behaviour are frozen. Exceptions granted by
Rafiq for 2026-09-14 (New Research only): remove Region for new research; depth cards
500 / 1,000 / 2,000 with 500 default; necessary local reflow/copy. No other screen, no
budget field, no testing labels, no invented credit/time copy.

**Exception 2026-09-14 (Rafiq):** Messaging Gap loading state → native card (see DESIGN_BASELINE.md §8). Scope: that state only.

**Exception 2026-09-14 (Rafiq):** Hooks and Marketing Brief loading states use the shared card; Messaging Gap website helper text and version-line website status (DESIGN_BASELINE.md §9).
**Exception 2026-09-14 (Rafiq):** Marketing Brief label and v2 section rendering (DESIGN_BASELINE.md §10).
