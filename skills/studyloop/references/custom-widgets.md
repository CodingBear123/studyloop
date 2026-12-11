# Custom exercises: widgets

Use a widget when none of the five types (`single`, `multi`, `kprim`, `numeric`, `open`) can test the concept the
way the exam does. Examples: putting code lines in order, filling a trace table, dragging layers of an
architecture into place, clicking the cell of a memory diagram that changes. If a choice question or a number
does the job, use that instead: it's faster to answer and can't break.

**Reuse first.** List `question-bank/widgets/`. If a widget there fits (perhaps with different `data`), use it.
Otherwise start from the closest example in `references/widgets/` (copy it into the vault and change it):

| Example | Exercise | `data` | `answer` |
|---|---|---|---|
| `widgets/parsons.html` | put code lines or blocks in order | `{"items": [...]}` | indexes in the right order |
| `widgets/trace-table.html` | fill the empty cells of a table | `{"columns": [...], "rows": [[text or null]]}` | same grid, text in the null cells |

Write a new one only when neither fits. One widget is one *kind* of exercise, reused by many questions; the
question's `data` holds what changes.

## The question

```json
{"id": "per-007", "type": "custom", "widget": "parsons", "kind": "Order the code",
 "concept": "closure creation", "difficulty": "medium", "lang": "python",
 "prompt": "Put the lines in order so `make()()` returns 1.",
 "data": {"items": ["def make():", "    x = 1", "    def inner():", "        return x", "    return inner"]},
 "answer": [0, 1, 2, 3, 4], "answer_text": "def make, x = 1, def inner, return x, return inner",
 "explanation": "inner has to exist before make returns it."}
```

- `widget`: the file `question-bank/widgets/<widget>.html` (lowercase, digits, dashes).
- `kind`: the label on the card ("Order the code", "Trace table"). Short, the same for every question of a widget.
- `data`: a JSON object, whatever the widget reads. The prompt, code block, `explanation` and `ref` work as for
  every other type and are shown by the page, not the widget.
- `answer`: any JSON in the widget's format. Bank questions should have one (the page grades and records them);
  leave it out in rounds you write, like every key. Without a key, give `model_answer`: the answer is then
  graded like an open one (self-grading or Check with Claude on the page, or by you in the chat).
- `answer_text`: the key in words, shown after grading next to "answer". Optional but kind to the student.

## The widget file

A fragment: `<style>`, markup and one inline `<script>`. No `<html>`, `<head>` or `<body>`. The page wraps it,
adds the fonts and theme, and runs it in a sandboxed frame: no network, no access to the page, no storage, no
alerts. Everything it needs comes in through `data`; everything it gives back goes out through `studyloop`.

```html
<style>
  .hint { margin: 0 0 8px; font-size: .8125rem; color: var(--ink-3); }
  button { font: inherit; padding: 6px 12px; border: 1px solid var(--line-2); border-radius: var(--r-sm);
           background: var(--surface); color: var(--ink); cursor: pointer; }
  button[aria-pressed="true"] { border-color: var(--accent); background: var(--accent-soft); }
  .ok { border-color: var(--ok); background: var(--ok-soft); }
  .bad { border-color: var(--bad); background: var(--bad-soft); }
</style>
<p class="hint" id="hint">Pick every layer that talks to the network.</p>
<div id="root" role="group" aria-labelledby="hint"></div>
<script>
  let picked = new Set(), items = [];

  function send() {
    // value: plain JSON; summary: readable text (Claude grades from it); complete: false = page warns on submit
    studyloop.answer([...picked].sort(), [...picked].sort().map(i => items[i]).join(", "), picked.size > 0);
  }

  // Optional. Without it the page compares value and answer as JSON.
  studyloop.grade = (value, key) => {
    const right = items.filter((_, i) => value.includes(i) === key.includes(i)).length;
    return { correct: right === items.length, right, of: items.length };
  };

  studyloop.onInit(({ data, state, saved, key }) => {
    items = data.items;
    picked = new Set(saved || []);
    const review = state === "review";
    document.getElementById("root").innerHTML = items.map((t, i) =>
      `<button type="button" data-i="${i}" aria-pressed="${picked.has(i)}" ${review ? "disabled" : ""}
        class="${review && key ? (key.includes(i) === picked.has(i) ? "ok" : "bad") : ""}">${t}</button>`).join(" ");
    if (review) return;
    document.getElementById("root").onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      const i = +b.dataset.i;
      picked.has(i) ? picked.delete(i) : picked.add(i);
      b.setAttribute("aria-pressed", picked.has(i));
      send();
    };
    send();
  });
</script>
```

### `studyloop` (provided by the page)

