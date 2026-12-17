"""Import free-form quiz answers from `answers.txt` into the verified bank.

The file is a loose, human-friendly dump of (question, answer) pairs. We
support the mixed formats we've seen in practice:

  - "➖ Question?"  followed by "👉 Answer"
  - "Question?"    followed by "Answer"  (plain pair)
  - "✅ Answer: ..." style
  - Numbered bullets "1. Question?"  followed by "- Answer"

For each parsed (question, answer) we fuzzy-match against the existing
QuizAnswer rows to figure out which lesson the question belongs to, then
upsert a verified row with that (question_text, option_text).

Called from bootstrap_from_files so the bank is kept up-to-date every time
the app starts.
"""
from __future__ import annotations

import re
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

from sqlalchemy import select

from core.config import ROOT_DIR
from core.db import get_session
from core.logger import info, warn
from core.models import QuizAnswer
from services.text_norm import norm_quiz_text

ANSWERS_FILE = ROOT_DIR / "answers.txt"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _strip_prefix(s: str) -> str:
    s = s.strip()
    for p in ("➖", "👉", "✅", "•", "—", "–", "-", ":"):
        while s.startswith(p):
            s = s[len(p):].lstrip()
    m = re.match(r"^\d+[\.\)]\s*(.*)$", s)
    if m:
        s = m.group(1).strip()
    if s.lower().startswith("answer:"):
        s = s[len("answer:"):].strip()
    return s


def _is_question(line: str) -> bool:
    """Heuristic: does this line look like a quiz question?

    We accept:
      * anything ending with "?"
      * lines that start (possibly after a bullet/number) with a classic
        wh/aux-verb word
      * lines containing a fill-in-the-blank marker (3+ underscores / long
        dashes / "____") — IOPn lessons use this for cloze questions
      * lines starting with an IOPn-style stem such as "In ...",
        "According to ...", "The ...", "During ..." when they are on the
        long side (>40 chars) and followed by an answer on the next line.
    """
    s = line.strip()
    if not s:
        return False
    if s.endswith("?"):
        return True
    # fill-in-the-blank markers
    if re.search(r"_{3,}", s) or "____" in s or re.search(r"—{3,}", s):
        return True
    low = s.lower()
    if re.match(
        r"^(➖|-|\d+[\.\)])?\s*"
        r"(what|how|which|why|when|who|does|do|where|name\s)\b",
        low,
    ):
        return True
    # Broader stems commonly seen in IOPn True/False and "complete the
    # sentence" style questions. Kept conservative on purpose — stems like
    # "a/an/the" would misclassify plain answers ("A self-custodial neobank
    # for spending..."), so we only admit stems that answers almost never
    # start with.
    if len(s) >= 40 and re.match(
        r"^(➖|-|\d+[\.\)])?\s*"
        r"(according\b|select\b|choose\b|identify\b|"
        r"true or false|true\/false|t\/f)\b",
        low,
    ):
        return True
    # Numbered statement like "5. The name \"Mosaic\" comes from ..." —
    # if the line has a leading digit+dot+space and is longish, assume it's
    # a question even without a wh-word (common for cloze items).
    if len(s) >= 40 and re.match(r"^\d+[\.\)]\s+\S", s):
        return True
    return False


