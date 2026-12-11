"""Tests for the StudyVault data layer and the server's bank-round tracking.

    python3 -m unittest discover -s tests
"""
import json
import shlex
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "skills" / "studyloop" / "app"
sys.path.insert(0, str(APP))
import studyvault as sv  # noqa: E402
import srs  # noqa: E402
import server  # noqa: E402
import chats as chats_mod  # noqa: E402
import llm as llm_mod  # noqa: E402


def make_vault(tmp):
    v, _ = sv.init_vault(Path(tmp) / "Course" / "StudyVault", "Test Course",
                         ["01-Closures=Closures", "02-Binary-Data=Binary Data"], scope="sessions only")
    for a in v.areas():
        (v.path / a["folder"] / f"{a['title']} Practice.md").write_text("# practice\n[[Closures]]\n")
    (v.path / "01-Closures" / "Closures.md").write_text("# Closures\n`[[not a link]]`\n")
    return v


class VaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = make_vault(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_init_is_consistent(self):
        errs, warns = self.v.check()
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])
        self.assertEqual([a["slug"] for a in self.v.areas()], ["closures", "binary-data"])
        self.assertTrue((self.v.path / "concepts" / "binary-data.md").exists())
        self.assertTrue((self.v.path / "question-bank" / "closures.json").exists())

    def test_check_warns_about_missing_embedded_images(self):
        (self.v.path / "attachments").mkdir()
        (self.v.path / "attachments" / "graph.png").write_bytes(b"\x89PNG")
        q = {"id": "cl-001", "type": "single", "concept": "late binding", "answer": 0,
             "prompt": "Which plot? ![[graph.png]] and ![[attachments/graph.png|300]], not `![[code.png]]`",
             "options": ["![[gone.png|Alt]]", "b"]}
        self.assertEqual(sv.embedded_images(q), ["graph.png", "attachments/graph.png", "gone.png"])
        sv.write_json(self.v.bank_dir / "closures.json", {"area": "closures", "title": "Closures", "questions": [q]})
        errs, warns = self.v.check()
        self.assertEqual(errs, [])
        self.assertEqual([w for w in warns if "embeds" in w],
                         ["question-bank/closures.json: cl-001 embeds ![[gone.png]], which is not in the vault"])

    def test_record_and_recompute(self):
        self.v.record([
            {"area": "closures", "concept": "late binding", "correct": False,
             "confusion": "thought i was captured by value", "key_point": "closures look names up at call time"},
            {"area": "closures", "concept": "nonlocal", "correct": True},
        ], today="2026-11-24")
        rows, notes = self.v.concepts("closures")
        self.assertEqual([(r["name"], r["attempts"], r["correct"], r["status"]) for r in rows],
                         [("late binding", 1, 0, "open"), ("nonlocal", 1, 1, "solved")])
        self.assertIn("late binding", notes)
        self.assertNotIn(sv.PLACEHOLDER, self.v.concept_path("closures").read_text())
        st = self.v.stats()
        self.assertEqual((st["total"], st["correct"], st["rate"], st["unresolved"]), (2, 1, 50, 1))
        self.assertEqual(self.v.check()[0], [])
        # right the second time: solved, note kept as history
        self.v.record([{"area": "closures", "concept": "Late Binding", "correct": True}], today="2026-11-25")
        rows, notes = self.v.concepts("closures")
        self.assertEqual((rows[0]["name"], rows[0]["attempts"], rows[0]["correct"], rows[0]["status"]),
                         ("late binding", 2, 1, "solved"))
        self.assertIn("late binding", notes)
        # the old miss no longer counts against the rate; attempts are still kept
        st = self.v.stats()
        self.assertEqual((st["total"], st["correct"], st["rate"]), (3, 2, 100))
        self.assertIn("| Closures | 2 | 0 | 100% |", self.v.dashboard.read_text())
        self.assertEqual(self.v.check()[0], [])

    def test_wrong_again_replaces_note(self):
        a = {"area": "closures", "concept": "c", "correct": False, "confusion": "x1", "key_point": "k1 \\d"}
        self.v.record([a])
        self.v.record([dict(a, confusion="x2", key_point="k2")])
        text = self.v.concept_path("closures").read_text()
        self.assertIn("x2", text)
        self.assertNotIn("x1", text)
        self.assertEqual(text.count("**c**"), 1)

    def test_record_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            self.v.record([{"area": "nope", "concept": "c", "correct": True}])
        with self.assertRaises(ValueError):
            self.v.record([{"area": "closures", "concept": "c", "correct": False}])
        self.assertEqual(self.v.stats()["total"], 0)  # nothing half-written

    def test_check_finds_problems(self):
        self.v.concept_path("closures").write_text(
            "# C\n\n" + sv.TABLE_HEAD + "\n| x | 1 | 2 | 2026-11-24 | 🟢 |\n| y | 1 | 0 | 2026-11-24 | 🔴 |\n")
        (self.v.path / "concepts" / "stray.md").write_text("# stray\n")
        (self.v.path / "question-bank" / "closures.json").write_text(json.dumps(
            {"area": "closures", "questions": [{"id": "a", "type": "single", "prompt": "p", "options": ["1", "2"]},
                                               {"id": "a", "type": "open", "prompt": "q"}]}))
        errs, _ = self.v.check()
        text = "\n".join(errs)
        for needle in ("impossible", "without an error note", "stray.md", "duplicate id", "need an answer",
                       "out of date"):
            self.assertIn(needle, text)

    def test_validate_round(self):
        self.v.put_bank("closures", {"questions": [
            {"id": "c-1", "type": "single", "concept": "c", "prompt": "p", "options": ["a", "b"], "answer": 1}]})
        ok = {"id": "claude-1", "questions": [
            {"area": "closures", "concept": "c", "type": "open", "prompt": "Why?"},
            {"bank_ref": {"area": "closures", "id": "c-1"}}]}
        self.assertEqual(self.v.validate_round(ok), [])
        bad = {"id": "claude 1", "questions": [
            {"area": "zzz", "type": "single", "prompt": "p", "options": ["a", "b"], "answer": 0},
            {"bank_ref": {"area": "closures", "id": "missing"}}]}
        errs = "\n".join(self.v.validate_round(bad))
        for needle in ("round id", "not in studyvault.json", "concept missing", "leak", "not found"):
            self.assertIn(needle, errs)

    def test_migrate_old_vault(self):
        old = Path(self.tmp.name) / "Old" / "StudyVault"
        (old / "01-Topic-One").mkdir(parents=True)
        (old / "01-Topic-One" / "01 Practice.md").write_text("x")
        (old / "00-Dashboard").mkdir()
        (old / "concepts").mkdir()
        (old / "concepts" / "topic-one.md").write_text(
            "# T\n\n" + sv.TABLE_HEAD + "\n| a | 2 | 1 | 2026-11-20 | 🟢 |\n\n### Error Notes\n")
        (old / sv.DASHBOARD).write_text("| Topic One | 1 | 1 | 50% | 🟨 Fair | [[concepts/topic-one]] |\n")
        data, _, _ = sv.migrate_vault(old, write=True)
        self.assertEqual(data["areas"], [{"slug": "topic-one", "title": "Topic One", "folder": "01-Topic-One"}])
        self.assertEqual(data["extra_folders"], ["00-Dashboard"])
        v = sv.Vault(old)
        self.assertEqual(v.check()[0], [])
        st = v.stats()  # numbers are kept; the one concept was right last time
        self.assertEqual((st["total"], st["correct"], st["rate"]), (2, 1, 100))


    def test_custom_questions_and_widget_lint(self):
        refs = APP.parent / "references" / "widgets"
        for f in refs.glob("*.html"):  # the shipped examples are clean (the stepper is for notes: it never answers)
            self.assertEqual(sv.lint_widget(f.read_text(), answers=f.stem != "stepper"), ([], []), f.name)
        ok = {"id": "c-9", "type": "custom", "concept": "order", "prompt": "Order it.", "widget": "parsons",
              "kind": "Order the code", "data": {"items": ["a", "b"]}, "answer": [1, 0]}
        self.assertEqual(sv.validate_question(ok, "q", need_answer=True), [])
        self.assertEqual(sv.validate_question({**ok, "answer": None}, "q"), [])
        self.assertTrue(sv.validate_question({**ok, "widget": "../evil"}, "q"))
        self.assertTrue(sv.validate_question({**ok, "data": [1]}, "q"))
        # the bank refuses a question whose widget file is missing, then takes it
        with self.assertRaises(ValueError) as e:
            self.v.put_bank("closures", {"questions": [ok]})
        self.assertIn("not found", str(e.exception))
        self.v.widget_dir.mkdir(parents=True, exist_ok=True)
        (self.v.widget_dir / "parsons.html").write_text((refs / "parsons.html").read_text())
        self.v.put_bank("closures", {"questions": [ok]})
        self.assertEqual(self.v.check()[0], [])
        # contract breaks are errors, style slips are warnings
        base = "<script>studyloop.onInit(d => {}); studyloop.answer({});</script>"
        for bad in ("fetch('/api/progress')", '<script src="x.js"></script>', "localStorage.x = 1",
                    "parent.document.body", '<img src="https://evil.example/a.png">'):
            self.assertTrue(sv.lint_widget(base + bad)[0], bad)
        self.assertTrue(sv.lint_widget("<script>studyloop.answer({})</script>")[0])  # no onInit
        self.assertTrue(sv.lint_widget(base + "x" * sv.WIDGET_MAX)[0])
        errs, warns = sv.lint_widget(base + "<style>p{color:#ff0000}</style>")
        self.assertEqual(errs, [])
        self.assertTrue(warns)
        (self.v.widget_dir / "parsons.html").write_text(base + "fetch('x')")
        self.assertTrue(any("parsons" in e for e in self.v.check()[0]))

    def test_widgets_in_notes(self):
        import notes as nt
        demo = "<script>studyloop.onInit(ctx => {}); document.addEventListener('keydown', () => {});</script>"
        self.assertEqual(sv.lint_widget(demo, answers=False)[0], [])  # a note-only widget never answers
        self.assertTrue(sv.lint_widget(demo)[0])
        self.v.widget_dir.mkdir(parents=True, exist_ok=True)
        (self.v.widget_dir / "stepper.html").write_text(demo)
        note = self.v.path / "01-Closures" / "Closures.md"
        good = '```studyloop-widget\n{"widget": "stepper", "title": "Late binding", "data": {"steps": []},\n "fallback": "All three print 2."}\n```'
        note.write_text(f"# Closures\n\nText before.\n\n{good}\n\nText after.\n")
        self.assertEqual(self.v.check()[0], [])
        title, body = nt.Notes(self.v).section_text("01-Closures/Closures.md")
        self.assertIn("[interactive: Late binding] All three print 2.", body)
        self.assertNotIn('"widget"', body)
        # bad JSON, an unknown widget and a missing fallback are errors, with the line
        note.write_text("# Closures\n\n```studyloop-widget\n{oops}\n```\n\n"
                        '```studyloop-widget\n{"widget": "nope", "fallback": "x"}\n```\n\n'
                        '```studyloop-widget\n{"widget": "stepper"}\n```\n')
        errs = [e for e in self.v.check()[0] if "Closures.md" in e]
        self.assertEqual(len(errs), 3, errs)
        self.assertTrue(errs[0].startswith("01-Closures/Closures.md:3: studyloop-widget block: not JSON"))
        self.assertIn("'nope' not found", errs[1])
        self.assertIn("fallback", errs[2])
        # once a bank question uses it, the widget has to answer
        self.v.put_bank("closures", {"questions": []})
        bank = json.loads((self.v.bank_dir / "closures.json").read_text())
        bank["questions"] = [{"id": "c-1", "type": "custom", "concept": "x", "prompt": "p", "widget": "stepper"}]
        (self.v.bank_dir / "closures.json").write_text(json.dumps(bank))
        self.assertTrue(any("stepper.html" in e and "studyloop.answer" in e for e in self.v.check()[0]))

    def test_updating_the_last_row_keeps_the_table_apart(self):
        t = sv.concept_template("Area")
        for correct in (False, True, False):  # the last row is updated in place three times
            t = sv.apply_answer(t, "c1", correct, "mixed up", "the point", "2026-11-24")
        t = sv.apply_answer(t, "c2", False, "x", "y", "2026-11-24")  # a new concept lands in the table
        rows, notes = sv.parse_concepts_text(t)
        self.assertEqual([(r["name"], r["attempts"], r["correct"]) for r in rows], [("c1", 3, 1), ("c2", 1, 0)])
        self.assertNotIn("|###", t)
        self.assertIn("|\n\n### Error Notes", t)


