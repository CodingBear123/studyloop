"""Spaced repetition for a StudyVault: which concepts come due, and when.

Every graded answer is one line in StudyVault/.reviews.jsonl ({"date", "area", "concept", "correct"}).
Nothing else is stored: the schedule is worked out by replaying that log through the vault's algorithm
("review": {"algorithm": "leitner" | "sm2" | "fsrs"} in studyvault.json), so switching algorithms loses nothing.

Grades are right or wrong only: wrong counts as "Again", right as "Good".
With "exam_date" in the manifest (or "exam": {"date": ...}), gaps are capped to end the day before the exam and new concepts are spread
over the days left until "new_cutoff_days" (default 3) before it.
"""
import json
import math
from datetime import date, timedelta

LOG = ".reviews.jsonl"
ALGORITHMS = ("leitner", "sm2", "fsrs")
DEFAULTS = {"algorithm": "leitner", "new_per_day": 5, "new_cutoff_days": 3, "round_size": 10, "minutes_per_question": 1.5}
LEITNER_GAPS = (1, 3, 7, 14, 30)  # days, box 1..5
# FSRS-4.5 default weights (open-spaced-repetition); used as published, no per-user tuning
FSRS_W = (0.4072, 1.1829, 3.1262, 15.4722, 7.2102, 0.5316, 1.0651, 0.0234, 1.616, 0.1544, 1.0824,
          1.9813, 0.0953, 0.2975, 2.2042, 0.2407, 2.9466)
FSRS_DECAY, FSRS_FACTOR = -0.5, 19 / 81  # with these, the interval for 90% retention is S days


def key(area, concept):
    return (area, " ".join((concept or "").split()).lower())


def settings(manifest):
    """The vault's review settings with defaults filled in; bad values fall back to the default."""
    raw = manifest.get("review") if isinstance(manifest.get("review"), dict) else {}
    out = dict(DEFAULTS)
    if raw.get("algorithm") in ALGORITHMS:
        out["algorithm"] = raw["algorithm"]
    for k in ("new_per_day", "new_cutoff_days", "round_size"):
        v = raw.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v >= (1 if k == "round_size" else 0):
            out[k] = v
    v = raw.get("minutes_per_question")
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 30:
        out["minutes_per_question"] = v
    out["exam_date"] = exam_date(manifest)
    return out


def exam_date(manifest):
    """"exam_date", or else the "date" of an "exam" object (older manifests); None when neither is a date."""
    ex = manifest.get("exam")
    raw = manifest.get("exam_date") or (ex.get("date") if isinstance(ex, dict) else None)
    try:
        return date.fromisoformat(str(raw or ""))
    except ValueError:
        return None


def validate_settings(manifest):
    """Problems with exam_date / review in a manifest (for `check`)."""
    E = []
    if manifest.get("exam_date") not in (None, "") and exam_date({"exam_date": manifest["exam_date"]}) is None:
        E.append(f"exam_date {manifest.get('exam_date')!r} must be YYYY-MM-DD")
    raw = manifest.get("review")
    if raw is None:
        return E
    if not isinstance(raw, dict):
        return E + ["review must be an object"]
    if "algorithm" in raw and raw["algorithm"] not in ALGORITHMS:
        E.append(f"review.algorithm must be one of {', '.join(ALGORITHMS)}")
    for k in ("new_per_day", "new_cutoff_days", "round_size"):
        v = raw.get(k)
        if k in raw and (not isinstance(v, int) or isinstance(v, bool) or v < (1 if k == "round_size" else 0)):
            E.append(f"review.{k} must be a whole number{' ≥ 1' if k == 'round_size' else ' ≥ 0'}")
    v = raw.get("minutes_per_question")
    if "minutes_per_question" in raw and (not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 < v <= 30):
        E.append("review.minutes_per_question must be a number above 0 and at most 30")
    return E


# ---------- the log ----------

def read_log(path):
    """Valid entries, sorted by date (stable, so same-day entries keep their order), and line problems."""
    entries, problems = [], []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], []
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            e = json.loads(line)
            date.fromisoformat(e["date"])
            if not (isinstance(e.get("area"), str) and isinstance(e.get("concept"), str) and e["concept"].strip()
                    and isinstance(e.get("correct"), bool)):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            problems.append(f"line {i}: not a review entry")
            continue
        entries.append(e)
    entries.sort(key=lambda e: e["date"])
    return entries, problems


def append_log(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps({k: e[k] for k in ("date", "area", "concept", "correct")}, ensure_ascii=False) + "\n")


