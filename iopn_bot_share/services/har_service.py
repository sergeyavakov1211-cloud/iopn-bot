"""HAR import service.

Reads one or more HAR files and extracts:
 1. Endpoint catalog (method + sample req/resp) -> table `endpoints`
 2. Quiz answer bank (lessonId + question_id -> option_id)
    with question/option texts pulled from `GET /api/quiz/{lessonId}`
 3. List of recognised IOPN testnet activities for the Tasks tab.

Heuristics used on /api/quiz/submit:
  * perfect score  (percentage == 100) -> every answer verified
  * non-perfect pass -> answers stored as candidates (is_verified=False)
    unless a perfect submission for the same lessonId already provided them.
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import delete

from core.db import get_session
from core.models import Endpoint, QuizAnswer


# ----------------------------------------------------------------------------
# Filters (same as _analysis/analyze_har.py but kept self-contained here)
# ----------------------------------------------------------------------------

_SKIP_EXT = (".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".ico",
             ".woff", ".woff2", ".ttf", ".map", ".gif", ".mp4", ".wasm", ".html")
_SKIP_HOSTS = (
    "google", "gstatic", "googletagmanager", "doubleclick", "facebook",
    "cloudflareinsights", "sentry", "hotjar", "intercom", "segment",
    "mixpanel", "amplitude", "fullstory", "datadoghq", "newrelic",
    "bugsnag", "rollbar", "logrocket", "clarity.ms", "analytics",
    "recaptcha", "cdn.jsdelivr", "unpkg", "fonts.", "tawk.to",
    "vercel-insights", "vercel-analytics", "vitals.vercel",
    "api.web3modal.org", "rpc.walletconnect.org",
)

QUIZ_RE = re.compile(r"/api/quiz/(week\d+-lesson\d+)$")


def _is_iopn(url: str) -> bool:
    try:
        u = urlparse(url)
    except Exception:
        return False
    host = (u.hostname or "").lower()
    path = (u.path or "").lower()
    if any(path.endswith(ext) for ext in _SKIP_EXT):
        return False
    if any(s in host for s in _SKIP_HOSTS):
        return False
    if "iopn" in host:
        return True
    return False


def _classify(path: str, method: str) -> str:
    p = path.lower()
    if "/api/faucet/" in p:
        return "faucet"
    if "/api/auth/" in p:
        return "auth"
    if "/api/verify-token" in p:
        return "auth"
    if "/api/quiz/submit" in p:
        return "quiz_submit"
    if QUIZ_RE.search(p) and method.upper() == "GET":
        return "quiz_questions"
    if "/api/quiz/" in p and "confirm-claim" in p:
        return "quiz_confirm"
    if "/api/lessons/" in p and p.endswith("/start"):
        return "lesson_start"
    if "/api/lesson/" in p and p.endswith("/content"):
        return "lesson_content"
    if p == "/api/lessons":
        return "lessons_list"
    if "/api/achievements" in p and p.endswith("/claim"):
        return "achievement_claim"
    if "/api/achievements" in p and p.endswith("/confirm-claim"):
        return "achievement_confirm"
    if p == "/api/achievements":
        return "achievements_list"
    if "/api/user/" in p:
        return "user"
    if p == "/api/config":
        return "config"
    if p == "/api/leaderboard":
        return "leaderboard"
    return "other"


def _safe_json(text: str) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        return None


# ----------------------------------------------------------------------------
# Data structures for import
# ----------------------------------------------------------------------------

@dataclass
class ImportReport:
    files: list[str] = field(default_factory=list)
    endpoints: int = 0
    quiz_lessons: dict[str, int] = field(default_factory=dict)
    verified_answers: int = 0
    candidate_answers: int = 0
    errors: list[str] = field(default_factory=list)

    def as_summary(self) -> str:
        lines = [
            f"Files processed: {len(self.files)}",
            f"Endpoints imported: {self.endpoints}",
            f"Quiz lessons with answers: {len(self.quiz_lessons)}",
            f"Verified answers (perfect score): {self.verified_answers}",
            f"Candidate answers (non-perfect):  {self.candidate_answers}",
        ]
        if self.quiz_lessons:
            lines.append("")
            lines.append("Lessons:")
            for lid, n in sorted(self.quiz_lessons.items()):
                lines.append(f"  - {lid}: {n} answers")
        if self.errors:
            lines.append("")
            lines.append("Errors:")
            lines.extend(f"  - {e}" for e in self.errors)
        return "\n".join(lines)


# ----------------------------------------------------------------------------
# Main importer
# ----------------------------------------------------------------------------

def import_har_files(paths: list[str], *, replace: bool = True) -> ImportReport:
    """Parse HAR files and persist endpoints + quiz answers.

    Args:
        paths: absolute paths to .har files.
        replace: if True, wipes existing endpoints/quiz_answers before import.
    """
    report = ImportReport()

    # Endpoint dedup key: host|method|path
    endpoints: dict[tuple[str, str, str], dict] = {}
    # {lessonId: {qid: {"option_id": ..., "verified": bool}}}
    answers: dict[str, dict[str, dict]] = defaultdict(dict)
    # {lessonId: {qid: {"q_text": ..., "options": {oid: text, ...}}}}
    quiz_meta: dict[str, dict[str, dict]] = defaultdict(dict)

    for har_path in paths:
        try:
            report.files.append(har_path)
            if not os.path.exists(har_path):
                report.errors.append(f"missing: {har_path}")
                continue
            with open(har_path, "r", encoding="utf-8", errors="replace") as f:
                har = json.load(f)
            entries = har.get("log", {}).get("entries", [])
        except Exception as ex:
            report.errors.append(f"{har_path}: {ex}")
            continue

        for e in entries:
            req = e.get("request", {}) or {}
            resp = e.get("response", {}) or {}
            url = req.get("url", "")
            if not _is_iopn(url):
                continue

            u = urlparse(url)
            method = (req.get("method") or "GET").upper()
            host = u.hostname or ""
            path = u.path or "/"
            cat = _classify(path, method)

            # ---- endpoint catalog ----
            key = (host, method, path)
            req_body = ((req.get("postData") or {}).get("text") or "")[:2000]
            resp_body = ((resp.get("content") or {}).get("text") or "")[:2000]
            if key not in endpoints:
                hdrs = {h["name"]: h["value"] for h in req.get("headers", [])
                        if h.get("name", "").lower() in (
                            "content-type", "accept", "origin", "referer",
                            "user-agent", "authorization",
                        )}
                endpoints[key] = {
                    "host": host,
                    "method": method,
                    "path": path,
                    "category": cat,
                    "sample_headers": hdrs,
                    "sample_body": req_body,
                    "sample_response": resp_body,
                }

            # ---- quiz_questions (GET /api/quiz/week1-lessonN) ----
            m = QUIZ_RE.search(path)
            if cat == "quiz_questions" and m:
                lesson_id = m.group(1)
                data = _safe_json(((resp.get("content") or {}).get("text") or ""))
                if isinstance(data, dict):
                    for q in data.get("questions", []) or []:
                        qid = q.get("id")
                        if not qid:
                            continue
                        slot = quiz_meta[lesson_id].setdefault(
                            qid, {"q_text": q.get("question", ""), "options": {}}
                        )
                        slot["q_text"] = q.get("question", "") or slot["q_text"]
                        for opt in q.get("options", []) or []:
                            oid = opt.get("id")
                            if oid:
                                slot["options"][oid] = opt.get("text", "")

            # ---- quiz_submit (POST /api/quiz/submit) ----
            if cat == "quiz_submit" and method == "POST":
                req_data = _safe_json(req_body)
                resp_data = _safe_json(resp_body)
                if (
                    isinstance(req_data, dict)
                    and isinstance(resp_data, dict)
                    and req_data.get("answers")
                    and resp_data.get("passed") is True
                ):
                    lesson_id = req_data.get("lessonId") or resp_data.get(
                        "completionProof", {}
                    ).get("lessonId")
                    if not lesson_id:
                        continue
                    is_perfect = resp_data.get("percentage") == 100 or (
                        resp_data.get("score") == resp_data.get("totalQuestions")
                    )
                    for qid, oid in (req_data.get("answers") or {}).items():
                        if not qid or not oid:
                            continue
                        existing = answers[lesson_id].get(qid)
                        # upgrade to verified, or keep first candidate
                        if not existing:
                            answers[lesson_id][qid] = {
                                "option_id": oid, "verified": is_perfect,
                            }
                        elif is_perfect and not existing["verified"]:
                            answers[lesson_id][qid] = {
                                "option_id": oid, "verified": True,
                            }
                        # perfect+perfect mismatch is extremely unlikely; trust first

    # --------------------- persist to DB ---------------------
    with get_session() as s:
        if replace:
            s.execute(delete(QuizAnswer))
            s.execute(delete(Endpoint))

        for info in endpoints.values():
            s.add(Endpoint(**info))
        report.endpoints = len(endpoints)

        for lesson_id, qmap in answers.items():
            report.quiz_lessons[lesson_id] = len(qmap)
            for qid, rec in qmap.items():
                meta = quiz_meta.get(lesson_id, {}).get(qid, {})
                q_text = meta.get("q_text", "")
                opt_text = (meta.get("options") or {}).get(rec["option_id"], "")
                if rec["verified"]:
                    report.verified_answers += 1
                else:
                    report.candidate_answers += 1
                s.add(QuizAnswer(
                    lesson_id=lesson_id,
                    question_id=qid,
                    option_id=rec["option_id"],
                    question_text=q_text,
                    option_text=opt_text,
                    is_verified=rec["verified"],
                ))

    return report


# ----------------------------------------------------------------------------
# Summary readers (used by Tasks tab)
# ----------------------------------------------------------------------------

def add_manual_answers(lesson_id: str, answer_texts: list[str],
                       har_files: list[str] | None = None) -> dict:
    """Upgrade/insert verified answers for a lesson using plain-text answer strings.

    Workflow:
      1. If `har_files` provided, rebuild a per-lesson question/option catalog from them
         (handy when the answer isn't yet in the DB because submit skipped it).
      2. For each answer text, find the matching (question_id, option_id) by fuzzy match
         of option_text against the provided string.
      3. Upsert into quiz_answers with is_verified=True.

    Returns dict {matched: [...], unmatched: [...]}.
    """
    import re as _re
    catalog: dict[str, dict] = {}  # option_id -> {qid, q_text, o_text}

    if har_files:
        for hp in har_files:
            try:
                with open(hp, "r", encoding="utf-8", errors="replace") as f:
                    har = json.load(f)
            except Exception:
                continue
            for e in har.get("log", {}).get("entries", []) or []:
                req = e.get("request", {}) or {}
                resp = e.get("response", {}) or {}
                url = req.get("url", "")
                if f"/api/quiz/{lesson_id}" not in url or req.get("method") != "GET":
                    continue
                data = _safe_json(((resp.get("content") or {}).get("text") or ""))
                if not isinstance(data, dict):
                    continue
                for q in data.get("questions", []) or []:
                    qid = q.get("id"); qtext = q.get("question", "")
                    for opt in q.get("options", []) or []:
                        oid = opt.get("id")
                        if oid:
                            catalog[oid] = {
                                "qid": qid, "q_text": qtext,
                                "o_text": opt.get("text", ""),
                            }

    def _norm(s: str) -> str:
        return _re.sub(r"\s+", " ", (s or "").strip().lower()).replace("\u00a0", " ")

    result = {"matched": [], "unmatched": []}
    with get_session() as s:
        existing = {
            r.question_id: r for r in s.execute(
                __import__("sqlalchemy").select(QuizAnswer).where(QuizAnswer.lesson_id == lesson_id)
            ).scalars()
        }

        for ans_text in answer_texts:
            n = _norm(ans_text)
            target_qid = None
            target_oid = None
            target_qtext = ""
            target_otext = ""

            # Prefer catalog (full option list) — exact then fuzzy
            for oid, meta in catalog.items():
                if _norm(meta["o_text"]) == n:
                    target_oid = oid; target_qid = meta["qid"]
                    target_qtext = meta["q_text"]; target_otext = meta["o_text"]
                    break
            if not target_oid:
                for oid, meta in catalog.items():
                    on = _norm(meta["o_text"])
                    if on and (on in n or n in on) and abs(len(on) - len(n)) < 20:
                        target_oid = oid; target_qid = meta["qid"]
                        target_qtext = meta["q_text"]; target_otext = meta["o_text"]
                        break

            # Fallback: search existing DB rows by option_text
            if not target_oid:
                for r in existing.values():
                    if _norm(r.option_text) == n:
                        target_oid = r.option_id; target_qid = r.question_id
                        target_qtext = r.question_text; target_otext = r.option_text
                        break

            if not target_oid:
                result["unmatched"].append(ans_text)
                continue

            # Upsert
            row = existing.get(target_qid)
            if row:
                row.option_id = target_oid
                row.option_text = target_otext or row.option_text
                row.question_text = target_qtext or row.question_text
                row.is_verified = True
            else:
                new_row = QuizAnswer(
                    lesson_id=lesson_id,
                    question_id=target_qid,
                    option_id=target_oid,
                    question_text=target_qtext,
                    option_text=target_otext,
                    is_verified=True,
                )
                s.add(new_row)
                existing[target_qid] = new_row
            result["matched"].append({
                "text": ans_text, "qid": target_qid, "oid": target_oid,
                "q": target_qtext, "o": target_otext,
            })

    # cleanup: drop candidate rows if a verified one with the same (q_text, o_text) exists
    _dedup_candidates(lesson_id)
    return result


def _dedup_candidates(lesson_id: str) -> int:
    """Remove candidate (is_verified=False) rows whose (q_text, o_text) already
    has a verified twin in the same lesson. Returns number of rows deleted."""
    from sqlalchemy import select as _sel
    deleted = 0
    with get_session() as s:
        rows = s.execute(_sel(QuizAnswer).where(QuizAnswer.lesson_id == lesson_id)).scalars().all()
        verified_pairs = {(r.question_text.strip().lower(), r.option_text.strip().lower())
                          for r in rows if r.is_verified and r.question_text and r.option_text}
        verified_questions = {r.question_text.strip().lower()
                              for r in rows if r.is_verified and r.question_text}
        for r in rows:
            if r.is_verified:
                continue
            qn = (r.question_text or "").strip().lower()
            on = (r.option_text or "").strip().lower()
            # dedupe exact duplicate (q+o) OR obsolete wrong answer for a verified question
            if (qn, on) in verified_pairs and qn and on:
                s.delete(r); deleted += 1
            elif qn in verified_questions:
                s.delete(r); deleted += 1
    return deleted


def get_answer_bank(lesson_id: str) -> dict[str, str]:
    """Return {normalized_question_text: correct_option_text} for runtime use.

    The runner fetches live quiz, then for each question looks up this dict
    by normalized question text and matches live options by option text.
    Only verified answers are returned.
    """
    import re as _re
    from sqlalchemy import select as _sel
    bank: dict[str, str] = {}
    with get_session() as s:
        rows = s.execute(
            _sel(QuizAnswer).where(
                QuizAnswer.lesson_id == lesson_id,
                QuizAnswer.is_verified == True,  # noqa: E712
            )
        ).scalars().all()
    for r in rows:
        key = _re.sub(r"\s+", " ", (r.question_text or "").strip().lower())
        # strip the same trailing punctuation that learn_quiz._norm strips,
        # otherwise bank keys like "what is opn chain?" never match live
        # questions normalised to "what is opn chain".
        key = key.rstrip(" ?.!:;,\"'")
        if key and r.option_text:
            bank[key] = r.option_text.strip()
    return bank


def list_activities() -> list[dict]:
    """Return high-level IOPN activities recognised in the endpoint catalog."""
    from sqlalchemy import select, func
    activities: list[dict] = []
    with get_session() as s:
        # faucet
        n_faucet = s.scalar(select(func.count(Endpoint.id)).where(
            Endpoint.category == "faucet")) or 0
        if n_faucet:
            activities.append({
                "key": "faucet_claim",
                "title": "Faucet claim",
                "description": "GET captcha → solve via 2captcha/anticaptcha → POST /api/faucet/claim → 2 OPN.",
                "endpoints": n_faucet,
                "reward": "2 OPN",
            })
        # auth
        n_auth = s.scalar(select(func.count(Endpoint.id)).where(
            Endpoint.category == "auth")) or 0
        if n_auth:
            activities.append({
                "key": "learn_auth",
                "title": "Learn — SIWE authentication",
                "description": "POST /api/auth/nonce → personal_sign → POST /api/auth/verify → JWT token.",
                "endpoints": n_auth,
                "reward": "JWT",
            })
        # quizzes (one entry per lessonId that has answers)
        lessons = s.execute(
            select(QuizAnswer.lesson_id, func.count(QuizAnswer.id),
                   func.sum(func.cast(QuizAnswer.is_verified, __import__('sqlalchemy').Integer)))
            .group_by(QuizAnswer.lesson_id)
        ).all()
        for lid, total, verified in sorted(lessons):
            activities.append({
                "key": f"quiz:{lid}",
                "title": f"Quiz — {lid}",
                "description": f"Start lesson → submit {total} answers ({verified or 0} verified) → on-chain claim.",
                "endpoints": 3,  # start + submit + confirm
                "reward": "10-15 OPN",
            })
        # achievements
        n_ach = s.scalar(select(func.count(Endpoint.id)).where(
            Endpoint.category.in_(["achievement_claim", "achievement_confirm", "achievements_list"])
        )) or 0
        if n_ach:
            activities.append({
                "key": "achievements",
                "title": "Achievements",
                "description": "List achievements → claim eligible → confirm on-chain.",
                "endpoints": n_ach,
                "reward": "5+ OPN",
            })
    return activities