class OldFormatTests(unittest.TestCase):
    """Trackers written by older /tutor versions, as found in real vaults."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "Mathe" / "StudyVault"
        (self.root / "01 Mengen").mkdir(parents=True)
        (self.root / "01 Mengen" / "Kprim 1.1.md").write_text("x")
        (self.root / "concepts").mkdir()
        (self.root / "concepts" / "01 Mengen.md").write_text(
            "# 01 Mengen – Konzept-Tracker\n\n> Notiz oben.\n\n"
            "| Konzept | Versuche | Richtig | Zuletzt getestet | Status |\n|---|---|---|---|---|\n"
            "| Betrag \\|x\\| | 2 | 0 | 2026-11-18 | 🔴 |\n"
            "| O(|Q|²) Laufzeit | 0 | 0 | — | ⚪ |\n"
            "| Teilmenge vs. Element (Definition) | 1 | 0 | 2026-11-18 | 🔴 |\n\n"
            "### Fehlernotizen\n\n**Betrag |x|**\n- Verwechslung: a\n- Kernpunkt: b\n\n"
            "**Teilmenge vs. Element**\n- Verwechslung: c\n- Kernpunkt: d\n")
        (self.root / "Lern-Dashboard.md").write_text(
            "| 01 Mengen | 0 | 3 | 0% | 🟥 Schwach | [[concepts/01 Mengen]] |\n")
        (self.root / "notes.md").write_text("see [[concepts/01 Mengen]] and [[Lern-Dashboard]]\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_migrate_converts_and_keeps_numbers(self):
        data, _, plan = sv.migrate_vault(self.root, write=True)
        self.assertEqual(data["language"], "de")
        self.assertEqual(plan["renamed"], {"01 Mengen.md": "mengen.md"})
        self.assertIn("Teilmenge vs. Element (Definition)", plan["notes_paired"]["mengen.md"].values())
        v = sv.Vault(self.root)
        self.assertEqual(v.check(), ([], []))
        rows, notes = v.concepts("mengen")
        self.assertEqual([r["status"] for r in rows], ["open", "untested", "open"])
        self.assertEqual(rows[0]["name"], "Betrag ∣x∣")
        self.assertEqual(v.stats()["total"], 3)
        text = v.concept_path("mengen").read_text()
        self.assertIn("> Notiz oben.", text)
        self.assertIn("### Fehlernotizen", text)
        self.assertIn("Stand pro Bereich", v.dashboard.read_text())
        self.assertIn("[[concepts/mengen]] and [[Learning Dashboard]]", (self.root / "notes.md").read_text())
        self.assertFalse((self.root / "Lern-Dashboard.md").exists())
        self.assertEqual(len(list(self.root.glob(".migrated-*/Lern-Dashboard.md"))), 1)
        # running it again changes nothing
        _, _, again = sv.migrate_vault(self.root)
        self.assertEqual((again["renamed"], again["normalized"], again["moved"]), ({}, [], []))

    def test_untested_row_becomes_tested(self):
        sv.migrate_vault(self.root, write=True)
        v = sv.Vault(self.root)
        v.record([{"area": "mengen", "concept": "O(|Q|²) Laufzeit", "correct": False,
                   "confusion": "x", "key_point": "y"}], today="2026-11-24")
        rows, notes = v.concepts("mengen")
        self.assertEqual((rows[1]["attempts"], rows[1]["last"], rows[1]["status"]), (1, "2026-11-24", "open"))
        self.assertIn("- Verwechslung: x", v.concept_path("mengen").read_text())
        self.assertEqual(v.check()[0], [])


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        v = make_vault(self.tmp.name)
        v.put_bank("closures", {"questions": [
            {"id": "c-1", "type": "single", "concept": "late binding", "prompt": "p",
             "options": ["a", "b", "c"], "answer": 2, "explanation": "because"}]})
        self.app = server.App(v.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bank_round_tracks_itself(self):
        r = self.app.sample_round(["closures"], 4, None)
        q = r["questions"][0]
        wrong = (q["answer"] + 1) % 3
        self.app.save_results({"round_id": r["id"], "source": "bank", "answers": [
            {"n": 1, "id": "c-1", "area": "closures", "concept": "late binding", "type": "single",
             "choice": wrong, "choice_text": q["options"][wrong], "answer": q["answer"], "correct": False}]})
        latest = sv.load_json(self.app.v.bank_dir / "results" / "latest.json")
        self.assertTrue(latest["tracked"])
        self.assertTrue(latest["answers"][0]["recorded"])
        rows, notes = self.app.v.concepts("closures")
        self.assertEqual(rows[0]["status"], "open")
        self.assertIn("because", notes["late binding"])
        self.assertEqual(self.app.v.check()[0], [])

    def test_question_types(self):
        ok = [
            {"id": "m", "type": "multi", "prompt": "p", "options": ["a", "b", "c"], "answer": [0, 2]},
            {"id": "k", "type": "kprim", "prompt": "p", "statements": ["s1", "s2", "s3", "s4"],
             "answer": [True, False, False, True]},
            {"id": "n", "type": "numeric", "prompt": "p", "answer": 7.7, "tolerance": 0.05, "unit": "%"},
        ]
        for q in ok:
            self.assertEqual(sv.validate_question(q, need_answer=True), [], q["id"])
        bad = [
            {"id": "m", "type": "multi", "prompt": "p", "options": ["a", "b"], "answer": []},
            {"id": "m", "type": "multi", "prompt": "p", "options": ["a", "b"], "answer": [0, 5]},
            {"id": "k", "type": "kprim", "prompt": "p", "statements": ["s1", "s2"], "answer": [True]},
            {"id": "k", "type": "kprim", "prompt": "p", "statements": ["s1", "s2"], "answer": [1, 0]},
            {"id": "n", "type": "numeric", "prompt": "p", "answer": "7.7"},
            {"id": "n", "type": "numeric", "prompt": "p", "answer": 1, "tolerance": -1},
            {"id": "n", "type": "numeric", "prompt": "p"},
        ]
        for q in bad:
            self.assertNotEqual(sv.validate_question(q, need_answer=True), [], q)
        # Claude-written rounds leave the key out
        self.assertEqual(sv.validate_question({"type": "kprim", "prompt": "p", "statements": ["a", "b"]}), [])

    def test_bank_round_shuffles_and_tracks_new_types(self):
        self.app.v.put_bank("closures", {"questions": [
            {"id": "m-1", "type": "multi", "concept": "free variables", "prompt": "p",
             "options": ["a", "b", "c", "d"], "answer": [1, 3]},
            {"id": "k-1", "type": "kprim", "concept": "cell objects", "prompt": "p",
             "statements": ["w", "x", "y", "z"], "answer": [True, True, False, False]}]})
        r = self.app.sample_round(["closures"], 4, None)
        by = {q["id"]: q for q in r["questions"]}
        m, k = by["m-1"], by["k-1"]
        self.assertEqual(sorted(m["options"][i] for i in m["answer"]), ["b", "d"])
        self.assertEqual({s for s, a in zip(k["statements"], k["answer"]) if a}, {"w", "x"})
        self.app.save_results({"round_id": r["id"], "source": "bank", "answers": [
            {"n": 1, "id": "m-1", "area": "closures", "concept": "free variables", "type": "multi",
             "choices": m["answer"], "choice_text": "b; d", "correct": True},
            {"n": 2, "id": "k-1", "area": "closures", "concept": "cell objects", "type": "kprim",
             "tf": [True, True, True, False], "choice_text": "1 true, 2 true, 3 true, 4 false", "correct": False}]})
        latest = sv.load_json(self.app.v.bank_dir / "results" / "latest.json")
        self.assertTrue(latest["tracked"])
        self.assertEqual(latest["tracked_count"], 2)
        status = {r["name"]: r["status"] for r in self.app.v.concepts("closures")[0]}
        self.assertEqual(status, {"free variables": "solved", "cell objects": "open"})
        text = "\n".join(server.question_text(dict(k, type="kprim")))
        self.assertIn("STATEMENTS", text)
        self.assertIn("CORRECT:", text)

    def test_open_answer_self_and_claude_grading(self):
        self.app.v.put_bank("closures", {"questions": [
            {"id": "c-2", "type": "open", "concept": "cell objects", "prompt": "What is a cell?",
             "model_answer": "a box shared by closure and outer scope", "explanation": "cells hold free variables"}]})
        rid = "bank-20261124-000001"
        self.app.save_results({"round_id": rid, "source": "bank", "answers": [
            {"n": 1, "id": "c-2", "area": "closures", "concept": "cell objects", "type": "open", "text": "no idea", "correct": None}]})
        self.assertFalse(sv.load_json(self.app.v.bank_dir / "results" / f"{rid}.json")["tracked"])
        r = self.app.grade_open({"round_id": rid, "n": 1, "mode": "self", "correct": False})
        self.assertEqual((r["correct"], r["tracked"]), (False, True))
        rows, notes = self.app.v.concepts("closures")
        self.assertEqual((rows[0]["name"], rows[0]["status"]), ("cell objects", "open"))
        self.assertIn("no idea", notes["cell objects"])
        latest = sv.load_json(self.app.v.bank_dir / "results" / "latest.json")
        self.assertTrue(latest["answers"][0]["recorded"] and latest["tracked"])
        with self.assertRaises(ValueError):  # no double counting
            self.app.grade_open({"round_id": rid, "n": 1, "mode": "self", "correct": True})
        self.assertEqual(self.app.v.check()[0], [])
        # Claude mode, with the CLI call stubbed
        rid2 = "bank-20261124-000002"
        self.app.save_results({"round_id": rid2, "source": "bank", "answers": [
            {"n": 1, "id": "c-2", "area": "closures", "concept": "cell objects", "type": "open", "text": "a shared box"}]})
        real = server.ask_claude
        server.ask_claude = lambda *a, **k: {"correct": True, "feedback": "Yes.", "confusion": "", "key_point": ""}
        try:
            r = self.app.grade_open({"round_id": rid2, "n": 1, "mode": "claude"})
        finally:
            server.ask_claude = real
        self.assertEqual((r["correct"], r["feedback"]), (True, "Yes."))
        self.assertEqual(sv.load_json(self.app.v.bank_dir / "results" / f"{rid2}.json")["answers"][0]["graded_model"],
                         server.pick_model(None))
        self.assertEqual(self.app.v.concepts("closures")[0][0]["status"], "solved")

    def test_a_misclicked_grade_can_be_taken_back(self):
        v = self.app.v
        v.put_bank("closures", {"questions": [
            {"id": "c-2", "type": "open", "concept": "cell objects", "prompt": "What is a cell?",
             "model_answer": "a shared box", "explanation": "cells hold free variables"}]})
        v.record([{"area": "closures", "concept": "cell objects", "correct": False,
                   "confusion": "thought it was a copy", "key_point": "it is shared"}], today="2026-11-20")
        tracker, log = v.concept_path("closures"), v.review_log
        before = (tracker.read_text(), log.read_text())

        def answer(rid):
            self.app.save_results({"round_id": rid, "source": "bank", "answers": [
                {"n": 1, "id": "c-2", "area": "closures", "concept": "cell objects", "type": "open",
                 "text": "a shared box", "correct": None}]})

        rid = "bank-20261124-000004"
        answer(rid)
        self.app.grade_open({"round_id": rid, "n": 1, "mode": "self", "correct": False})  # the misclick
        self.assertIn("a shared box", v.concepts("closures")[1]["cell objects"])
        r = self.app.ungrade({"round_id": rid, "n": 1})
        self.assertFalse(r["tracked"])
        self.assertEqual((tracker.read_text(), log.read_text()), before)  # row, old note and log all back
        a = sv.load_json(v.bank_dir / "results" / f"{rid}.json")["answers"][0]
        self.assertEqual((a["correct"], "recorded" in a, "undo" in a), (None, False, False))
        with self.assertRaises(ValueError):  # nothing left to take back
            self.app.ungrade({"round_id": rid, "n": 1})
        r = self.app.grade_open({"round_id": rid, "n": 1, "mode": "self", "correct": True})  # graded again
        row = v.concepts("closures")[0][0]
        self.assertEqual((row["attempts"], row["correct"], row["status"]), (2, 1, "solved"))
        self.assertEqual(v.check()[0], [])

        # with a later answer on the same concept, only the counts go back
        rid2 = "bank-20261124-000005"
        answer(rid2)
        self.app.grade_open({"round_id": rid2, "n": 1, "mode": "self", "correct": True})
        self.app.ungrade({"round_id": rid, "n": 1})
        row = v.concepts("closures")[0][0]
        self.assertEqual((row["attempts"], row["correct"], row["status"]), (2, 1, "solved"))
        self.assertEqual(len(srs.read_log(log)[0]), 2)

    def test_run_claude_opens_a_session_in_the_vault_folder(self):
        import shlex
        ran = []
        real = server.open_terminal
        server.open_terminal = lambda cmd: ran.append(cmd) or True
        try:
            text = "/studyloop-setup Add questions for:\n- closures: it's \"cells\" $(rm -rf ~)"
            r = self.app.run_claude({"prompt": text})
            self.assertTrue(r["launched"])
            self.assertEqual(ran, [r["command"]])
            parts = shlex.split(r["command"])  # the prompt reaches claude as one argument, unexpanded
            self.assertEqual((parts[0], parts[1], parts[2]), ("cd", str(self.app.v.path.parent), "&&"))
            self.assertEqual(parts[-1], text)
            r = self.app.run_claude({"prompt": "x", "launch": False})
            self.assertFalse(r["launched"])
            self.assertEqual(len(ran), 1)
            with self.assertRaises(ValueError):
                self.app.run_claude({"prompt": "  "})
        finally:
            server.open_terminal = real

    def test_tasks_keep_a_day_and_minutes(self):
        self.app.put_tasks({"tasks": [{"id": "a", "text": "Exam simulation (90 min)", "day": "2026-12-12"},
                                      {"id": "b", "text": "Read traps", "minutes": 15, "done": True}]})
        t = {x["id"]: x for x in self.app.get_tasks()["tasks"]}
        self.assertEqual((t["a"]["day"], "minutes" in t["a"], t["b"]["minutes"]), ("2026-12-12", False, 15))
        self.assertEqual((server.task_minutes(t["a"]), server.task_minutes({"text": "no length"})), (90, None))
        for bad in ({"text": "x", "day": "tomorrow"}, {"text": "x", "minutes": 0}, {"text": "x", "minutes": "5"}):
            with self.assertRaises(ValueError):
                self.app.put_tasks({"tasks": [bad]})

    def test_study_plan_puts_to_dos_on_their_days(self):
        v = self.app.v
        m = json.loads((v.path / "studyvault.json").read_text())
        m["exam_date"] = "2026-12-14"
        (v.path / "studyvault.json").write_text(json.dumps(m))
        self.app = server.App(v.path)
        today = srs.date.fromisoformat("2026-12-10")
        self.app.put_tasks({"tasks": [
            {"id": "sim", "text": "Simulation (90 min)", "day": "2026-12-12"},
            {"id": "old", "text": "Missed one", "day": "2026-12-01", "minutes": 20},
            {"id": "gone", "text": "Done long ago", "day": "2026-12-01", "done": True},
            {"id": "free", "text": "Some day"}]})
        r = self.app.study_plan(today)
        self.assertEqual([d["date"] for d in r["days"]], ["2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14"])
        self.assertTrue(r["days"][-1]["exam"])
        self.assertEqual(r["days_left"], 4)
        by = {d["date"]: d for d in r["days"]}
        self.assertEqual(by["2026-12-12"]["tasks"], ["sim"])
        self.assertEqual((by["2026-12-10"]["tasks"], r["late"]), (["old"], ["old"]))  # an undone past to-do moves to today
        self.assertEqual(r["unscheduled"], ["free"])
        mpq = r["minutes_per_question"]
        d = by["2026-12-12"]
        self.assertEqual(d["minutes"], round((d["reviews"] + d["new"]) * mpq + 90))
        self.assertEqual((by["2026-12-10"]["answered"], by["2026-12-10"]["tasks_done"]), (0, 0))
        with open(v.path / ".reviews.jsonl", "a") as f:  # today's answers show on today's row
            for ok in (True, False, True):
                f.write(json.dumps({"date": "2026-12-10", "area": "closures", "concept": "cells", "correct": ok}) + "\n")
        t = self.app.study_plan(today)["days"][0]
        self.assertEqual((t["answered"], t["answered_right"]), (3, 2))
        self.assertNotIn("answered", self.app.study_plan(today)["days"][1])

    def test_taking_back_the_first_grade_removes_the_row(self):
        v = self.app.v
        v.put_bank("closures", {"questions": [
            {"id": "c-2", "type": "open", "concept": "brand new", "prompt": "p", "model_answer": "m"}]})
        before = v.concept_path("closures").read_text()
        rid = "bank-20261124-000006"
        self.app.save_results({"round_id": rid, "source": "bank", "answers": [
            {"n": 1, "id": "c-2", "area": "closures", "concept": "brand new", "type": "open", "text": "x"}]})
        self.app.grade_open({"round_id": rid, "n": 1, "mode": "self", "correct": False})
        self.app.ungrade({"round_id": rid, "n": 1})
        self.assertEqual(v.concept_path("closures").read_text(), before)
        self.assertEqual(srs.read_log(v.review_log)[0], [])
        self.assertEqual(v.check()[0], [])

    def test_custom_answers_track_or_wait_for_grading(self):
        v = self.app.v
        v.widget_dir.mkdir(parents=True, exist_ok=True)
        (v.widget_dir / "parsons.html").write_text(
            (APP.parent / "references" / "widgets" / "parsons.html").read_text())
        v.put_bank("closures", {"questions": [
            {"id": "c-3", "type": "custom", "concept": "order", "prompt": "Order it.", "widget": "parsons",
             "data": {"items": ["a", "b"]}, "answer": [1, 0]},
            {"id": "c-4", "type": "custom", "concept": "layers", "prompt": "Arrange.", "widget": "parsons",
             "data": {"items": ["x", "y"]}, "model_answer": "y on top of x"}]})
        rid = "bank-20261124-000003"
        self.app.save_results({"round_id": rid, "source": "bank", "answers": [
            {"n": 1, "id": "c-3", "area": "closures", "concept": "order", "type": "custom", "widget": "parsons",
             "value": [0, 1], "choice_text": "a, b", "text": "a, b", "answer": [1, 0], "correct": False},
            {"n": 2, "id": "c-4", "area": "closures", "concept": "layers", "type": "custom", "widget": "parsons",
             "value": [1, 0], "choice_text": "y, x", "text": "y, x", "correct": None}]})
        res = sv.load_json(v.bank_dir / "results" / f"{rid}.json")
        self.assertFalse(res["tracked"])  # the keyless one still waits
        self.assertTrue(res["answers"][0]["recorded"])
        with self.assertRaises(ValueError):  # a widget-graded answer can't be regraded
            self.app.grade_open({"round_id": rid, "n": 1, "mode": "self", "correct": True})
        r = self.app.grade_open({"round_id": rid, "n": 2, "mode": "self", "correct": True})
        self.assertEqual((r["correct"], r["tracked"]), (True, True))
        rows = {r["name"]: r["status"] for r in v.concepts("closures")[0]}
        self.assertEqual((rows["order"], rows["layers"]), ("open", "solved"))
        self.assertEqual(v.check()[0], [])

    def test_notes_tree_read_and_question_refs(self):
        folder = self.app.v.path / "01-Closures"
        (folder / "Cells.md").write_text(
            "---\nsource: S04\n---\n# Cells\nintro\n## Late binding of loop variables\n"
            "Closures capture the variable, not the value, so late binding gives the last loop value.\n"
            "```python\n# not a heading\n```\n## Other\nunrelated text about bytes\n")
        tree = self.app.notes.tree()
        self.assertEqual(tree[0]["title"], "Closures")
        self.assertEqual(tree[0]["notes"][-1]["practice"], True)  # practice files last
        note = self.app.notes.read("01-Closures/Cells.md")
        self.assertEqual(note["meta"], {"source": "S04"})
        self.assertTrue(note["body"].startswith("# Cells"))
        for bad in ("../x.md", "concepts/../../../etc/passwd", ".migrated/x.md", "studyvault.json"):
            with self.assertRaises(ValueError):
                self.app.notes.read(bad)
        q = self.app.sample_round(["closures"], 1, None)["questions"][0]  # concept "late binding"
        self.assertEqual((q["note"]["path"], q["note"]["anchor"]), ("01-Closures/Cells.md", "late-binding-of-loop-variables"))
        self.assertEqual(self.app.notes.section_text(q["note"]["path"], q["note"]["anchor"])[1].count("not a heading"), 1)
        self.assertNotIn("bytes", self.app.notes.section_text(q["note"]["path"], q["note"]["anchor"])[1])
        explicit = self.app.notes.note_for({"ref": "Cells#Other", "concept": "late binding"})
        self.assertEqual((explicit["anchor"], explicit["auto"]), ("other", False))
        self.app.v.put_bank("closures", {"questions": [dict(self.app.v.bank_question("closures", "c-1"), ref="Nope#x")]})
        self.assertTrue(any("names no note" in w for w in self.app.v.check()[1]))

    def test_ask_passes_question_and_note(self):
        (self.app.v.path / "01-Closures" / "Cells.md").write_text("# Cells\n## Boxes\ncells are boxes\n")
        seen = {}
        real = server.run_llm
        server.run_llm = lambda prompt, model=None, schema=None, timeout=0: seen.update(p=prompt, m=model) or "An answer."
        try:
            first = self.app.ask({"message": "first", "model": "opus", "key": "r:bank-1:0",
                                  "question": {"area": "closures", "id": "c-1"},
                                  "student": "B", "note": {"path": "01-Closures/Cells.md", "anchor": "boxes"}})
            # a follow-up names only the thread: question, note and turns come from the saved thread
            r = self.app.ask({"message": "why?", "model": "opus", "thread_id": first["thread_id"]})
        finally:
            server.run_llm = real
        self.assertEqual(r, {"answer": "An answer.", "model": "opus", "thread_id": first["thread_id"]})
        for part in ("because", "CORRECT OPTION: C", "cells are boxes", "Student: first", "Tutor: An answer.", "why?"):
            self.assertIn(part, seen["p"])
        saved = self.app.chat("ask", first["thread_id"])
        self.assertEqual((saved["key"], saved["title"], len(saved["turns"])), ("r:bank-1:0", "first", 4))
        self.assertEqual(self.app.v.check()[1], [])
        self.assertEqual(server.pick_model("gpt"), llm_mod.default_model())
        with self.assertRaises(ValueError):
            self.app.ask({"message": "  "})

    def test_ask_includes_code_the_question_calls(self):
        d = self.app.v.path / "01-Closures"
        (d / "Saver.md").write_text("# Saver\n```python\nclass Saver:\n    def save(self, x):\n        pass\n```\n"
                                    "```python\ndef save(writer, thing):\n    for item in thing:\n        save(writer, item)\n```\n")
        defs = self.app.notes.definitions("`x = [1]; x.append(x)`, then `save(writer, x)`. print(len(x))?")
        self.assertEqual(len(defs), 1)
        self.assertIn("def save(writer, thing)", defs[0][1])  # the function, not the method; no print/len/append
        self.assertEqual(self.app.notes.definitions("def save(w, t): ...\nsave(w, 1)"), [])  # defined in the question
        seen = {}
        real = server.run_llm
        server.run_llm = lambda prompt, model=None, schema=None, timeout=0: seen.update(p=prompt) or "ok"
        try:
            self.app.ask({"message": "what does save(writer, x) do?"})
        finally:
            server.run_llm = real
        self.assertIn("CODE FROM THE COURSE NOTES (Saver)", seen["p"])

    def test_chats_lists_ask_threads_and_claude_code_sessions(self):
        course = self.app.v.path.parent
        projects = Path(self.tmp.name) / "projects"
        sid, other = "0b5e6c2a-1111-4222-8333-444455556666", "9f000000-1111-4222-8333-444455556666"

        def session(folder, sid, cwd, lines):
            d = projects / chats_mod.encode_dir(folder)
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")

        user = lambda text, cwd: {"type": "user", "cwd": cwd, "timestamp": "2026-12-01T10:00:00Z",
                                  "message": {"role": "user", "content": text}}
        session(course, sid, str(course / "StudyVault"), [
            {"type": "queue-operation", "content": "x"},
            user("<command-message>studyloop</command-message>\n<command-name>/studyloop</command-name>\n"
                 "<command-args>quiz me</command-args>", str(course / "StudyVault")),
            user("<system-reminder>internal</system-reminder>", str(course)),
            {"type": "assistant", "timestamp": "2026-12-01T10:00:05Z", "message": {"content": [
                {"type": "thinking", "thinking": "secret"},
                {"type": "tool_use", "name": "Bash", "input": {"description": "List areas"}},
                {"type": "text", "text": "Round 1 is ready."}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "lots"}]}},
            {"type": "custom-title", "customTitle": "Closures drill"}])
        # same encoded prefix, different folder (Course-Old): not this vault's
        session(Path(str(course) + "-Old"), other, str(course) + "-Old", [user("hi", str(course) + "-Old")])
        os.environ["STUDY_CLAUDE_PROJECTS"] = str(projects)
        real = server.run_llm
        server.run_llm = lambda *a, **k: "ok"
        try:
            self.app.ask({"message": "what is a cell?", "key": "n:01-Closures/Closures.md",
                          "note": {"path": "01-Closures/Closures.md"}})
            listed = self.app.chats()["chats"]
            self.assertEqual(sorted(c["source"] for c in listed), ["ask", "code"])
            code = next(c for c in listed if c["source"] == "code")
            self.assertEqual((code["id"], code["title"], code["messages"]), (sid, "Closures drill", 2))
            chat = self.app.chat("code", sid)
            self.assertEqual([t["role"] for t in chat["turns"]], ["user", "tools", "claude"])
            self.assertEqual(chat["turns"][0]["text"], "/studyloop quiz me")
            self.assertEqual(chat["turns"][1]["tools"], ["Bash: List areas"])
            self.assertNotIn("secret", json.dumps(chat))
            for bad in (other, "../../etc/passwd", "nope"):
                with self.assertRaises(ValueError):
                    self.app.chat("code", bad)
                with self.assertRaises(ValueError):  # only sessions of this folder can be resumed
                    self.app.run_claude({"resume": bad, "launch": False})
            r = self.app.run_claude({"resume": sid, "launch": False})  # resumed where it was started
            self.assertEqual(r["command"].split(" && ")[0], "cd " + shlex.quote(str(course / "StudyVault")))
            self.assertEqual(r["command"].split()[-2:], ["--resume", sid])
            self.assertFalse(r["launched"])
            ask = next(c for c in listed if c["source"] == "ask")
            self.assertEqual(ask["about"], "01-Closures/Closures.md")
            with self.assertRaises(ValueError):
                self.app.chat("ask", "../studyvault")
            self.app.asks.delete(ask["id"])
            self.assertEqual([c["source"] for c in self.app.chats()["chats"]], ["code"])
        finally:
            server.run_llm = real
            del os.environ["STUDY_CLAUDE_PROJECTS"]

    def test_submitted_rounds_reopen_and_link_their_chats(self):
        self.app.v.put_bank("closures", {"questions": [
            {"id": "c-2", "type": "open", "concept": "cell objects", "prompt": "What is a cell?",
             "model_answer": "a shared box"}]})
        r = self.app.sample_round(["closures"], 4, None)
        rid = r["id"]
        self.assertIsNone(self.app.review(rid))
        self.app.save_results({"round_id": rid, "source": "bank", "title": r["title"], "answers": [
            {"n": 1, "id": "c-2", "area": "closures", "concept": "cell objects", "type": "open", "text": "a box"}],
            "page": {"round": r, "answers": [{"text": "a box"}]}})
        res = sv.load_json(self.app.v.bank_dir / "results" / f"{rid}.json")
        self.assertNotIn("page", res)  # the snapshot lives in .rounds/, not in the results Claude reads
        rev = self.app.review(rid)
        self.assertEqual((rev["round"]["id"], rev["answers"], rev["results"]["tracked"]), (rid, [{"text": "a box"}], False))
        self.assertEqual([(x["id"], x["to_grade"]) for x in self.app.reviews()], [(rid, 1)])
        self.app.grade_open({"round_id": rid, "n": 1, "mode": "self", "correct": True})
        self.assertTrue(self.app.review(rid)["results"]["answers"][0]["recorded"])
        self.assertEqual(self.app.reviews()[0]["to_grade"], 0)
        with self.assertRaises(ValueError):
            self.app.review("../x")
        self.assertEqual(self.app.v.check()[0], [])
        os.environ["STUDY_CLAUDE_PROJECTS"] = str(Path(self.tmp.name) / "none")
        real = server.run_llm
        server.run_llm = lambda *a, **k: "ok"
        try:
            self.app.ask({"message": "why?", "key": f"r:{rid}:0", "question": {"prompt": "What is a cell?"}})
            self.app.ask({"message": "and this?", "key": "r:bank-19990101-000000:2", "question": {"prompt": "x"}})
            rows = {c["round"]: c for c in self.app.chats()["chats"]}
            self.assertEqual((rows[rid]["q"], rows[rid]["round_saved"]), (1, True))
            self.assertEqual((rows["bank-19990101-000000"]["q"], rows["bank-19990101-000000"]["round_saved"]), (3, False))
        finally:
            server.run_llm = real
            del os.environ["STUDY_CLAUDE_PROJECTS"]

    def test_deleting_chats_one_or_many(self):
        course = self.app.v.path.parent
        projects = Path(self.tmp.name) / "projects"
        d = projects / chats_mod.encode_dir(course)
        d.mkdir(parents=True)
        line = json.dumps({"type": "user", "cwd": str(course), "timestamp": "2026-12-01T10:00:00Z",
                           "message": {"role": "user", "content": "hi"}})
        old, busy = "0b5e6c2a-1111-4222-8333-444455556666", "1b5e6c2a-1111-4222-8333-444455556666"
        for sid in (old, busy):
            (d / f"{sid}.jsonl").write_text(line + "\n")
        (d / old / "subagents").mkdir(parents=True)
        os.utime(d / f"{old}.jsonl", (time.time() - 3600, time.time() - 3600))
        os.environ["STUDY_CLAUDE_PROJECTS"] = str(projects)
        real = server.run_llm
        server.run_llm = lambda *a, **k: "ok"
        try:
            ids = [self.app.ask({"message": f"q{i}", "key": f"n:{i}"})["thread_id"] for i in range(3)]
            self.assertEqual(len(self.app.chats()["chats"]), 5)
            r = self.app.delete_chats([{"source": "ask", "id": ids[0]}])  # one
            self.assertEqual((r["deleted"], r["errors"]), (1, []))
            r = self.app.delete_chats([{"source": "ask", "id": ids[1]}, {"source": "ask", "id": ids[2]},
                                       {"source": "code", "id": old}, {"source": "code", "id": busy},
                                       {"source": "code", "id": "../../x"}])  # several; a busy session stays
            self.assertEqual(r["deleted"], 3)
            self.assertEqual(sorted(e["id"] for e in r["errors"]), sorted([busy, "../../x"]))
            self.assertFalse((d / f"{old}.jsonl").exists() or (d / old).exists())
            self.assertEqual([c["id"] for c in self.app.chats()["chats"]], [busy])
            with self.assertRaises(ValueError):
                self.app.delete_chats([])
        finally:
            server.run_llm = real
            del os.environ["STUDY_CLAUDE_PROJECTS"]

    def test_model_ids_and_saved_prefs(self):
        for ok in ("opus", "fable", "claude-opus-4-8", "claude-sonnet-4-6[1m]", "claude-haiku-5-5"):
            self.assertEqual(server.pick_model(ok), ok)
        for bad in ("gpt-5", "--tools", "claude-", "claude-opus 4", "", None, 3):
            self.assertEqual(server.pick_model(bad), llm_mod.default_model())
        real = server.PREFS_FILE
        with tempfile.TemporaryDirectory() as tmp:
            server.PREFS_FILE = Path(tmp) / "sub" / "prefs.json"
            try:
                self.assertEqual(server.read_prefs(), {})
                server.write_prefs({"theme": "dark"})
                self.assertEqual(server.write_prefs({"model": "claude-opus-4-8", "theme": "neon", "x": 1}),
                                 {"theme": "dark", "model": "claude-opus-4-8"})
                # each provider remembers its model; a model under the wrong provider is dropped
                per = server.write_prefs({"models": {"claude": "opus", "openai": "openai:gpt-5", "gemini": "openai",
                                                     "ollama": "ollama:qwen3:8b", "x": "sonnet"}})["models"]
                self.assertEqual(per, {"claude": "opus", "openai": "openai:gpt-5", "ollama": "ollama:qwen3:8b"})
                server.write_prefs({"models": None})  # ignored, the saved ones stay
                self.assertIn("models", server.read_prefs())
                import threading  # saves at the same moment never leave a broken file behind
                ts = [threading.Thread(target=server.write_prefs, args=({"model": m, "models": {"claude": m}},))
                      for m in ("opus", "claude-opus-4-8", "haiku", "sonnet") * 5]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join()
                self.assertIn(json.loads(server.PREFS_FILE.read_text())["model"],
                              ("opus", "claude-opus-4-8", "haiku", "sonnet"))
                server.PREFS_FILE.write_text(json.dumps({"theme": "dark", "model": "claude-opus-4-8"}))
                html = server.index_html()
                self.assertIn('window.STUDY_PREFS = {"theme": "dark", "model": "claude-opus-4-8"};', html)
                self.assertLess(html.index("STUDY_PREFS"), html.index("applyTheme"))
            finally:
                server.PREFS_FILE = real

    def test_language_comes_from_the_notes(self):
        with tempfile.TemporaryDirectory() as d:
            v = Path(d) / "StudyVault"
            (v / "01-Basics").mkdir(parents=True)
            sv.write_json(v / "studyvault.json", {"subject": "X", "language": "en", "areas": []})
            self.assertEqual(sv.Vault(v).lang, "en")  # no notes yet: the manifest decides
            (v / "01-Basics" / "Grundlagen.md").write_text(
                "Die Bank ist ein Unternehmen, das Kredite vergibt und Einlagen von den Kunden annimmt. " * 10, encoding="utf-8")
            self.assertEqual(sv.detect_language(v), "de")
            self.assertEqual(sv.Vault(v).lang, "de")
            (v / "01-Basics" / "Grundlagen.md").write_text("The bank is a firm that lends and takes deposits from the public. " * 10)
            self.assertEqual(sv.Vault(v).lang, "en")

    def test_every_answer_type_counts_as_answered(self):
        for a in ({"choice": 0}, {"choices": [1, 2]}, {"tf": [None, True]}, {"text": " 42 "}):
            self.assertTrue(server.answered(a), a)
        for a in ({"choice": None}, {"choices": []}, {"tf": [None, None]}, {"text": "  "}, {}):
            self.assertFalse(server.answered(a), a)

    def test_explanation_follows_the_shuffle(self):
        text = "Kurz vorweg.\n(1) wahr: eins.\n(2) falsch: zwei\n  mit Fortsetzung.\n(3) wahr: drei.\n(4) falsch: vier."
        self.assertEqual(server.reorder_explanation(text, [3, 0, 2, 1]),
                         "Kurz vorweg.\n(1) falsch: vier.\n(2) wahr: eins.\n(3) wahr: drei.\n(4) falsch: zwei\n  mit Fortsetzung.")
        self.assertEqual(server.reorder_explanation("A) yes\nB) no", [1, 0], letters=True), "A) no\nB) yes")
        self.assertEqual(server.reorder_explanation("No numbers (2) here.", [1, 0]), "No numbers (2) here.")
        self.assertIsNone(server.reorder_explanation("(1) only one of two", [1, 0]))

    def test_old_themes_become_light(self):
        self.assertEqual(server.clean_prefs({"theme": "tide"}), {"theme": "light"})
        self.assertEqual(server.clean_prefs({"theme": "garden"}), {"theme": "light"})
        self.assertEqual(server.clean_prefs({"theme": "system"}), {"theme": "system"})
        self.assertEqual(server.clean_prefs({"theme": "neon"}), {})

    def test_autostart_files(self):
        import launch
        import plistlib
        real = launch.AGENT, launch.STARTUP, launch.DESKTOP
        with tempfile.TemporaryDirectory() as tmp:
            launch.AGENT, launch.STARTUP, launch.DESKTOP = (Path(tmp) / "a" / "agent.plist", Path(tmp) / "b" / "s.vbs",
                                                            Path(tmp) / "c" / "s.desktop")
            try:
                path = launch.set_autostart(True)
                self.assertTrue(path.is_file())
                self.assertTrue(str(path).startswith(tmp))
                text = path.read_text(encoding="utf-8")
                self.assertIn("launch.py", text)
                self.assertIn("--no-browser", text)
                if path.suffix == ".plist":
                    plist = plistlib.loads(path.read_bytes())
                    self.assertTrue(plist["RunAtLoad"])
                    self.assertEqual(plist["ProgramArguments"][-1], "--no-browser")
                self.assertEqual(launch.set_autostart(False), path)
                self.assertFalse(path.exists())
                launch.set_autostart(False)  # already off: no error
            finally:
                launch.AGENT, launch.STARTUP, launch.DESKTOP = real

    def test_launcher_remembers_folder(self):
        import launch
        real = server.PREFS_FILE
        with tempfile.TemporaryDirectory() as tmp:
            server.PREFS_FILE = Path(tmp) / "prefs.json"
            try:
                server.write_prefs({"theme": "dark"})
                root = self.app.vault.parent
                folder, vaults = launch.pick_vaults(str(root), False)
                self.assertEqual(vaults, [str(self.app.vault.resolve())])
                self.assertEqual(launch.pick_vaults(None, False), (folder, vaults))  # remembered, no dialog
                server.write_prefs({"model": "opus"})  # the page's saves keep the folder
                self.assertEqual(server.raw_prefs()["folder"], folder)
                self.assertEqual(server.read_prefs(), {"theme": "dark", "model": "opus"})
            finally:
                server.PREFS_FILE = real

    def test_progress_shape(self):
        p = self.app.progress()
        self.assertEqual({"areas", "open", "activity", "total", "schedule", "reviews"}, set(p))
        self.assertEqual(p["areas"][0]["bank"], 1)


if __name__ == "__main__":
    unittest.main()


class SpacedRepetitionTests(unittest.TestCase):
    D = staticmethod(lambda s: srs.date.fromisoformat(s))

    def log(self, *rows, area="closures", concept="late binding"):
        return [{"date": d, "area": area, "concept": concept, "correct": c} for d, c in rows]

    def test_leitner_moves_boxes(self):
        s = srs.replay(self.log(("2026-12-01", True), ("2026-12-04", True)))[srs.key("closures", "late binding")]
        self.assertEqual((s["state"]["box"], s["due"].isoformat()), (3, "2026-12-11"))  # right twice: box 3, 7 days
        s = srs.replay(self.log(("2026-12-01", True), ("2026-12-04", True), ("2026-12-11", False)))[("closures", "late binding")]
        self.assertEqual((s["state"]["box"], s["due"].isoformat(), s["lapses"]), (1, "2026-12-12", 1))

    def test_sm2_intervals(self):
        e = self.log(("2026-12-01", True), ("2026-12-02", True), ("2026-12-08", True))
        s = srs.replay(e, "sm2")[("closures", "late binding")]
        self.assertEqual((s["state"]["ivl"], s["due"].isoformat()), (15, "2026-12-23"))
        s = srs.replay(e + self.log(("2026-12-23", False)), "sm2")[("closures", "late binding")]
        self.assertEqual((s["state"]["ivl"], s["state"]["n"]), (1, 0))
        self.assertLess(s["state"]["ef"], 2.5)

    def test_fsrs_grows_on_right_and_shrinks_on_wrong(self):
        first = srs.replay(self.log(("2026-12-01", True)), "fsrs")[("closures", "late binding")]
        self.assertEqual(first["due"].isoformat(), "2026-12-04")  # default first stability for Good: ~3 days
        right = srs.replay(self.log(("2026-12-01", True), ("2026-12-04", True)), "fsrs")[("closures", "late binding")]
        wrong = srs.replay(self.log(("2026-12-01", True), ("2026-12-04", False)), "fsrs")[("closures", "late binding")]
        self.assertGreater(right["state"]["s"], first["state"]["s"])
        self.assertLess(wrong["state"]["s"], first["state"]["s"])
        self.assertGreater(wrong["state"]["d"], right["state"]["d"])

    def test_exam_caps_the_gap(self):
        e = self.log(("2026-12-01", True), ("2026-12-04", True), ("2026-12-11", True))  # box 4: 14 days
        s = srs.replay(e, exam=self.D("2026-12-20"))[("closures", "late binding")]
        self.assertEqual(s["due"].isoformat(), "2026-12-19")
        s = srs.replay(e, exam=self.D("2027-03-01"))[("closures", "late binding")]
        self.assertEqual(s["due"].isoformat(), "2026-12-25")

    def concept(self, name, status="untested", attempts=0, correct=0, order=0, area="closures"):
        return {"area": area, "name": name, "status": status, "attempts": attempts, "correct": correct,
                "excluded": False, "order": order}

    def test_forecast_is_stable_and_starts_with_today(self):
        cfg = srs.settings({"exam_date": "2026-12-20"})
        concepts = [self.concept("late binding", "open", 3, 1)] + [self.concept(f"c{i}", order=i + 1) for i in range(12)]
        entries = self.log(("2026-12-01", True), ("2026-12-05", False), ("2026-12-08", False))
        today = self.D("2026-12-10")
        a = srs.forecast(concepts, entries, cfg, today)
        self.assertEqual(a, srs.forecast(concepts, entries, cfg, today))  # fixed seed: same numbers every load
        self.assertEqual(a["days"][0]["date"], "2026-12-10")
        self.assertEqual(a["days"][-1]["date"], "2026-12-19")  # up to the day before the exam
        p = srs.plan(concepts, entries, cfg, today)
        self.assertEqual((a["days"][0]["reviews"], a["days"][0]["new"]), (len(p["due"]), p["new_left"]))
        # new concepts come in before the cutoff (2026-12-17) and not after
        self.assertEqual(sum(d["new"] for d in a["days"]), 12)
        self.assertEqual([d["new"] for d in a["days"] if d["date"] >= "2026-12-17"], [0, 0, 0])
        self.assertTrue(all(d["p90_reviews"] >= d["reviews"] for d in a["days"]))

    def test_forecast_with_sure_answers_matches_the_schedule(self):
        cfg = srs.settings({})
        concepts = [self.concept("late binding", "solved", 1000, 1000)]  # right-rate ~1
        entries = self.log(("2026-12-09", True))  # box 2: due 12-12, then box 3: due 12-19
        f = srs.forecast(concepts, entries, cfg, self.D("2026-12-10"), runs=20)
        due = [d["date"] for d in f["days"] if d["reviews"]]
        self.assertEqual(due, ["2026-12-12", "2026-12-19"])
        self.assertEqual(len(f["days"]), 14)  # no exam date: two weeks

    def test_new_concepts_follow_the_exam_date(self):
        cfg = srs.settings({"exam_date": "2027-01-01"})  # cutoff 3 days before: 2026-12-29
        today = self.D("2026-12-09")  # 20 days to the cutoff
        self.assertEqual(srs.new_quota(cfg, 60, 0, today), 3)
        self.assertEqual(srs.new_quota(cfg, 55, 5, today), 3)  # a big day keeps today's quota from shrinking
        self.assertEqual(srs.new_quota(cfg, 55, 0, self.D("2026-12-10")), 3)  # ...and tomorrow spreads the rest
        self.assertEqual(srs.new_quota(cfg, 30, 0, self.D("2026-12-29")), 0)
        self.assertEqual(srs.new_quota(srs.settings({}), 60, 0, today), 5)
        self.assertEqual(srs.settings({"exam": {"date": "2027-02-03"}})["exam_date"].isoformat(), "2027-02-03")
        self.assertEqual(srs.settings({"review": {"algorithm": "nope", "new_per_day": -1}})["algorithm"], "leitner")
        self.assertEqual(srs.validate_settings({"exam_date": "soon", "review": {"algorithm": "x", "round_size": 0}}),
                         ["exam_date 'soon' must be YYYY-MM-DD", "review.algorithm must be one of leitner, sm2, fsrs",
                          "review.round_size must be a whole number ≥ 1"])

    def test_plan_orders_and_pauses(self):
        concepts = [{"area": "a", "name": n, "status": st, "attempts": at, "correct": co, "order": i}
                    for i, (n, st, at, co) in enumerate([("x", "solved", 2, 2), ("y", "open", 1, 0), ("z", "solved", 1, 1),
                                                         ("n1", "untested", 0, 0), ("n2", "untested", 0, 0)])]
        concepts.append({"area": "ex", "name": "skip", "status": "untested", "attempts": 0, "correct": 0,
                         "excluded": True, "order": 9})
        log = (self.log(("2026-12-01", True), area="a", concept="x") + self.log(("2026-12-01", False), area="a", concept="y")
               + self.log(("2026-12-05", True), area="a", concept="z"))
        cfg = srs.settings({"review": {"new_per_day": 1}})
        pl = srs.plan(concepts, log, cfg, self.D("2026-12-04"))
        # x due 12-04 (box 2 = 3 days), y due 12-02 (2 days overdue, open) -> y first; z not due
        self.assertEqual([i["concept"] for i in pl["due"]], ["y", "x"])
        self.assertEqual([i["concept"] for i in pl["new"]], ["n1", "n2"])
        self.assertEqual((pl["new_left"], pl["overdue"]), (1, 1))
        self.assertEqual([i["concept"] for i in pl["later"]], ["z"])
        cfg["round_size"] = 1  # 2 due > 2 * 1? no; 3 due would be
        self.assertFalse(srs.plan(concepts, log, cfg, self.D("2026-12-04"))["paused"])
        self.assertTrue(srs.plan(concepts, log, cfg, self.D("2026-12-09"))["paused"])
        self.assertEqual(srs.plan(concepts, log, cfg, self.D("2026-12-09"))["new_left"], 0)


class ReviewLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = make_vault(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_record_logs_and_backfills_once(self):
        # an older vault: a tracker row from before the log existed
        self.v.record([{"area": "closures", "concept": "nonlocal", "correct": True}], today="2026-11-20")
        self.v.review_log.unlink()
        self.assertEqual([e["concept"] for e in self.v.review_entries()], ["nonlocal"])  # read as if backfilled
        self.assertFalse(self.v.review_log.exists())  # but nothing written by reading
        self.v.record([{"area": "binary-data", "concept": "endianness", "correct": False,
                        "confusion": "c", "key_point": "k"}], today="2026-11-24")
        entries, problems = srs.read_log(self.v.review_log)
        self.assertEqual(problems, [])
        self.assertEqual([(e["date"], e["concept"], e["correct"]) for e in entries],
                         [("2026-11-20", "nonlocal", True), ("2026-11-24", "endianness", False)])
        self.assertEqual(self.v.check()[0], [])

    def test_rename_and_orphans(self):
        self.v.record([{"area": "closures", "concept": "late binding", "correct": True}], today="2026-11-20")
        text = self.v.concept_path("closures").read_text().replace("| late binding |", "| late-binding lookup |")
        self.v.concept_path("closures").write_text(text)
        self.v.recompute()
        self.assertTrue(any("'late binding' is not in concepts/closures.md" in w for w in self.v.check()[1]))
        self.assertEqual(self.v.rename_reviews("closures", "Late Binding", "late-binding lookup"), 1)
        self.v.recompute()
        self.assertFalse(any(".reviews.jsonl" in w for w in self.v.check()[1]))

    def test_dashboard_reviews_section(self):
        m = json.loads(self.v.manifest_path.read_text())
        m["exam_date"] = "2099-01-01"
        self.v.write_manifest(m)
        self.v.record([{"area": "closures", "concept": "late binding", "correct": True}], today="2026-11-20")
        dash = self.v.dashboard.read_text()
        self.assertIn("## Reviews", dash)
        self.assertIn("| Closures | 1 | 0 |", dash)  # due long ago
        self.assertIsNotNone(sv.dashboard_date(dash))
        self.assertEqual(self.v.check()[0], [])
        # a dashboard written on an earlier day still checks out against that day
        old = self.v.render_dashboard(today=srs.date(2026, 11, 21))
        self.v.dashboard.write_text(old)
        self.assertEqual(self.v.check()[0], [])
        self.assertIn("| Closures | 0 | 1 |", old)  # due 11-23: within the next 7 days
        m["review"] = {"algorithm": "anki"}
        self.v.write_manifest(m)
        self.assertTrue(any("review.algorithm" in e for e in self.v.check()[0]))

    def test_excluded_and_bad_lines(self):
        self.v.review_log.write_text('{"date": "2026-11-20", "area": "closures", "concept": "x", "correct": true}\nnot json\n')
        entries, problems = srs.read_log(self.v.review_log)
        self.assertEqual((len(entries), problems), (1, ["line 2: not a review entry"]))
        self.assertTrue(any("line 2" in e for e in self.v.check()[0]))


class DueRoundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        v = make_vault(self.tmp.name)
        v.put_bank("closures", {"questions": [
            {"id": "c-1", "type": "single", "concept": "late binding", "prompt": "p", "options": ["a", "b"], "answer": 0},
            {"id": "c-2", "type": "single", "concept": "Late Binding", "prompt": "q", "options": ["a", "b"], "answer": 1},
            {"id": "c-3", "type": "single", "concept": "nonlocal", "prompt": "r", "options": ["a", "b"], "answer": 1}]})
        rows = "| late binding | 0 | 0 | - | untested |\n| nonlocal | 0 | 0 | - | untested |\n| cells | 0 | 0 | - | untested |\n"
        p = v.concept_path("closures")
        head = sv.table_head(sv.labels("en"))
        p.write_text(p.read_text().replace(head + "\n", head + "\n" + rows, 1))
        m = json.loads(v.manifest_path.read_text())
        m["review"] = {"new_per_day": 2}
        v.write_manifest(m)
        v.recompute()
        self.app = server.App(v.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_due_round_and_keep_going(self):
        self.assertEqual(len(self.app.v.concepts("closures")[0]), 3)
        d = self.app.due()
        self.assertEqual((d["due"], d["new_today"], d["untested"], d["more"]), (0, 2, 3, 1))
        self.assertEqual(d["need_question"], [])  # the first two new ones both have bank questions
        r = self.app.due_round("due")
        self.assertEqual(r["due_mode"], "due")
        self.assertEqual(sorted(q["concept"].lower() for q in r["questions"]), ["late binding", "nonlocal"])
        # answer them (one wrong): both leave today's plan, the wrong one comes back tomorrow
        answers = [{"n": i + 1, "id": q["id"], "area": "closures", "concept": q["concept"], "type": "single",
                    "choice": 0, "choice_text": q["options"][0], "answer": q["answer"], "correct": q["concept"] == "nonlocal"}
                   for i, q in enumerate(r["questions"])]
        self.app.save_results({"round_id": r["id"], "source": "bank", "answers": answers})
        d = self.app.due()
        self.assertEqual((d["due"], d["new_today"], d["untested"]), (0, 0, 1))
        self.assertEqual(self.app.due_round("due")["questions"], [])
        more = self.app.due_round("more")  # "cells" has no bank question; reviewed today are not early-reviewed
        self.assertEqual(more["questions"], [])
        self.assertEqual(self.app.v.check()[0], [])

    def test_concepts_without_a_question_are_listed(self):
        m = json.loads(self.app.v.manifest_path.read_text())
        m["review"] = {"new_per_day": 3}
        self.app.v.write_manifest(m)
        self.assertEqual(self.app.due()["need_question"], [{"area": "closures", "concept": "cells"}])


class HTTPSecurityTests(unittest.TestCase):
    """The real HTTP server: only the study page itself may use it, not other websites."""

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        self.tmp = tempfile.TemporaryDirectory()
        v = make_vault(self.tmp.name)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler({"Course": server.App(v.path)}))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        h = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", **(headers or {})}
        data = body.encode() if isinstance(body, str) else body
        if data is not None and "Content-Length" not in h:
            h["Content-Length"] = str(len(data))
        for k, val in h.items():
            if val is not None:
                c.putheader(k, val)
        c.endheaders(data)
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out

    def test_page_works(self):
        self.assertEqual(self.req("GET", "/")[0], 200)
        self.assertEqual(self.req("GET", "/api/vaults", headers={"Host": f"localhost:{self.port}"})[0], 200)
        ok = {"Origin": f"http://127.0.0.1:{self.port}"}
        self.assertEqual(self.req("POST", "/api/note-ref", '{"area": "closures", "question": {}}', ok)[0], 200)
        self.assertEqual(self.req("PUT", "/api/tasks?vault=Course", '{"tasks": []}', ok)[0], 200)

    def test_page_load_restarts_a_server_whose_code_changed(self):
        restarts = []
        old_stamp, old_restart = server.CODE_STAMP, server.up.restart_later
        server.up.restart_later = restarts.append
        try:
            server.CODE_STAMP = [("server.py", 0)]  # as if server.py was edited after the server started
            status, body = self.req("GET", "/")
            self.assertEqual((status, restarts), (503, [self.srv]))
            self.assertIn(b"Restarting", body)
            self.assertEqual(self.req("GET", "/api/vaults")[0], 200)  # the API keeps answering meanwhile
            server.CODE_STAMP = server.code_stamp()
            self.assertEqual(self.req("GET", "/")[0], 200)
            self.assertEqual(len(restarts), 1)
        finally:
            server.CODE_STAMP, server.up.restart_later = old_stamp, old_restart

    def test_app_files(self):
        # what makes it installable: manifest, service worker, icons
        for path, ctype in (("/manifest.webmanifest", "application/manifest+json"), ("/sw.js", "text/javascript"),
                            ("/icons/icon-192.png", "image/png"), ("/icons/icon-maskable-512.png", "image/png")):
            status, body = self.req("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(body, path)
        manifest = json.loads(self.req("GET", "/manifest.webmanifest")[1])
        self.assertEqual((manifest["name"], manifest["display"]), ("Studyloop", "standalone"))
        self.assertEqual(self.req("GET", "/icons/nope.png")[0], 404)
        self.assertEqual(self.req("GET", "/icons/../server.py")[0], 404)

    def test_other_websites_are_refused(self):
        # DNS rebinding: a foreign Host can't read anything
        self.assertEqual(self.req("GET", "/api/vaults", headers={"Host": "evil.example:%d" % self.port})[0], 403)
        self.assertEqual(self.req("GET", "/", headers={"Host": "evil.example"})[0], 403)
        # cross-site "simple" POSTs (no preflight) are refused before they touch the vault
        res = '{"round_id": "evil-1", "source": "bank", "answers": []}'
        self.assertEqual(self.req("POST", "/api/results", res, {"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.req("POST", "/api/results", res, {"Content-Type": None})[0], 403)
        self.assertEqual(self.req("POST", "/api/results", res, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/ask", '{"message": "hi"}', {"Origin": "null"})[0], 403)
        self.assertFalse((Path(self.tmp.name) / "Course/StudyVault/question-bank/results/evil-1.json").exists())

    def test_bad_bodies(self):
        self.assertEqual(self.req("POST", "/api/note-ref", "{}", {"Content-Length": "-1"})[0], 400)
        self.assertEqual(self.req("POST", "/api/note-ref", "{}", {"Content-Length": "99999999999"})[0], 400)
        self.assertEqual(self.req("POST", "/api/note-ref", "[1, 2]")[0], 400)
        self.assertEqual(self.req("POST", "/api/note-ref", "not json")[0], 400)
        self.assertEqual(self.req("PUT", "/api/tasks", '{"tasks": [1]}')[0], 400)  # refused with a reason
    def test_widgets_and_fonts(self):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", "/fonts/instrument-sans-latin.woff2")
        r = c.getresponse()
        r.read()
        self.assertEqual((r.status, r.getheader("Access-Control-Allow-Origin")), (200, "*"))  # sandboxed widgets
        c.close()
        self.assertEqual(json.loads(self.req("GET", "/api/widgets?vault=Course")[1]), [])
        self.assertEqual(self.req("GET", "/api/widget?vault=Course&name=nope")[0], 404)
        self.assertNotEqual(self.req("GET", "/api/widget?vault=Course&name=../server")[0], 200)
        d = Path(self.tmp.name) / "Course/StudyVault/question-bank/widgets"
        d.mkdir()
        (d / "demo.html").write_text("<p>hi</p>")
        self.assertEqual(json.loads(self.req("GET", "/api/widget?vault=Course&name=demo")[1]),
                         {"name": "demo", "source": "<p>hi</p>"})

    def test_update_and_restart_need_the_page(self):
        evil = {"Origin": "https://evil.example"}
        self.assertEqual(self.req("POST", "/api/update", "{}", evil)[0], 403)
        self.assertEqual(self.req("POST", "/api/restart", "{}", {"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.req("GET", "/api/update", headers={"Host": "evil.example"})[0], 403)



class LLMTests(unittest.TestCase):
    """The other providers, with fake CLIs and a fake Ollama: nothing leaves this machine."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = {k: getattr(llm_mod, k) for k in ("CLAUDE", "CODEX", "GEMINI", "OLLAMA_URL", "DEFAULT")}
        llm_mod._ollama.update(at=0.0, models=[])
        llm_mod.OLLAMA_URL = "http://127.0.0.1:9"  # nothing listens there

    def tearDown(self):
        for k, val in self.saved.items():
            setattr(llm_mod, k, val)
        llm_mod._ollama.update(at=0.0, models=[])
        self.tmp.cleanup()

    def fake(self, name, body):
        f = Path(self.tmp.name) / name
        f.write_text(f"#!{sys.executable}\nimport json, sys\nargs = sys.argv[1:]\n{body}\n")
        f.chmod(0o755)
        return str(f)

    def test_model_ids(self):
        for ok, prov in (("sonnet", "claude"), ("claude-opus-4-8", "claude"), ("openai", "openai"),
                         ("openai:gpt-5", "openai"), ("gemini", "gemini"), ("gemini:gemini-2.5-pro", "gemini"),
                         ("ollama:qwen3:8b", "ollama"), ("ollama:hf.co/org/model", "ollama")):
            self.assertEqual(llm_mod.provider(ok), prov, ok)
        for bad in ("ollama", "openai:--model", "openai: x", "codex", "gpt-5", "openai:", "", None):
            self.assertIsNone(llm_mod.provider(bad), bad)
        llm_mod.CLAUDE, llm_mod.GEMINI, llm_mod.CODEX = None, None, "/bin/codex"
        llm_mod.DEFAULT = "sonnet"  # Claude Code isn't installed: the first provider that is takes over
        self.assertEqual(llm_mod.default_model(), "openai")
        self.assertEqual([p["id"] for p in llm_mod.providers()], ["openai"])

    def test_codex_and_gemini_calls(self):
        llm_mod.CODEX = self.fake("codex", """
out = args[args.index("--output-last-message") + 1]
json.dump(args, open(out + ".args", "w"))
open(out, "w").write('Sure:\\n```json\\n{"correct": true, "feedback": "ok", "confusion": "", "key_point": "k"}\\n```')
""")
        v = llm_mod.run("You grade this.", "openai:gpt-5", server.GRADE_SCHEMA)
        self.assertEqual((v["correct"], v["key_point"]), (True, "k"))
        llm_mod.GEMINI = self.fake("gemini", """
if "--model" in args and args[args.index("--model") + 1] == "broken":
    sys.stderr.write("Please set an Auth method\\n"); sys.exit(1)
print(json.dumps({"response": "Gemini says hi to " + args[args.index("-p") + 1][:3]}))
""")
        self.assertEqual(llm_mod.run("You there?", "gemini"), "Gemini says hi to You")
        with self.assertRaises(ValueError) as e:
            llm_mod.run("x", "gemini:broken")
        self.assertIn("Please set an Auth method", str(e.exception))
        llm_mod.GEMINI = None
        with self.assertRaises(ValueError) as e:
            llm_mod.run("x", "gemini")
        self.assertIn("gemini command", str(e.exception))

    def test_codex_runs_read_only_with_the_model(self):
        llm_mod.CODEX = self.fake("codex", """
out = args[args.index("--output-last-message") + 1]
open(out, "w").write(json.dumps(args))
""")
        args = json.loads(llm_mod.run("Hello", "openai:gpt-5"))
        self.assertEqual(args[0], "exec")
        self.assertIn("read-only", args)
        self.assertEqual(args[args.index("--model") + 1], "gpt-5")
        self.assertEqual(args[-1], "Hello")
        self.assertNotIn("--model", json.loads(llm_mod.run("Hello", "openai")))  # Codex picks its default

    def test_ollama(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        seen = {}

        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, d):
                b = json.dumps(d).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                self.reply({"models": [{"name": "llama3.2:latest"}, {"name": "qwen3:8b"}]})

            def do_POST(self):
                seen.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.reply({"message": {"content": '{"correct": false, "feedback": "f", "confusion": "c", "key_point": "k"}'}})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            llm_mod.OLLAMA_URL = f"http://127.0.0.1:{srv.server_address[1]}"
            self.assertEqual(llm_mod.ollama_models(), ["ollama:llama3.2", "ollama:qwen3:8b"])
            v = llm_mod.run("Grade it.", "ollama:qwen3:8b", server.GRADE_SCHEMA)
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual((v["correct"], seen["model"], seen["stream"]), (False, "qwen3:8b", False))
        self.assertEqual(seen["format"], server.GRADE_SCHEMA)
        llm_mod._ollama.update(at=0.0, models=[])
        llm_mod.OLLAMA_URL = "http://127.0.0.1:9"
        self.assertEqual(llm_mod.ollama_models(), [])  # not running: not offered
        with self.assertRaises(ValueError) as e:
            llm_mod.run("x", "ollama:llama3.2")
        self.assertIn("Ollama", str(e.exception))


