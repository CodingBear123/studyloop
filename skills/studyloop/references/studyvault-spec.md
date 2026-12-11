# StudyVault format (version 1)

One `StudyVault/` per subject. `studyvault.json` is the single source of truth for which areas exist; the
area slug ties a folder, a concept tracker and a question bank together. File and folder names and JSON keys
are always English; note content may be in any language.

```
StudyVault/
├── studyvault.json              manifest (below)
├── Learning Dashboard.md        GENERATED from concepts/ by `studyvault.py recompute`
├── tasks.json                   to-do list / study plan shown on the page (optional)
├── .chats/<id>.json             Ask threads saved by the page (hidden from Obsidian)
├── .reviews.jsonl               spaced-repetition log, one line per graded concept (hidden from Obsidian)
├── .rounds/<round_id>.json      submitted rounds as the page showed them, so they can be reopened
├── 00-Dashboard/                MOC, Quick Reference, Exam Traps, Exam Blueprint (optional)
├── 01-<Area-Folder>/            notes for one area + one "<NN> Practice - <Title>.md"
├── ...
├── NN-Past-Exams/               optional extra folder
├── concepts/<slug>.md           concept tracker, one per area
└── question-bank/
    ├── <slug>.json              question bank, one per area
    ├── widgets/<name>.html      custom exercise widgets (see custom-widgets.md)
    ├── rounds/current.json      round Claude wrote for the page
    └── results/<round_id>.json  submitted rounds; latest.json = the last one
```

## `studyvault.json`

```json
{
  "version": 1,
  "subject": "Software Construction",
  "language": "en",
  "exam": {"date": "2027-01-20", "duration_min": 90, "format": "single choice + Kprim + open answers"},
  "exam_date": "2027-01-20",
  "review": {"algorithm": "leitner", "new_per_day": 5, "new_cutoff_days": 3, "round_size": 10, "minutes_per_question": 1.5},
  "scope": "The HS26 session slides define the scope. Old exams are style references only.",
  "areas": [
    {"slug": "objects-and-classes", "title": "Objects and Classes", "folder": "01-Objects-and-Classes"},
    {"slug": "vm", "title": "Virtual Machine", "folder": "10-VM", "excluded": true}
  ],
  "extra_folders": ["00-Dashboard", "11-Past-Exams"]
}
```

