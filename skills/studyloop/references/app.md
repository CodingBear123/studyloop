# The page, rounds, bank and results

`APP/server.py` (standard library Python, binds to 127.0.0.1:8765) serves `APP/index.html`. One server
covers every StudyVault under `--root`. Each vault is addressed by its id: the path from the root to the
folder that holds `StudyVault/` (e.g. `Fall26/Biology`).

```bash
python3 APP/server.py --root ~/notes            # every StudyVault under ~/notes
python3 APP/server.py --vault path/to/StudyVault # just this one
```

It finds vaults at startup, so restart it after creating one. Port taken → it's probably already running:
`curl -s http://127.0.0.1:8765/api/vaults`.

## Tabs

- **Quiz**: the round Claude wrote (`?round=current`), practice rounds from the bank, the To do list (`tasks.json`).
  A submitted round stays reopenable: the page saves it as shown (shuffled options, the answers typed) in
  `StudyVault/.rounds/<round_id>.json`, lists the latest under "Recent rounds" on the start page, and keeps
  `?review=<round_id>` in the address, so open answers can still be graded after leaving or reloading.
- **Notes**: every note of the vault rendered from its Markdown (headings, tables, callouts with folds, code,
  `[[wiki links]]`, `![[images]]`, `$math$` and `$$math$$` via KaTeX, interactive ```` ```studyloop-widget ```` blocks
  in the same sandbox as custom exercises, see `custom-widgets.md`), with a filter and an "Open in Obsidian" link. Deep link:
  `?view=notes&note=<path in the vault>&h=<heading anchor>`.
- **Progress**: share of solved concepts per area and the open concepts with their error notes, streak of answers per day.
- **Plan**: every day until the exam (the next two weeks without an exam date): the reviews and new concepts
  the schedule will bring that day, the to-dos given that day (`"day"` in `tasks.json`), and an estimated time
  (`review.minutes_per_question` × questions + the to-dos' minutes). The review counts are a forecast:
  `srs.forecast` replays the schedule 200 times (fixed seed, so the numbers stay put), each concept answered at
  its right-rate so far, and shows the average and, on busy days, the 90th percentile ("up to 30 if it goes
  badly"). Today's numbers are exact (the same as Due today) and count only what is left; the row
  also shows how many answers were given today (`answered`, `answered_right` in `GET /api/plan`). Undated to-dos sit under "Not on a day yet",
  each with a day picker and a minutes box (`PUT /api/tasks`). `GET /api/plan`.
- **Chats**: every chat of the vault, newest first, in two sections: **Questions**, the Ask threads from the page
  (saved, can be continued), and **Claude Code** (folds, the page remembers it), the Claude Code sessions started in the vault's folder or below (read-only here; "Continue in Terminal" opens
  `claude --resume <id>` in a Terminal window in the folder it was started in, `POST /api/claude-run {"resume"}`,
  and "Copy resume command" copies that line). Deep link: `?view=chats&chat=ask:<id>` or `chat=code:<uuid>`. A thread asked about
  a quiz question links back to its round ("Open the round at Q3"). Delete one with its trash button, or several
  with "Select". Deleting a Claude Code session removes its file from `~/.claude/projects/` (one written to in
  the last minute is refused: it may be open). From 1280 px wide the list sits in a rail on the left on every
  tab; from 1680 px a chat opens in a panel on the right, next to the quiz or notes.
- **Question bank**: add and edit questions per area (validated by `studyvault.py` before saving).

API (all take `?vault=<id>`): `GET /api/vaults`, `GET /api/areas`, `GET /api/progress`,
`GET|PUT /api/tasks`, `GET|PUT /api/bank/<area>`, `GET /api/round?id=current`,
`GET /api/round?area=a,b&n=4&types=single`, `GET /api/round?due=due|more[&n=]`, `GET /api/due`, `POST /api/results` (with `"page": {"round", "answers"}`, kept in
`.rounds/`), `GET /api/review?id=<round_id>` (`{"round", "answers", "results"}`), `GET /api/reviews` (the latest
reopenable rounds), `POST /api/grade-open`, `POST /api/ungrade`, `POST /api/claude-run`, `GET /api/plan`, `GET /api/notes`
(the note tree), `GET /api/note?path=`, `GET /api/asset?path=` (embedded images), `POST /api/note-ref`
(`{"area", "question"}` → the section that covers it), `POST /api/ask`, `GET /api/chats`,
`GET /api/chat?source=ask|code&id=`, `POST /api/chat-delete` (`{"items": [{"source": "ask"|"code", "id"}]}` → `{"deleted", "errors"}`), `GET /api/widgets`,
`GET /api/widget?name=` (`{"name", "source"}`). Without `?vault`: `GET|PUT /api/prefs`
(`{"theme", "model"}`; theme is `light`, `dark` or `system`, older `tide`/`garden` read as `light`; saved in
`~/.config/studyloop/prefs.json` or `STUDY_PREFS`, inlined into the page so the theme is right before first
paint), `GET /api/update` (`?check` skips the hourly cache: is GitHub
ahead of this git checkout), `POST /api/update` (`git pull --ff-only`, re-copy Windows skill copies, restart),
`POST /api/restart` (`launch.py --restart` after editing the app's Python files; loading the page also restarts a
server whose Python files changed since it started, since the page is read from disk and the API is not). Static: `/fonts/*.woff2`,
`/icons/*.png`, `/manifest.webmanifest` and `/sw.js` (the page is an installable app; the service worker caches
fonts and icons and shows a "Studyloop isn't running" page when the server is down).

Only the page itself may use the API: requests need `Host: 127.0.0.1:<port>` (or `localhost`), and POST/PUT
need `Content-Type: application/json` and no foreign `Origin`. Other websites in the browser get 403.

## Question

```json
{
  "id": "per-003",                 // bank only; unique in the file; letters, digits, - _
  "area": "persistence",           // manifest slug; required in rounds, implied in the bank
  "concept": "naive save aliasing",// tracker row name; hidden from the user until graded
  "type": "single",                // single | multi | kprim | numeric | open | custom
  "lang": "python",                // highlight language
  "difficulty": "hard",            // easy | medium | hard
  "prompt": "What does `load(save(x))` return? Supports `inline`, **bold**, ```fences```.",
  "code": "a = [1]\nx = [a, a]",   // shown as a block, indentation kept exactly
  "options": ["...", "..."],       // single and multi, 2-8
  "options_code": true,            // render options as code
  "answer": 2,                     // the key, see below. Bank: required. Your rounds: OMIT
  "model_answer": "...",           // open only, bank
  "explanation": "...",            // shown after submit when the round reveals answers
  "source": "HS24 exam OA.3",
  "ref": "Persistence Format#Aliasing"  // optional: the note section that covers it (see below)
}
```

**Answer key per type.** `single`: option index (`2`). `multi`: list of the correct option indexes
(`[0, 2]`, at least one). `kprim`: `statements` (2–8 strings, usually 4) instead of `options`, and `answer` is one
true/false per statement (`[true, false, false, true]`). `numeric`: a number (`1024`, `7.71`), plus optional
`tolerance` (± absolute, default exact) and `unit` (`"CHF"`, `"%"`); the page accepts `1'024`, `1 024`, `7,7`,
`3/4`. `open`: no `answer`; the bank gives `model_answer`. `custom`: an interactive exercise drawn by a widget,
`question-bank/widgets/<widget>.html`, with `widget`, `kind` (the card's label), `data` (a JSON object for the
widget), `answer` (any JSON in the widget's format; optional, without it give `model_answer` and it is graded
like an open answer) and optional `answer_text` (the key in words). See `custom-widgets.md`.

**Images.** `prompt`, `options`, `statements`, `explanation` and `model_answer` can embed an image from the
vault the Obsidian way: `![[diagram.png]]`, `![[diagram.png|Alt text]]` or `![[diagram.png|300]]` (width in
pixels). A vault path or just the file name works; the page loads it through `/api/asset` and fits it to the
card. `studyvault.py check` warns when an embedded image is not in the vault. Inside backticks and in `code`
it stays text.

**Note reference.** After grading, every question links to the note section that covers it ("Read: Note ›
Heading", opens in a side panel). `ref` names it as `Note title#Heading` or `folder/Note.md#Heading`. Without
`ref` the server picks the section of the question's area whose words match the concept, prompt and
explanation best (practice files and "Exam Patterns" sections count less). Set `ref` when the automatic pick
is wrong; `check` warns when a `ref` names no note. The bank editor shows the automatic pick.

## Round you write: `question-bank/rounds/current.json`

```json
{"id": "claude-20261124-1", "title": "Drill: Persistence", "reveal": false,
 "questions": [ {question}, {"bank_ref": {"area": "interpreter", "id": "int-001"}} ]}
```

- `id`: `claude-YYYYMMDD-N`. Overwrite the file each round.
- No `answer` in questions you write (the page would leak it). A `bank_ref` brings its stored answer along,
  so keep `reveal: false`.
- Run `studyvault.py validate-round VAULT` after writing it.

## Results: `question-bank/results/<round_id>.json` and `latest.json`

```json
{"round_id": "claude-20261124-1", "source": "claude", "submitted_at": "2026-11-24T15:02:11",
 "tracked": false,
 "answers": [
   {"n": 1, "id": null, "area": "persistence", "concept": "naive save aliasing", "type": "single",
    "choice": 1, "choice_letter": "B", "choice_text": "...", "answer": null, "correct": null},
   {"n": 2, "area": "java", "concept": "...", "type": "open", "text": "their answer", "correct": null}]}
```

Other types: `multi` gives `choices` (sorted indexes) and `choice_letters` (`"AC"`); `kprim` gives `tf` (one
`true`/`false`/`null` per statement, in the order shown) and `right` (how many match, bank rounds only);
`numeric` gives `text` (as typed) and `value` (parsed number or `null`); `custom` gives `widget`, `value` (what
the widget reported), `text` and `choice_text` (its readable summary: grade from this) and, when the widget
grades, `right`/`of`. Every type but `open` has
`choice_text`, a readable summary. Options and statements are shuffled only in bank rounds, so in your rounds
indexes match your key.
In a bank question's `explanation`, write one line per item starting with `(1)`, `(2)`… (Kprim) or `A)`,
`B)`… (options): a shuffle moves and renumbers those lines with their items. If such marks cover only some
items, the question is not shuffled.

- `source: "claude"`: you grade everything, then `studyvault.py record` with the `round_id`, which sets
  `"tracked": true`.
- `source: "bank"`: the user started it on the page. The page graded every answer with a key (all types but
  open), the server recorded
  them and set `"recorded": true` on each. Open answers with a bank `model_answer` can be graded on the page
  too (see below), which also sets `"recorded": true` plus `"graded_by": "self" | "claude"` and `"feedback"`.
  `"tracked": true` means nothing is left. Otherwise grade only the answered open questions without
  `"recorded"` and record those with the `round_id`.
- Fallback paste string: `STUDY round=<id> | 1=B | 2="free text" | 3=AC | 4=TFFT | 5="7,7"` (`-` = no answer;
  multi lists the letters, Kprim gives T/F per statement, numbers come quoted as typed, custom gives its summary quoted).

## Due rounds (spaced repetition)

The Quiz tab's **Due today** block shows today's due and new concepts, the overdue count and the days to the exam
(`GET /api/due`). **Start due round** asks one bank question per concept, the one asked longest ago, most overdue
and weakest first, then today's new concepts (`GET /api/round?due=due`, up to `review.round_size`). **Keep going**
(`?due=more`) brings the next new concepts, then early reviews. Due concepts with no bank question are listed
in a fold-out with an editable `/studyloop-setup` prompt that asks for questions for them. **Run in Claude Code**
(`POST /api/claude-run {"prompt"}`) opens a Terminal window in the vault's folder running `claude '<prompt>'`, an
ordinary interactive session with its usual permission prompts; **Copy command** (`"launch": false`, or anywhere
but macOS) copies that line instead. The page runs nothing else itself. Answers are graded and recorded like any bank round, and each one goes into
`.reviews.jsonl`. The Progress tab lists every tested concept with its next review date (`schedule` and `reviews`
in `GET /api/progress`).

## Bank practice rounds

The server picks questions at random, weights ones whose concept is open four times higher, prefers questions
seen less often, shuffles options and reveals answers after submit. A new error note from a practice round
uses the option the user picked as the confusion and the question's `explanation` as the key point, so give
bank questions a useful `explanation` and a `concept`.

## Open answers on the page

After a practice round is saved, each answered open question shows its model answer and three buttons:
**I had it** / **I missed it** (self-grading) and **Check with <model>** (Claude, GPT, Gemini or an Ollama
model, whichever is picked). All three call `POST /api/grade-open {"round_id", "n", "mode": "self"|"claude",
"correct", "model"}`, which records the concept (right or wrong, with an error note) and updates the results
file; `mode: "claude"` means "by a model" and the answer gets `graded_model`. The check is one headless call
through `llm.py` (no tools, empty working folder, no saved session), which takes a few seconds; nothing runs
in the background. The button only shows when the server finds at least one provider (see below).
A grade can be taken back with **Undo** (a misclick, or a check the user disagrees with): `POST /api/ungrade
{"round_id", "n"}` puts the tracker row, the error note and the review log back as they were before that grade
(only the counts go down if the concept was answered again since) and the answer can be graded again. Rounds Claude wrote are still graded in the
chat: the page has no model answers for them.

## Asking a model on the page

After grading, every question has **Ask <model>**, and every note in the Notes tab and the side panel has
an **Ask <model>** button above it that opens an Ask box docked to the bottom of the reader while you scroll.
Each message is one headless call like the check above (no tools, no files), with the question, the user's
answer, the answer key when the page has it, the note section and the thread so far in the prompt.

Two pickers in the header set the model for checks and questions: the **provider** (only the ones the server
finds; hidden when there is just one) and that provider's **model**. Each provider remembers its own model, so
someone with several subscriptions can switch back and forth. Each provider is reached through its own tool,
which keeps the login (subscription or API key); the page stores no keys:

| Provider | Needs | Model ids |
|---|---|---|
| Claude | Claude Code, `claude` (or `STUDY_CLAUDE`) | `sonnet`, `opus`, `haiku`, `fable` (newest of each), `claude-opus-4-8`, ... (`STUDY_CLAUDE_MODELS=a,b,c` replaces the list) |
| GPT | OpenAI's Codex CLI, `codex` (or `STUDY_CODEX`), signed in | `openai` (Codex's default model), `openai:<id>` (`STUDY_OPENAI_MODELS=a,b` adds some to the list) |
| Gemini | Google's Gemini CLI, `gemini` (or `STUDY_GEMINI`), signed in | `gemini` (its default model), `gemini:<id>` (`STUDY_GEMINI_MODELS`) |
| Ollama | Ollama running (`STUDY_OLLAMA_URL`, default `http://127.0.0.1:11434`) | `ollama:<name>`, the installed models are listed |

Codex runs as `codex exec --sandbox read-only`, Gemini as `gemini -p ... --output-format json`, both in an empty
folder; a grading call asks for a JSON object and the server reads it out of the reply. "Other model ID…"
takes any id of that form. An unknown id falls back to the default: `STUDY_MODEL` (or `STUDY_CLAUDE_MODEL`,
default `sonnet`) when its provider is there, else the first model of the first provider found. The choice is
saved with the theme (`/api/prefs`: `model` is the current one, `models` the last one per provider,
`{"claude": "opus", "openai": "openai:gpt-5"}`); the server sends `providers` and `default_model` in
`/api/vaults`.

Threads are saved per vault in `StudyVault/.chats/<id>.json` (a dot folder: Obsidian and `check` skip it):
`{"id": "ask-YYYYMMDD-xxxxxxxx", "key", "created", "updated", "title", "model", "context": {"question", "student",
"note"}, "turns": [{"role": "user"|"claude", "text", "at", "model"}]}`. `key` names what the thread is about on
the page (`n:<note path>`, `r:<round id>:<question index>`), so an Ask box reopens its latest thread after a
reload ("New thread" starts over). `POST /api/ask` takes `thread_id` to continue one: the server reads the
context and the turns from the file. The Chats tab lists these threads next to the Claude Code sessions of the
vault's folder (read from `~/.claude/projects/`, or `STUDY_CLAUDE_PROJECTS`; changed only when the person deletes
a session on the page). `GET /api/chats` gives question threads `round`, `q` (1-based) and `round_saved`.