class UpdaterTests(unittest.TestCase):
    """The Update button: a git checkout that follows GitHub (here a local bare repository)."""

    def setUp(self):
        import subprocess
        import updater
        self.up, self.old_repo = updater, updater.REPO
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.g = lambda cwd, *a: subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                                                 *a], check=True, capture_output=True, text=True).stdout
        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(t / "origin.git")], check=True)
        for name in ("mine", "other"):
            subprocess.run(["git", "clone", "-q", str(t / "origin.git"), str(t / name)], check=True, capture_output=True)
        self.mine, self.other = t / "mine", t / "other"
        self.commit(self.other, "skills/studyloop/SKILL.md", "v1", "first")
        self.g(self.other, "push", "-q", "origin", "HEAD:main")
        self.g(self.mine, "pull", "-q", "origin", "main")
        self.g(self.mine, "branch", "-q", "--set-upstream-to=origin/main")
        updater.REPO = self.mine

    def tearDown(self):
        self.up.REPO = self.old_repo
        self.tmp.cleanup()

    def commit(self, repo, rel, text, msg):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
        self.g(repo, "add", "-A")
        self.g(repo, "commit", "-q", "-m", msg)

    def test_finds_and_pulls_an_update(self):
        self.assertFalse(self.up.status(force=True)["available"])
        self.commit(self.other, "skills/studyloop/SKILL.md", "v2", "Better hints")
        self.g(self.other, "push", "-q", "origin", "HEAD:main")
        st = self.up.status(force=True)
        self.assertEqual((st["behind"], st["can_update"], st["changes"]), (1, True, ["Better hints"]))
        self.up.apply()
        self.assertEqual((self.mine / "skills/studyloop/SKILL.md").read_text(), "v2")
        self.assertFalse(self.up.status(force=True)["available"])

    def test_local_edits_are_not_overwritten(self):
        self.commit(self.other, "skills/studyloop/SKILL.md", "v2", "theirs")
        self.g(self.other, "push", "-q", "origin", "HEAD:main")
        (self.mine / "skills/studyloop/SKILL.md").write_text("my edit")
        self.assertTrue(self.up.status(force=True)["local_changes"])
        with self.assertRaisesRegex(ValueError, "your own changes|Your own changes"):
            self.up.apply()
        self.assertEqual((self.mine / "skills/studyloop/SKILL.md").read_text(), "my edit")

    def test_not_a_git_checkout(self):
        plain = Path(self.tmp.name) / "plain"
        self.up.REPO = plain
        asked, real = [], self.up.fetch_json
        self.up.fetch_json = lambda url: asked.append(url) or self.answer(url)
        try:
            st = self.up.status(force=True)  # nothing to date it by: no notice, and no call to GitHub
            self.assertEqual((st["can_update"], st["available"], asked), (False, False, []))
            self.assertIn("installer", st["reason"])
            (plain / "skills").mkdir(parents=True)  # an unpacked archive: files carry the commit's date
            (plain / "skills" / "x.md").write_text("x")
            stamp = 1_765_000_000  # 2025-12-06T05:46:40Z
            os.utime(plain / "skills" / "x.md", (stamp, stamp))
            st = self.up.status(force=True)
            self.assertIn("since=2025-12-06T05:46:40Z", asked[-1])
            self.assertEqual((st["available"], st["can_update"], st["behind"], st["changes"]), (True, False, 1, ["Newer"]))
            self.assertTrue(st["install_command"])
            (plain / ".studyloop-version").write_text("a" * 40 + "\n")  # the commit the installer noted
            st = self.up.status(force=True)
            self.assertIn("/compare/" + "a" * 40 + "...main", asked[-1])
            self.assertEqual((st["behind"], st["changes"]), (2, ["Second", "First"]))
            self.up.fetch_json = lambda url: (_ for _ in ()).throw(OSError("offline"))
            self.assertFalse(self.up.status(force=True)["available"])  # offline: no notice, no error
        finally:
            self.up.fetch_json = real

    @staticmethod
    def answer(url):
        c = lambda msg, when="2025-12-06T05:46:40Z": {"commit": {"message": msg + "\n\nbody", "committer": {"date": when}}}
        if "/compare/" in url:
            return {"ahead_by": 2, "commits": [c("First"), c("Second")]}
        return [c("Newer", "2025-12-07T10:00:00Z"), c("Already here")]  # the second is the copy's own commit

    def test_windows_skill_copies_are_refreshed(self):
        home = Path(self.tmp.name) / "home"
        ours, theirs = home / ".claude/skills/studyloop", home / ".claude/skills/studyloop-setup"
        ours.mkdir(parents=True)
        (ours / ".claude-study-tool").write_text("old marker")
        theirs.mkdir(parents=True)
        (theirs / "SKILL.md").write_text("someone else's")
        self.assertEqual(self.up.refresh_copies(home), ["studyloop"])
        self.assertEqual((ours / "SKILL.md").read_text(), "v1")
        self.assertTrue((ours / ".studyloop").exists())
        self.assertEqual((theirs / "SKILL.md").read_text(), "someone else's")

    def test_old_skill_names_move_to_new_ones(self):
        home = Path(self.tmp.name) / "home"
        skills = home / ".claude/skills"
        skills.mkdir(parents=True)
        (skills / "study").symlink_to(self.mine / "skills" / "study")          # Mac link, dangling after the pull
        copy = skills / "study-vault"                                           # Windows copy of ours
        copy.mkdir()
        (copy / ".studyloop").write_text("ours")
        (skills / "other").symlink_to(self.mine)                               # someone else's link stays
        self.assertEqual(sorted(self.up.rename_old(home)), ["study", "study-vault"])
        self.assertFalse((skills / "study").is_symlink())
        self.assertEqual(Path(os.readlink(skills / "studyloop")), self.mine / "skills" / "studyloop")
        self.assertFalse(copy.exists())
        self.assertTrue((skills / "studyloop-setup").is_dir())
        self.assertTrue((skills / "other").is_symlink())


class StatusWordTests(unittest.TestCase):
    def test_restatus_rewrites_old_emoji(self):
        text = sv.TABLE_HEAD + "\n| x | 1 | 1 | 2026-11-24 | 🟢 |\n| y | 1 | 0 | 2026-11-24 | 🔴 |\n| z | 0 | 0 | - | ⚪ |\n"
        self.assertIn("| solved |", sv.restatus(text))
        self.assertIn("| open |", sv.restatus(text))
        self.assertIn("| neu |", sv.restatus(text, "de"))
        rows, _ = sv.parse_concepts_text(sv.restatus(text, "de"))
        self.assertEqual([r["status"] for r in rows], ["solved", "open", "untested"])

    def test_badge_has_no_emoji(self):
        self.assertEqual(sv.badge(50), "Fair")
        self.assertEqual(sv.badge(None, "de"), "Ungemessen")