| Key | Rule |
|---|---|
| `version` | `1` |
| `areas[].slug` | lowercase, digits, dashes; unique; names `concepts/<slug>.md` and `question-bank/<slug>.json` |
| `areas[].title` | display name used on the dashboard and the page |
| `areas[].folder` | `NN-Name` folder with that area's notes and practice file |
| `areas[].excluded` | optional: tracked but not on the exam; /studyloop skips it, weakest/strongest ignore it |
| `extra_folders` | every other `NN-` folder (dashboard, past exams) |
| `exam`, `scope` | optional, free text; /studyloop reads them to plan and to stay in scope |
| `exam_date` | optional, `YYYY-MM-DD`; paces spaced repetition (below). Without it, `exam.date` is used when `exam` is an object |
| `review` | optional: `algorithm` (`leitner` default, `sm2`, `fsrs`), `new_per_day` (5; used without an exam date), `new_cutoff_days` (3), `round_size` (10), `minutes_per_question` (1.5; for the Plan tab's time estimate) |

Adding an area = add it to `areas`, create the folder, then `studyvault.py migrate VAULT --write` (it keeps
the manifest and creates the missing tracker and bank files). Never rename a slug that has tracking data.

## `concepts/<slug>.md`

```markdown
# Persistence — Concept Tracker

| Concept | Attempts | Correct | Last Tested | Status |
|---------|----------|---------|-------------|--------|
| naive save aliasing | 2 | 0 | 2026-11-24 | open |
| dispatch by type name | 1 | 1 | 2026-11-24 | solved |

### Error Notes

**naive save aliasing**
- Confusion: what the user mixed up
- Key point: the correct idea
```

- Status is the result of the **last** attempt: `solved` right, `open` wrong. `untested` means planned but not tested yet:
  `| name | 0 | 0 | - | untested |` (a vault may list every concept of an area up front; /studyloop uses them for
  diagnostics, and the first answer turns the row solved or open).
- Concept names never contain `|`; use `∣` (U+2223), which `record` substitutes automatically.
- Every open row has an error note. Notes stay when the concept turns solved (learning history); a new miss
  replaces the note.
- Only `studyvault.py record` writes these files.

## Language

The vault's language is read from its notes (German or English, by counting common words); when the notes
are too short to tell, `language` in the manifest (`en` or `de`) decides. It sets the study page's text, the
language Claude grades in, and the structure words: tracker title, table header, error-notes
heading and bullet labels, and the dashboard's headings and levels. German trackers use
`| Konzept | Versuche | Richtig | Zuletzt getestet | Status |`, `### Fehlernotizen`, `- Verwechslung:` and
`- Kernpunkt:`. Parsing accepts both languages. Other languages fall back to English structure words.

## Migrating an older vault

`studyvault.py migrate VAULT` (dry run) / `--write`:
- infers the manifest from `NN-Name` or `NN Name` folders, the old dashboard and the tracker files
- rewrites trackers in the canonical format under their slug (`01-Computer-Networks.md` → `computer-networks.md`),
  keeping every number, note and any text above the table; `\|` and `|` in names become `∣`; `—` dates of
  untested rows become `-`
- pairs error notes whose title drifted from the row name (by similarity) and adds a marked placeholder note
  only for an open row that has none
- moves old dashboards (`Lern-Dashboard.md`, `00-Dashboard/Learning Dashboard.md`, a hand-written one) and old
  tracker files to `StudyVault/.migrated-<date>/`, and rewrites links to them
- is idempotent: running it again changes nothing

## `Learning Dashboard.md`

Generated. One row per manifest area, in manifest order: solved, open, rate, level, `[[concepts/<slug>]]`;
then a total row and Stats (total questions, solved share, unresolved and resolved concepts, weakest and
strongest area). Rate = solved / (solved + open) concepts, i.e. the share of tested concepts that were right on
their last attempt; untested concepts don't count. A Reviews section follows: "As of <date>", the algorithm,
new concepts today, overdue count, days to the exam, and per area the concepts due today and in the next 7 days
(`check` compares it as of the date it was written for). Levels: Weak 0–39% · Fair 40–69% · Good 70–89% · Mastered 90–100% · Unmeasured.
Status words in a German vault (`"language": "de"`): `offen`, `gelöst`, `neu`. Older vaults used 🔴 🟢 ⚪ and
🟥 🟨 🟩 🟦 ⬜; they still parse, and `recompute` rewrites them as words.
Anything you write in it is overwritten by the next `recompute`; put notes in `00-Dashboard/` instead.

## Spaced repetition: `.reviews.jsonl`

Concepts (tracker rows), not single questions, are scheduled. Every answer that goes through `record` (Claude's
rounds, page rounds, exam simulations, open answers graded on the page) adds one line to `StudyVault/.reviews.jsonl`:
`{"date": "2026-12-09", "area": "persistence", "concept": "naive save aliasing", "correct": false}`. The log is
only appended to; due dates are worked out by replaying it through the vault's `review.algorithm` (`app/srs.py`),
so switching algorithms loses nothing. A review is right or wrong only (wrong = Again, right = Good).

- **Leitner** (default): boxes 1–5 with gaps of 1, 3, 7, 14, 30 days; right moves up a box, wrong back to box 1.
- **SM-2**: ease factor per concept (Again = quality 1, Good = 4).
- **FSRS**: FSRS-4.5 with its published default weights, aiming at 90% recall.
- **Exam date**: no gap runs past the day before the exam. New concepts per day = untested concepts left ÷ days
  until `new_cutoff_days` before the exam, recalculated every day (so a big day means fewer later and a missed day
  a few more); none after the cutoff. Without an exam date: `new_per_day`.
- **Due round**: due concepts, most overdue and weakest first, then today's new concepts (tracker order). New
  concepts pause while more than 2 × `round_size` reviews are due. **Keep going**: more new concepts, then early
  reviews (soonest due first). Concepts in `excluded` areas never come due; their answers are still logged.
- A vault without a log reads as if filled from its dated `results/` answers plus one entry per tested tracker row
  on its Last Tested date (right if solved); the first `record` writes that out. `studyvault.py reviews VAULT
  --backfill` does it on demand.
- Names match ignoring case. After renaming a concept in a tracker, run `studyvault.py reviews VAULT --rename
  AREA "old" "new"`, or its history is lost; `check` warns about log entries that match no tracker row.
- `studyvault.py reviews VAULT [--more]` prints today's due concepts, today's new ones and (with `--more`) what
  "Keep going" would bring next. `status` has the same numbers under `reviews`.

## Question bank, rounds, results

See `app.md`. A bank file is `{"area": "<slug>", "title": "...", "questions": [...]}`; every bank question
except `open` needs `answer` (its shape depends on the type, see `app.md`), and every question should have a
`concept`.

## `tasks.json`

`{"tasks": [{"id", "text", "done", "day"?, "minutes"?}]}`: the To do list and the study plan. `day`
(`YYYY-MM-DD`) puts a to-do on that day in the Plan tab; `minutes` (1–600) is its length, otherwise the first
"15 min" / "(90 min)" in the text is used. Undone to-dos from past days show on today. Ids are short strings;
the page fills in missing ones.

## What `studyvault.py check` enforces

Errors (exit code 1):
- manifest missing or invalid; duplicate or malformed slugs; an area folder that doesn't exist
- a concept tracker or bank file without a manifest area, or an area without a tracker
- malformed tracker rows, duplicate concepts, `correct > attempts`, bad dates, open rows without an error note,
  untested rows that aren't `0 | 0 | -`
- invalid bank JSON, wrong `area` key, duplicate ids, invalid questions, a question without `answer` (except open
  and custom)
- a custom question whose widget file is missing; a widget that breaks its contract (network, external scripts or
  URLs, storage, reaching into the page, over 100 KB, never calls `studyloop.onInit`/`studyloop.answer`)
- a `studyloop-widget` block in a note that isn't JSON, names a missing widget or has no `fallback`
  (references/custom-widgets.md); more than 3 in one note is a warning
- invalid results JSON or `tasks.json`; a bad `exam_date` or `review` setting; malformed `.reviews.jsonl` lines
- `Learning Dashboard.md` missing or different from what `recompute` would write

Warnings:
- `NN-` folders missing from the manifest; area without a practice file; missing bank file
- bank questions without a `concept`; results not recorded yet; problems in `rounds/current.json`
- custom questions with neither `answer` nor `model_answer`; widgets with hard-coded colours, no keyboard
  handling, or their own `postMessage`; malformed `.chats/` threads
- broken `[[wiki links]]` (code and dot folders are ignored; vault-root paths like `HS26/X/StudyVault/…` resolve)
- error notes without a table row
- `.reviews.jsonl` entries whose concept is in no tracker (renamed without `reviews --rename`)