# Headings that explicitly pin the following Q/A block to a specific lesson.
# Matches things like:
#   "IOPn: Answer 6 Lessons"        -> week1-lesson6
#   "Lesson 6"                      -> week1-lesson6
#   "week1-lesson6"                 -> week1-lesson6
#   "=== week1-lesson6 ==="         -> week1-lesson6
_LESSON_HINT_RE = re.compile(
    r"""
    (?:week\s*\d*\s*[-_]?\s*)?       # optional "week1-"
    (?:lesson|answer)\s*\d*\s*
    (?:lessons?)?\s*[:#\-]?\s*
    (\d{1,2})                         # the lesson number we capture
    (?:\s*lessons?)?                  # optional trailing "Lessons"
    \b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _detect_lesson_hint(line: str) -> str | None:
    """Return 'week1-lessonN' if the line looks like a heading pinning the
    following Q/A block to a specific lesson, else None."""
    s = line.strip()
    if not s or _is_question(s):
        return None
    # Never treat a Q/A answer as a heading
    if len(s) > 80:
        return None
    # Direct form: week1-lesson6
    m = re.search(r"week\s*1\s*[-_]?\s*lesson\s*(\d{1,2})", s, re.IGNORECASE)
    if m:
        return f"week1-lesson{int(m.group(1))}"
    # Indirect forms: "Answer 6 Lessons", "Lesson 6", "IOPn: Answer 6 Lessons"
    m = _LESSON_HINT_RE.search(s)
    if m:
        # Only trust this if the line ALSO contains a lesson/answer/iopn cue —
        # otherwise random "6 months" etc. would hijack pairs.
        low = s.lower()
        if any(cue in low for cue in ("lesson", "answer")):
            return f"week1-lesson{int(m.group(1))}"
    return None


def parse_pairs(text: str,
                *, hint_max_pairs: int = 10) -> list[tuple[str, str, str | None]]:
    """Parse the file into (question, answer, forced_lesson_id) tuples.

    `forced_lesson_id` is None when no heading pinned the pair, otherwise it is
    e.g. 'week1-lesson6' and bypasses fuzzy matching during upsert.

    A heading ("IOPn: Answer 6 Lessons" / "Lesson 6" / "week1-lesson6") pins at
    most `hint_max_pairs` following Q/A blocks. After that the hint is cleared
    so later blocks without their own heading fall back to fuzzy matching.
    """
    pairs: list[tuple[str, str, str | None]] = []
    lines = [ln.rstrip() for ln in text.splitlines()]
    i = 0
    current_hint: str | None = None
    pairs_since_hint = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
            continue

        # heading?
        hint = _detect_lesson_hint(s)
        if hint:
            current_hint = hint
            pairs_since_hint = 0
            i += 1
            continue

        if _is_question(s):
            q = _strip_prefix(s)
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                ans_raw = lines[j].strip()
                if not _is_question(ans_raw):
                    a = _strip_prefix(ans_raw)
                    if q and a:
                        hint_for_this = current_hint
                        pairs.append((q, a, hint_for_this))
                        if current_hint is not None:
                            pairs_since_hint += 1
                            if pairs_since_hint >= hint_max_pairs:
                                current_hint = None
                                pairs_since_hint = 0
                    i = j + 1
                    continue
        i += 1
    return pairs


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _norm(s: str) -> str:
    return norm_quiz_text(s)


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


# ---------------------------------------------------------------------------
# Upsert
# ---------------------------------------------------------------------------

def import_answers_file(path: Path = ANSWERS_FILE,
                        *, min_q_similarity: float = 0.6,
                        min_opt_similarity: float = 0.7) -> dict:
    """Upsert (Q, A) pairs from `path` into the answer bank.

    Returns {pairs_seen, updated, inserted, no_match, by_lesson, file}.
    """
    result: dict = {
        "file": str(path), "pairs_seen": 0, "updated": 0, "inserted": 0,
        "no_match": 0, "by_lesson": {}, "unmatched": [],
    }
    if not path.exists():
        return result

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as ex:
        warn(f"answers.txt read failed: {ex}", source="bootstrap")
        return result

    pairs = parse_pairs(text)
    result["pairs_seen"] = len(pairs)
    if not pairs:
        return result

    with get_session() as s:
        rows = s.execute(select(QuizAnswer)).scalars().all()
        index: dict[str, list[QuizAnswer]] = defaultdict(list)
        for r in rows:
            if r.question_text:
                index[r.lesson_id].append(r)

    by_lesson: dict[str, int] = defaultdict(int)

    with get_session() as s:
        for q_text, a_text, forced_lesson in pairs:
            if not q_text or not a_text:
                continue

            best_lesson: str | None = None
            best_score = 0.0
            best_row: QuizAnswer | None = None

            if forced_lesson:
                # Heading pinned this block to a specific lesson (e.g. "Answer
                # 6 Lessons" -> week1-lesson6). Try to find the same question
                # within that lesson; if not found, still upsert into it.
                for r in index.get(forced_lesson, []):
                    score = _similar(r.question_text, q_text)
                    if score > best_score:
                        best_score = score
                        best_row = r
                best_lesson = forced_lesson
            else:
                for lid, lrows in index.items():
                    for r in lrows:
                        score = _similar(r.question_text, q_text)
                        if score > best_score:
                            best_score = score
                            best_lesson = lid
                            best_row = r

            if not best_lesson:
                result["no_match"] += 1
                result["unmatched"].append(q_text[:100])
                continue

            # When matching was purely fuzzy (no forced hint) require a good
            # score so we don't misplace answers. With a forced lesson we
            # accept any score — we may be seeding a brand-new lesson that
            # has never appeared in a HAR.
            if not forced_lesson and best_score < min_q_similarity:
                result["no_match"] += 1
                result["unmatched"].append(q_text[:100])
                continue

            # find the option row inside that lesson whose text matches
            if best_row:
                candidates = [
                    r for r in index[best_lesson]
                    if _norm(r.question_text) == _norm(best_row.question_text)
                ]
            else:
                candidates = []
            best_opt = 0.0
            match_row: QuizAnswer | None = None
            for cand in candidates:
                sc = _similar(cand.option_text, a_text)
                if sc > best_opt:
                    best_opt = sc
                    match_row = cand

            if match_row and best_opt >= min_opt_similarity:
                live = s.get(QuizAnswer, match_row.id)
                if live and (not live.is_verified or _norm(live.option_text) != _norm(a_text)):
                    live.option_text = a_text
                    live.is_verified = True
                    result["updated"] += 1
                    by_lesson[best_lesson] += 1
            else:
                # Seed a new verified row. Synthesise a stable question_id
                # when there isn't one (so duplicate re-imports remain idempotent).
                qid = (best_row.question_id if best_row
                       else f"manual-{abs(hash(_norm(q_text))) % (10**10)}")
                s.add(QuizAnswer(
                    lesson_id=best_lesson,
                    question_id=qid,
                    option_id="manual",
                    question_text=best_row.question_text if best_row else q_text,
                    option_text=a_text,
                    is_verified=True,
                ))
                result["inserted"] += 1
                by_lesson[best_lesson] += 1

    result["by_lesson"] = dict(by_lesson)
    if result["updated"] or result["inserted"]:
        info(
            f"answers.txt: +{result['inserted']} new, {result['updated']} updated "
            f"across {len(by_lesson)} lesson(s)",
            source="bootstrap",
        )
    return result