| Call | What it does |
|---|---|
| `studyloop.onInit(fn)` | **Required.** `fn` gets `{data, state, saved, key, reveal, graded, correct, seed, lang, code_lang}` once the page is ready. Build the UI here, not at load time. |
| `studyloop.answer(value, summary, complete)` | **Required.** Call it on every change. `value` is plain JSON (it goes into the results file and is compared with `answer`); `summary` is one readable line ("1) def make() 2) x = 1 …"): the results file, the chat and Claude's grading read it; `complete: false` while something is still missing. |
| `studyloop.grade = (value, key) => ({correct, right, of, feedback})` | Optional. Called once on submit, when the question has a key. `right`/`of` show as "3 of 5 right"; `feedback` as a line under the verdict. Must not throw. |

`state` is `"answer"` while answering and `"review"` after submit: then render `saved` read-only, and when `key` is
given (practice rounds reveal it), mark what was right and show the correct answer. `key` is `null` while
answering: never try to show it then. `seed` is a number that stays the same for this question in this round:
use it for any shuffling (`parsons.html` has a seeded shuffle), so the student doesn't see a new order after a
reload. `lang` is the page language (`en` or `de`): write the widget's own words in it.

The frame's height follows the content automatically. Keep the widget no wider than the card (about 680 px)
and make it work at 360 px: wrap or scroll inside (`overflow-x: auto`) rather than overflowing.

## Design rules (it must look like the rest of the page)

- **Colours only from the theme variables**, never hex or rgb: `--ink` `--ink-2` `--ink-3` (text, strong to
  faint), `--surface` `--raised` `--field` `--bg` (backgrounds), `--line` `--line-2` (borders),
  `--accent` `--accent-soft` (focus, selection), `--ok` `--ok-soft` / `--bad` `--bad-soft` (right/wrong, only in
  review), `--warn`, `--slate`, `--plum` (+ `-soft`) for categories. They switch with light and dark mode.
- **Type**: `var(--sans)` is the default; `var(--mono)` for code (keep indentation: `white-space: pre` in a
  `<pre>`); `var(--serif)` only for big numbers. Sizes .75–1rem; no headings, the card already has the prompt.
- **Shape**: radii `var(--r-sm)` (6px) or `var(--r)`; 1px borders; no shadows, gradients, emoji or animation
  beyond short transitions (`var(--fast)`).
- **Keyboard**: every action works without a mouse. Use real `<button>`, `<input>`, `<select>` where you can;
  for custom controls give `tabindex="0"`, a role and an `aria-label`, and handle `keydown` (Space/Enter to
  act, arrows to move). Drag and drop always needs a keyboard path (see `parsons.html`: Space, ↑ ↓, Space).
  Leave the focus where the user was after a redraw. The page draws a focus ring with `--accent`.
- **Text**: short instructions in one `.hint` line at the top, hidden in review. Nothing that gives the answer
  away (no counts of right items unless the exam states them).

## Check it

`studyvault.py check VAULT` (and `validate-round`) lint every widget and fail on: `<script src>`, `<link>`,
`fetch`/XHR/WebSocket, `import`, storage or cookies, reaching into `parent`/`top`, external URLs, more than
100 KB, or a widget that never calls `studyloop.onInit` (and `studyloop.answer`, when a bank question uses it). Hard-coded colours, no keyboard
handling and calling `postMessage` yourself are warnings: fix them too. On the page, a widget that throws or
doesn't start within 3 seconds is replaced by a text box, so the question can still be answered; open the bank
editor's preview to try it before you hand out a round.

## Widgets in notes

A note can hold a widget too: an interactive explainer where clicking through teaches more than text and a
diagram (step through code with its variables, a slider that changes a formula's input, a diagram whose parts
explain themselves). Notes stay Markdown; the widget goes in a fenced block:

````
```studyloop-widget
{"widget": "stepper", "title": "Late binding in a loop of lambdas",
 "data": {"lang": "python", "code": "fs = []\nfor i in range(3):\n    fs.append(lambda: i)",
          "steps": [{"line": 1, "vars": {"fs": "[]"}, "note": "An empty list."}]},
 "fallback": "Each lambda keeps a reference to the same i, so after the loop all three return 2."}
```
````

- `widget` names a file in `question-bank/widgets/`, the same folder as exercise widgets. `data` is what it
  needs; `title` (optional) shows above it.
- `fallback` is required: one or two plain sentences with the point of the widget. Obsidian shows the block as
  text and Claude reads only the title and fallback when it uses the note (grading, Ask), so the fallback must
  stand on its own.
- In a note, `init` has `state: "note"`: nothing is answered or graded, and `studyloop.answer` does nothing. A
  widget used only in notes doesn't need to call it. A widget can serve both by branching on `ctx.state`.
- Use one only where the interaction teaches something, at most about 3 a note. Copy
  `widgets/stepper.html` (code stepping, ← → keys) when it fits, and follow the design rules above.
- `check` fails on a block that isn't JSON, names a widget that doesn't exist, or has no `fallback`. On the
  page, a widget that fails keeps its fallback text, with the error under it.
