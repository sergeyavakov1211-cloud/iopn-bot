"""Learn-to-Earn quiz flow for learn.iopn.tech.

Full sequence per lesson (reconstructed from HAR):
  1. Auth (JWT cached)
  2. POST /api/lessons/{lessonId}/start   -> { frontendToken }
  3. wait human-like 60-180s (emulate reading)
  4. GET  /api/quiz/{lessonId}            -> { questions: [...] }  (IDs are randomised per request)
  5. match each live question by TEXT against the verified answer bank
     (services.har_service.get_answer_bank) and map option text -> option id
  6. POST /api/quiz/submit { answers, lessonId, frontendToken }
     -> { passed, completionProof, ... }
  7. on-chain claimQuizReward() via services.onchain_service -> tx_hash
  8. POST /api/quiz/{lessonId}/confirm-claim { txHash }
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from core.config import LEARN_BASE, LESSON_READ_DELAY, settings
from core.logger import debug, error, info, warn
from services.har_service import get_answer_bank
from services.onchain_service import claim_quiz_onchain

from .auth import ensure_auth_token
from .base import (
    RunContext, build_session, get_json, human_delay, post_json, with_retries,
)


def _norm(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip().lower())
    # strip common trailing punctuation so that questions match whether or not
    # the live API returns them with "?" appended.
    return s.rstrip(" ?.!:;,\"'")


def _resolve_answers(live_quiz: dict, bank: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Build {question_id: option_id} using the text-keyed bank.

    Returns (answers, missing_question_texts).
    """
    answers: dict[str, str] = {}
    missing: list[str] = []
    for q in live_quiz.get("questions", []) or []:
        qid = q.get("id"); qtext = q.get("question", "")
        key = _norm(qtext)
        correct_text = bank.get(key)
        if not correct_text:
            missing.append(qtext)
            # graceful fallback: pick first option to avoid submit rejection
            opts = q.get("options") or []
            if opts:
                answers[qid] = opts[0].get("id", "")
            continue
        # find the option whose text matches correct_text
        correct_norm = _norm(correct_text)
        chosen_oid = None
        for opt in q.get("options", []) or []:
            if _norm(opt.get("text", "")) == correct_norm:
                chosen_oid = opt.get("id"); break
        if not chosen_oid:
            # fuzzy: contains either direction, short length diff
            for opt in q.get("options", []) or []:
                on = _norm(opt.get("text", ""))
                if on and (on in correct_norm or correct_norm in on) and abs(len(on) - len(correct_norm)) < 20:
                    chosen_oid = opt.get("id"); break
        if chosen_oid:
            answers[qid] = chosen_oid
        else:
            missing.append(qtext)
            opts = q.get("options") or []
            if opts:
                answers[qid] = opts[0].get("id", "")
    return answers, missing