def write_log(path, entries):
    path.write_text("".join(json.dumps({k: e[k] for k in ("date", "area", "concept", "correct")},
                                       ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")


# ---------- algorithms: state after each review -> days until the next ----------

def leitner(state, correct, elapsed):
    box = min(state.get("box", 1) + 1, len(LEITNER_GAPS)) if correct else 1  # new concepts start in box 1
    return {"box": box}, LEITNER_GAPS[box - 1]


def sm2(state, correct, elapsed):
    q = 4 if correct else 1  # Good / Again
    ef, n, ivl = state.get("ef", 2.5), state.get("n", 0), state.get("ivl", 0)
    if not correct:
        n, ivl = 0, 1
    else:
        ivl = 1 if n == 0 else 6 if n == 1 else max(1, round(ivl * ef))
        n += 1
    ef = max(1.3, ef + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    return {"ef": round(ef, 4), "n": n, "ivl": ivl}, ivl


def fsrs(state, correct, elapsed):
    w = FSRS_W
    g = 3 if correct else 1  # Good / Again

    def d0(grade):
        return w[4] - (grade - 3) * w[5]

    if "s" not in state:
        s, d = w[g - 1], d0(g)
    else:
        s, d = state["s"], state["d"]
        r = (1 + FSRS_FACTOR * max(elapsed, 0) / s) ** FSRS_DECAY
        if correct:
            s = s * (1 + math.exp(w[8]) * (11 - d) * s ** -w[9] * (math.exp(w[10] * (1 - r)) - 1))
        else:
            s = min(s, w[11] * d ** -w[12] * ((s + 1) ** w[13] - 1) * math.exp(w[14] * (1 - r)))
        d = d - w[6] * (g - 3)
        d = w[7] * d0(3) + (1 - w[7]) * d
    d = min(10.0, max(1.0, d))
    s = max(0.1, s)
    return {"s": round(s, 4), "d": round(d, 4)}, max(1, round(s))


STEP = {"leitner": leitner, "sm2": sm2, "fsrs": fsrs}


def replay(entries, algorithm="leitner", exam=None):
    """{key: {"area", "concept", "state", "last", "first", "reviews", "lapses", "due"}} from the log."""
    step = STEP[algorithm]
    out = {}
    for e in entries:
        k = key(e["area"], e["concept"])
        day = date.fromisoformat(e["date"])
        c = out.setdefault(k, {"area": e["area"], "concept": e["concept"], "state": {}, "first": day,
                               "last": None, "reviews": 0, "lapses": 0})
        elapsed = (day - c["last"]).days if c["last"] else 0
        c["state"], gap = step(c["state"], e["correct"], elapsed)
        c["last"], c["reviews"] = day, c["reviews"] + 1
        c["lapses"] += not e["correct"]
        c["right"] = e["correct"]
        c["concept"] = e["concept"]  # the latest spelling
        due = day + timedelta(days=gap)
        if exam and day < exam - timedelta(days=1):
            due = min(due, exam - timedelta(days=1))  # come back once more the day before the exam
        c["due"] = due
    return out


# ---------- what is due ----------

def new_quota(cfg, untested_now, introduced_today, today):
    """How many new concepts today, in total (already introduced ones included)."""
    exam = cfg["exam_date"]
    if exam:
        stop = exam - timedelta(days=cfg["new_cutoff_days"])
        if today >= stop:
            return 0
        remaining = untested_now + introduced_today  # as it stood this morning
        return math.ceil(remaining / (stop - today).days) if remaining else 0
    return cfg["new_per_day"]


def plan(concepts, entries, cfg, today=None):
    """The schedule for today.

    concepts: [{"area", "name", "status", "attempts", "correct", "excluded", "order"}] from the trackers.
    Returns {"due": [...], "new": [...], "later": [...], "new_quota", "new_left", "overdue", "paused"}:
    due is most overdue and weakest first; new is the untested concepts in tracker order, the first new_left
    of them are today's; later is every other tested concept, soonest first."""
    today = today or date.today()
    sched = replay(entries, cfg["algorithm"], cfg["exam_date"])
    first_today = {k for k, c in sched.items() if c["first"] == today}
    due, later, new = [], [], []
    for c in concepts:
        if c.get("excluded"):
            continue
        k = key(c["area"], c["name"])
        s = sched.get(k)
        item = {"area": c["area"], "concept": c["name"], "status": c["status"], "order": c.get("order", 0)}
        if s is None:
            if c["status"] == "untested":
                new.append(item)
                continue
            s = {"due": today, "last": None, "reviews": 0, "lapses": 0}  # tested but not in the log: due now
        item.update(due=s["due"].isoformat(), last=s["last"].isoformat() if s["last"] else None,
                    reviews=s["reviews"], lapses=s["lapses"], overdue=max(0, (today - s["due"]).days))
        rate = c["correct"] / c["attempts"] if c.get("attempts") else 0
        item["_weak"] = (c["status"] != "open", rate)
        (due if s["due"] <= today else later).append(item)
    due.sort(key=lambda i: (-i["overdue"], i["_weak"], i["order"]))
    later.sort(key=lambda i: (i["due"], i["order"]))
    new.sort(key=lambda i: i["order"])
    for i in due + later:
        i.pop("_weak")
    introduced = sum(1 for k in first_today)
    quota = new_quota(cfg, len(new), introduced, today)
    paused = bool(new) and len(due) > 2 * cfg["round_size"]
    left = 0 if paused else max(0, min(len(new), quota - introduced))
    return {"today": today.isoformat(), "algorithm": cfg["algorithm"],
            "exam_date": cfg["exam_date"].isoformat() if cfg["exam_date"] else None,
            "due": due, "new": new, "later": later, "new_quota": quota, "new_introduced": introduced,
            "new_left": left, "overdue": sum(1 for i in due if i["overdue"] > 0), "paused": paused}


# ---------- the days until the exam ----------

def forecast(concepts, entries, cfg, today=None, until=None, runs=200, seed=1):
    """Expected work per day from today on: reviews and new concepts, as plan() would hand them out.

    Each concept's future answers are drawn at its right-rate so far, (correct + 1) / (attempts + 2); untested
    ones use the vault's overall rate. That is run `runs` times with a fixed seed (same numbers on every
    reload) and averaged. Days run to the day before the exam, or 14 days without an exam date (or to until).
    Returns {"days": [{"date", "reviews", "p90_reviews", "new"}], ...}; day 0 matches plan() exactly."""
    import random  # noqa: PLC0415
    today = today or date.today()
    exam = cfg["exam_date"]
    last = until or (exam - timedelta(days=1) if exam and exam > today else today + timedelta(days=13))
    n_days = max(0, (last - today).days) + 1
    base = plan(concepts, entries, cfg, today)
    sched = replay(entries, cfg["algorithm"], exam)
    live = [c for c in concepts if not c.get("excluded")]
    att = sum(c.get("attempts") or 0 for c in live)
    overall = (sum(c.get("correct") or 0 for c in live) + 1) / (att + 2)
    tested, new = [], []
    for c in live:
        k = key(c["area"], c["name"])
        p = (c["correct"] + 1) / (c["attempts"] + 2) if c.get("attempts") else overall
        s = sched.get(k)
        if s is None and c["status"] == "untested":
            new.append(p)
        elif s is None:
            tested.append((p, {}, None, today))
        else:
            tested.append((p, s["state"], s["last"], max(s["due"], today)))
    step, cap = STEP[cfg["algorithm"]], (exam - timedelta(days=1) if exam else None)
    rng = random.Random(seed)
    per_day = [[] for _ in range(n_days)]
    new_per_day = [0.0] * n_days

    def answer(state, p, last_day, day):
        state, gap = step(state, rng.random() < p, (day - last_day).days if last_day else 0)
        due = day + timedelta(days=gap)
        if cap and day < cap:
            due = min(due, cap)
        return state, due

    for _ in range(runs):
        buckets = {}
        for p, state, last_day, due in tested:
            buckets.setdefault(due, []).append((p, state, last_day))
        waiting = list(new)  # tracker order, as plan() introduces them
        for i in range(n_days):
            day = today + timedelta(days=i)
            todo = buckets.pop(day, [])
            if i == 0:
                fresh = base["new_left"]
            elif not waiting:
                fresh = 0
            else:
                fresh = 0 if len(todo) > 2 * cfg["round_size"] else min(len(waiting), new_quota(cfg, len(waiting), 0, day))
            per_day[i].append(len(todo))
            new_per_day[i] += fresh
            for p, state, last_day in todo:
                state, due = answer(state, p, last_day, day)
                buckets.setdefault(due, []).append((p, state, day))
            for p in waiting[:fresh]:
                state, due = answer({}, p, None, day)
                buckets.setdefault(due, []).append((p, state, day))
            del waiting[:fresh]
    days = []
    for i in range(n_days):
        counts = sorted(per_day[i])
        days.append({"date": (today + timedelta(days=i)).isoformat(),
                     "reviews": round(sum(counts) / runs) if runs else 0,
                     "p90_reviews": counts[int(0.9 * (runs - 1))] if runs else 0,
                     "new": round(new_per_day[i] / runs) if runs else 0})
    return {"today": today.isoformat(), "exam_date": exam.isoformat() if exam else None, "days": days,
            "untested": len(new), "runs": runs}
