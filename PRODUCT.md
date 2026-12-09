# Product

## Platform

Studyloop: two agent skills (`/studyloop`, `/studyloop-setup`) plus a local web app. `skills/studyloop/app/server.py` (Python standard library) serves `index.html` plus fonts; every read and write of vault data goes through `studyvault.py`. Binds to 127.0.0.1 only. highlight.js comes from cdnjs; without a network, code keeps its indentation, just without colours.

## Users

A university student cramming for exams with the `/studyloop` skill, usually at a desk, sometimes on a phone, often several subjects in one evening.

## Product Purpose

Answer exam-style questions with real, correctly indented code, and see progress build up in the same StudyVault that `/studyloop` quizzes from. Success: a round takes one click to start, the result lands in the vault right away, and weak concepts are obvious at a glance.

## Capabilities

- Quiz: Claude-written rounds and bank practice rounds (open concepts weighted 4×, unseen questions preferred).
- Spaced repetition per concept: Leitner by default (SM-2 or FSRS per vault), paced by the exam date. A "Due today" round brings due concepts, most overdue first, then the day's share of new ones; "Keep going" goes beyond the plan. Every graded answer is logged to `.reviews.jsonl`, and the dashboard and Progress tab show what is due.
- Automatic tracking for bank rounds: concept rows, error notes and the Learning Dashboard update on submit.
- Progress: per-area share of concepts solved, open concepts with error notes, a daily streak of questions answered.
- To-do list per vault.
- Question bank editor with a live preview.
- Open answers in practice rounds: self-graded against the model answer, or checked by one short headless call to the picked model: Claude (Claude Code), GPT (Codex CLI), Gemini (Gemini CLI) or a local Ollama model. Each provider keeps its own login; the page stores no API keys.
- Custom exercises: when the five types can't test something (ordering code, trace tables), Claude writes a widget (HTML/CSS/JS) that runs in a sandboxed frame, styled with the page's theme variables and graded on submit.
- Chats: Ask threads are saved per vault and can be continued; the Claude Code sessions started in the vault's folder are listed next to them, read-only, with a resume command. On wide screens the list sits in a left rail and an open chat in a right panel. Chats can be deleted one at a time or in batches; a question thread links back to its round.
- Submitted rounds can be reopened (start page, chat link, or reload) to keep grading open answers.
- Three themes (Tide, Dark Lab, Soft Garden), switched from the header and remembered in localStorage.

The Pomodoro timer from the first version was removed (2026-11-24): nobody used it.

## Brand Commitments

Neo-brutalist, see `DESIGN.md`: 3px navy-ink rules, hard offset shadows, misty base, mint for active and correct, ocean teal for hero blocks, apricot only for streaks and celebrations. Archivo Black for numbers only, Space Grotesk for everything else.

## Principles

1. One click from opening the page to answering a question.
2. Code is shown exactly as written: indentation is content.
3. Celebrate real progress only; streak history is never faked.
4. Everything works from the keyboard and reads at AA contrast.