async def run_quiz(ctx: RunContext, lesson_id: str, *, read_delay: tuple[int, int] | None = None) -> dict:
    """Execute full quiz pipeline for a single lesson."""
    addr = ctx.wallet.address
    # Prefer user-configured read delay (Settings tab) over the hard-coded
    # default. Users who want faster runs can drop this to (5, 15).
    if read_delay is None:
        lo = max(0, int(getattr(settings, "lesson_read_delay_min", 0) or 0))
        hi = max(lo, int(getattr(settings, "lesson_read_delay_max", 0) or 0))
        read_delay = (lo, hi) if hi > 0 else LESSON_READ_DELAY
    bank = get_answer_bank(lesson_id)
    if not bank:
        return {"skipped": True, "reason": f"no answer bank for {lesson_id}"}

    # --- per-step referers reproduced exactly as in the real HAR ---
    lesson_referer = f"{LEARN_BASE}/lesson/{lesson_id}"
    quiz_referer   = f"{LEARN_BASE}/quiz/{lesson_id}"

    async with build_session(ctx, referer=lesson_referer) as session:
        jwt = await ensure_auth_token(session, ctx)

        def hdrs_start() -> dict:
            return {
                "Authorization": f"Bearer {jwt}",
                "Referer": lesson_referer,
            }

        def hdrs_quiz(frontend_token: str) -> dict:
            # GET /api/quiz/{id}, POST /api/quiz/submit and /confirm-claim
            # all require the frontendToken as x-frontend-token header.
            return {
                "Authorization": f"Bearer {jwt}",
                "Referer": quiz_referer,
                "x-frontend-token": frontend_token,
            }

        # 1. start lesson
        try:
            start = await with_retries(
                lambda: post_json(session, ctx,
                                  f"{LEARN_BASE}/api/lessons/{lesson_id}/start",
                                  {}, headers=hdrs_start()),
                source="quiz", wallet=addr,
            )
        except Exception as ex:
            # Backend returns 404 "Lesson not found" for lessons this account
            # hasn't unlocked yet (e.g. week1-lesson6 before week1-lesson5 is
            # fully completed). Skip cleanly instead of marking as failure.
            msg = str(ex)
            if "404" in msg and "Lesson not found" in msg:
                info(f"{lesson_id}: not unlocked for this account yet — skipping",
                     source="quiz", wallet=addr)
                return {"skipped": True, "reason": "lesson locked/unavailable",
                        "lesson_id": lesson_id}
            raise
        frontend_token = start.get("frontendToken")
        if not frontend_token:
            raise RuntimeError(f"no frontendToken from start: {start}")

        # 2. IMPORTANT: fetch the quiz IMMEDIATELY after start, just like the
        # real browser does (2-6s in the HAR: 10:30:21 -> 10:30:26).
        # frontendToken is short-lived — if we wait too long here the backend
        # invalidates the session and responds 403 "Please view the lesson first".
        await human_delay(2, 6)

        # 3. fetch live quiz — MUST carry x-frontend-token from the start call,
        # otherwise backend returns 403 "Invalid session. Please view the lesson first."
        live = await with_retries(
            lambda: get_json(session, ctx, f"{LEARN_BASE}/api/quiz/{lesson_id}",
                             headers=hdrs_quiz(frontend_token)),
            source="quiz", wallet=addr,
        )
        if not isinstance(live, dict) or not live.get("questions"):
            raise RuntimeError(f"quiz payload invalid: {live}")

        answers, missing = _resolve_answers(live, bank)
        if missing:
            warn(f"{lesson_id}: {len(missing)} question(s) not in bank — using fallback picks",
                 source="quiz", wallet=addr)
            # Log each missing question so we can feed them back into the bank.
            # Writing to logs/unanswered_questions.txt makes it trivial to
            # extend the answer file later.
            try:
                from core.config import ROOT_DIR
                log_path = ROOT_DIR / "logs" / "unanswered_questions.txt"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as f:
                    for qt in missing:
                        f.write(f"[{lesson_id}] {qt}\n")
            except Exception:
                pass
            # Also dump them as debug lines so you can see them live in the
            # Logs tab without opening a file.
            for qt in missing:
                debug(f"{lesson_id}: missing Q -> {qt[:140]}",
                      source="quiz", wallet=addr)

        # 4. NOW do the long "reading" pause — between fetching the quiz
        # (which in the UI means "I'm looking at the questions") and
        # actually submitting. This is where humans spend time.
        await human_delay(*read_delay)

        # 5. submit
        submit = await with_retries(
            lambda: post_json(session, ctx, f"{LEARN_BASE}/api/quiz/submit", {
                "answers": answers,
                "lessonId": lesson_id,
                "frontendToken": frontend_token,
            }, headers=hdrs_quiz(frontend_token)),
            source="quiz", wallet=addr, retries=2,
        )
        passed = bool(submit.get("passed"))
        score = submit.get("score"); total = submit.get("totalQuestions")
        percentage = submit.get("percentage")
        info(f"{lesson_id}: submit -> {score}/{total} ({percentage}%) passed={passed}",
             source="quiz", wallet=addr)

        if not passed:
            return {
                "lesson_id": lesson_id, "passed": False, "score": score,
                "total": total, "percentage": percentage,
                "reason": submit.get("message", "quiz failed"),
            }

        proof = submit.get("completionProof") or {}
        proof.setdefault("lessonId", lesson_id)
        proof.setdefault("score", score)
        proof.setdefault("totalQuestions", total)
        proof.setdefault("percentage", percentage)
        proof.setdefault("passed", passed)

        # --- humanisation: pause between "I just passed the quiz" and sending
        # the on-chain claim tx. Real users don't click Claim instantly. ---
        jmin = max(0, settings.claim_jitter_min)
        jmax = max(jmin, settings.claim_jitter_max)
        if jmax > 0:
            await human_delay(jmin, jmax)

        # 6. on-chain claim (runs sync web3 call in a thread)
        loop = asyncio.get_event_loop()
        claim = await loop.run_in_executor(None, claim_quiz_onchain, ctx.wallet.id, proof)

        if claim.status != 1:
            error(f"{lesson_id}: on-chain claim failed: status={claim.status} err={claim.error}",
                  source="quiz", wallet=addr)
            return {
                "lesson_id": lesson_id, "passed": True, "tx_hash": claim.tx_hash,
                "reward": proof.get("rewardAmount", "0"), "on_chain_status": claim.status,
                "error": claim.error or f"status={claim.status}",
            }

        # 7. confirm-claim off-chain. If the backend already indexed the
        # on-chain tx (happens when confirm-claim is called twice or the
        # indexer beat us), it returns 400 "Reward already claimed" — treat
        # that as success, not an error to retry.
        try:
            confirm = await with_retries(
                lambda: post_json(
                    session, ctx,
                    f"{LEARN_BASE}/api/quiz/{lesson_id}/confirm-claim",
                    {"txHash": claim.tx_hash},
                    headers=hdrs_quiz(frontend_token),
                ),
                source="quiz", wallet=addr, retries=4, base_delay=3.0,
            )
        except Exception as ex:
            msg = str(ex)
            if " 400:" in msg and "already claimed" in msg.lower():
                info(f"{lesson_id}: reward already recorded on backend — ok",
                     source="quiz", wallet=addr)
                confirm = {"opnEarned": proof.get("rewardAmount", "0"),
                           "alreadyClaimed": True}
            else:
                confirm = {"error": msg}

        opn_earned = confirm.get("opnEarned") or proof.get("rewardAmount", "0")
        info(f"{lesson_id}: confirmed, earned {opn_earned} wei",
             source="quiz", wallet=addr)
        return {
            "lesson_id": lesson_id, "passed": True, "tx_hash": claim.tx_hash,
            "reward": str(opn_earned), "gas_used": claim.gas_used,
            "score": score, "total": total, "percentage": percentage,
            "confirm": confirm,
        }
