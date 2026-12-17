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
import random
import re
import time
from functools import partial
from typing import Any

from core.config import LEARN_BASE, LESSON_READ_DELAY, settings

# Backend rejects submissions that happen too soon after GET /api/quiz/*
# with 429 "Please take more time to read the questions before submitting."
# Empirical threshold observed in the wild is ~30s; we floor to 45s for a
# comfortable margin regardless of what the user dials in as lesson_read_delay.
LEARN_READ_MIN_FLOOR = 45
from core.logger import debug, error, info, warn
from services.answers_txt_service import ANSWERS_FILE, parse_pairs
from services.har_service import get_answer_bank
from services.onchain_service import claim_quiz_onchain
from services.text_norm import norm_quiz_text

from .auth import ensure_auth_token
from .base import (
    RunContext, build_session, get_json, get_proxy_url, human_delay,
    persist_cookies, post_json, with_retries,
)
from .warmup import warmup_learn


def _norm(s: str) -> str:
    return norm_quiz_text(s)


def _augment_bank_from_answers_txt(
    lesson_id: str,
    live_quiz: dict,
    bank: dict[str, str],
) -> dict[str, str]:
    """Fill in missing entries of `bank` using `answers.txt`.

    Two passes are run:

    1. **Pair match** — for each live question still missing, pick the
       best-matching (Q, A) pair anywhere in answers.txt. Works when the
       user pasted proper Q+A blocks. We deliberately ignore the
       `forced_lesson_id` because IOPn renumbers lessons in the UI.
    2. **Naked-answer match** — for each question still missing after pass
       1, compare every live OPTION against every non-empty line in
       answers.txt. If exactly one option has a strong similarity to some
       line, we treat that line as the answer. This handles files where the
       user only listed the right answers (no question text), e.g. lesson1
       / lesson3 in the typical answers.txt template.
    """
    try:
        if not ANSWERS_FILE.exists():
            return bank
        text = ANSWERS_FILE.read_text(encoding="utf-8", errors="replace")
        pairs = parse_pairs(text)  # list[(q, a, forced_lesson_id|None)]
    except Exception as ex:
        debug(f"answers.txt re-parse failed: {ex}", source="quiz")
        return bank

    from difflib import SequenceMatcher

    def _sim(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio()

    # --- pass 1: Q/A pair fuzzy match ---
    norm_pairs: list[tuple[str, str]] = []
    lesson_pairs: list[tuple[str, str]] = []
    for q_txt, a_txt, hint in pairs:
        qn = _norm(q_txt)
        if qn and a_txt:
            norm_pairs.append((qn, a_txt))
            if hint == lesson_id:
                lesson_pairs.append((qn, a_txt))

    # Prefer pairs pinned to this lesson's heading in answers.txt so a
    # near-duplicate question from another lesson can't steal the answer.
    search_pairs = lesson_pairs or norm_pairs

    filled = 0
    if search_pairs:
        for q in live_quiz.get("questions", []) or []:
            qtext = q.get("question", "")
            nk = _norm(qtext)
            if not nk or nk in bank:
                continue
            best_ans: str | None = None
            best_score = 0.0
            for qn, a_txt in search_pairs:
                s = _sim(nk, qn)
                if s > best_score:
                    best_score = s
                    best_ans = a_txt
            if best_ans and best_score >= 0.6:
                bank[nk] = best_ans
                filled += 1

    # --- pass 2: naked-answer fallback (match option text to raw lines) ---
    # Build a list of candidate answer lines. We strip bullet prefixes /
    # leading periods (".A self-custodial..."), trim surrounding quotes and
    # trailing punctuation so comparisons aren't thrown off by user
    # formatting. We keep the ORIGINAL text for insertion into the bank —
    # because _resolve_answers also normalises before comparing, the bank
    # just needs text that matches the live option closely enough.
    raw_lines: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        # strip a leading ".", "-", bullet-ish chars
        while s and s[0] in ".-•—–➖👉✅:":
            s = s[1:].lstrip()
        s = s.strip()
        if len(s) < 2:
            continue
        raw_lines.append(s)
    # pre-normalise once
    norm_lines = [(ln, _norm(ln)) for ln in raw_lines]

    naked_filled = 0
    for q in live_quiz.get("questions", []) or []:
        qtext = q.get("question", "")
        nk = _norm(qtext)
        if not nk or nk in bank:
            continue
        options = q.get("options") or []
        if not options:
            continue
        # Score each live option against the best matching line in
        # answers.txt. Exact normalised equality always wins; otherwise we
        # require a strong similarity (>=0.88) so we don't glue a random
        # sentence onto an option.
        best_opt_text: str | None = None
        best_opt_score = 0.0
        second_best_score = 0.0
        for opt in options:
            on = _norm(opt.get("text", ""))
            if not on:
                continue
            s_best = 0.0
            for _ln, nln in norm_lines:
                if not nln:
                    continue
                if on == nln:
                    s = 1.0
                else:
                    s = _sim(on, nln)
                if s > s_best:
                    s_best = s
                if s_best >= 1.0:
                    break
            if s_best > best_opt_score:
                second_best_score = best_opt_score
                best_opt_score = s_best
                best_opt_text = opt.get("text", "")
            elif s_best > second_best_score:
                second_best_score = s_best
        # require a clear winner: >=0.88 absolute AND a margin over the
        # runner-up. If two options both match lines in answers.txt, we
        # can't decide and leave it for the fallback picker.
        if (
            best_opt_text
            and best_opt_score >= 0.88
            and (best_opt_score - second_best_score) >= 0.08
        ):
            bank[nk] = best_opt_text
            naked_filled += 1

    total_filled = filled + naked_filled
    if total_filled:
        parts = []
        if filled:
            parts.append(f"{filled} via Q/A pairs")
        if naked_filled:
            parts.append(f"{naked_filled} via naked-answer match")
        debug(
            f"{lesson_id}: augmented bank with {total_filled} answer(s) "
            f"from answers.txt ({', '.join(parts)})",
            source="quiz",
        )
    return bank


def _resolve_answers(live_quiz: dict, bank: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Build {question_id: option_id} using the text-keyed bank.

    Returns (answers, missing_question_texts).

    Matching order per question:
      1. exact normalised match against `correct_text`
      2. alphanumeric-only equality — handles punctuation flips like
         "%50" vs "50%", "10,000 TPS" vs "10000 tps"
      3. "contains-either-direction" short-length-diff match
      4. SequenceMatcher similarity — the option whose text most closely
         resembles the expected answer wins, provided the winning score is
         >= 0.7 AND beats the runner-up by at least 0.1.
    """
    import re as _re
    from difflib import SequenceMatcher

    def _sim(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio()

    def _alnum(s: str) -> str:
        # Strip everything that isn't a letter or a digit, lowercase. Catches
        # punctuation flips and stray symbols.
        return _re.sub(r"[^a-z0-9]+", "", (s or "").lower())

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

        correct_norm = _norm(correct_text)
        correct_alnum = _alnum(correct_text)
        opts = q.get("options") or []
        chosen_oid: str | None = None

        # 1. exact normalised match
        for opt in opts:
            if _norm(opt.get("text", "")) == correct_norm:
                chosen_oid = opt.get("id"); break

        # 2. alphanumeric-only equality
        if not chosen_oid and correct_alnum:
            for opt in opts:
                if _alnum(opt.get("text", "")) == correct_alnum:
                    chosen_oid = opt.get("id"); break

        # 3. contains (bounded length diff)
        if not chosen_oid:
            for opt in opts:
                on = _norm(opt.get("text", ""))
                if on and (on in correct_norm or correct_norm in on) and abs(len(on) - len(correct_norm)) < 20:
                    chosen_oid = opt.get("id"); break

        # 4. SequenceMatcher — best-vs-runner-up with margin
        if not chosen_oid and opts:
            scored: list[tuple[float, str]] = []
            for opt in opts:
                on = _norm(opt.get("text", ""))
                oid = opt.get("id", "")
                if not oid:
                    continue
                scored.append((_sim(on, correct_norm), oid))
            if scored:
                scored.sort(reverse=True)
                top_score, top_oid = scored[0]
                runner = scored[1][0] if len(scored) > 1 else 0.0
                if top_score >= 0.7 and (top_score - runner) >= 0.1:
                    chosen_oid = top_oid

        if chosen_oid:
            answers[qid] = chosen_oid
        else:
            missing.append(qtext)
            if opts:
                answers[qid] = opts[0].get("id", "")
    return answers, missing


async def run_quiz(ctx: RunContext, lesson_id: str, *, read_delay: tuple[int, int] | None = None) -> dict:
    """Execute full quiz pipeline for a single lesson."""
    addr = ctx.wallet.address
    # Prefer user-configured read delay (Settings tab) over the hard-coded
    # default. Users who want faster runs can drop this to (5, 15), but we
    # ALWAYS floor the actual wait to LEARN_READ_MIN_FLOOR before submit —
    # otherwise the backend answers 429 "Please take more time to read the
    # questions before submitting." and the quiz is lost.
    if read_delay is None:
        lo = max(0, int(getattr(settings, "lesson_read_delay_min", 0) or 0))
        hi = max(lo, int(getattr(settings, "lesson_read_delay_max", 0) or 0))
        read_delay = (lo, hi) if hi > 0 else LESSON_READ_DELAY
    bank = get_answer_bank(lesson_id)
    # Do NOT skip when the bank is empty. On a fresh install (no HAR imported
    # yet) we still want to run the quiz, because we can:
    #   1. fetch the live quiz payload to discover question IDs,
    #   2. fuzzy-match the live questions against `answers.txt` on the fly.
    # See _augment_bank_from_answers_txt below.

    # --- per-step referers reproduced exactly as in the real HAR ---
    lesson_referer = f"{LEARN_BASE}/lesson/{lesson_id}"
    quiz_referer   = f"{LEARN_BASE}/quiz/{lesson_id}"

    async with build_session(ctx, referer=lesson_referer) as session:
        if not ctx.account.cookies:
            await warmup_learn(session, ctx)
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
        # Mark the moment the quiz became visible. We use this to compute how
        # much reading time has ACTUALLY elapsed by the time we submit, and
        # we pad up to LEARN_READ_MIN_FLOOR regardless of user settings.
        quiz_fetched_at = time.monotonic()
        if not isinstance(live, dict) or not live.get("questions"):
            raise RuntimeError(f"quiz payload invalid: {live}")

        # Fill the answer bank from answers.txt using the LIVE questions as
        # anchors — this is what makes fresh installs without any HAR work.
        bank = _augment_bank_from_answers_txt(lesson_id, live, bank)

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

        # 4b. Enforce the anti-429 floor. Resolving answers, network jitter and
        # the human_delay roll above might still leave us below the backend's
        # "min reading time" threshold (~30s). If so, wait the remainder.
        elapsed = time.monotonic() - quiz_fetched_at
        if elapsed < LEARN_READ_MIN_FLOOR:
            pad = LEARN_READ_MIN_FLOOR - elapsed + random.uniform(2, 8)
            warn(
                f"{lesson_id}: read time only {elapsed:.1f}s — padding {pad:.1f}s "
                f"to avoid backend 429",
                source="quiz", wallet=addr,
            )
            await asyncio.sleep(pad)

        # 5. submit. retries=3 + the long "take more time" backoff in
        # with_retries gives us up to ~2 extra minutes of reading time, which
        # is plenty to satisfy the backend's anti-bot min-read threshold on
        # the first retry.
        submit = await with_retries(
            lambda: post_json(session, ctx, f"{LEARN_BASE}/api/quiz/submit", {
                "answers": answers,
                "lessonId": lesson_id,
                "frontendToken": frontend_token,
            }, headers=hdrs_quiz(frontend_token)),
            source="quiz", wallet=addr, retries=3,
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
        proxy_url = get_proxy_url(ctx)
        claim = await loop.run_in_executor(
            None,
            partial(claim_quiz_onchain, ctx.wallet.id, proof, proxy_url=proxy_url),
        )

        # Distinguish three outcomes:
        #   status == 1  -> tx mined, proceed to confirm-claim normally
        #   status == -2 -> tx sent but WE didn't see the receipt locally.
        #                   Fall through to confirm-claim — the backend runs
        #                   its own indexer and typically picks the tx up
        #                   within a minute or two. If that also fails, only
        #                   THEN do we mark the task as a real failure.
        #   anything else (0, -1, ...) -> genuine failure; abort.
        receipt_missed = (claim.status == -2 and bool(claim.tx_hash))

        if claim.status not in (1, -2):
            err_text = claim.error or f"status={claim.status}"
            error(f"{lesson_id}: on-chain claim failed: status={claim.status} err={err_text}",
                  source="quiz", wallet=addr)
            if "insufficient gas balance" in err_text.lower():
                raise RuntimeError(
                    f"{lesson_id}: insufficient gas — wallet needs OPN from faucet first"
                )
            raise RuntimeError(
                f"{lesson_id}: on-chain claim failed: {err_text}"
            )

        if receipt_missed:
            warn(
                f"{lesson_id}: local receipt poll timed out — falling back "
                f"to backend confirm-claim (tx={claim.tx_hash})",
                source="quiz", wallet=addr,
            )

        # 7. confirm-claim off-chain.
        # - Happy path (receipt_missed == False): tx is already mined, the
        #   backend just records the reward. Use the regular short retry
        #   helper with small exponential backoff (3..12s) — usually 1 try.
        # - Receipt-missed path: tx was sent but our RPC never saw a receipt.
        #   The backend's indexer might still pick it up, but it might also
        #   answer 400 "Transaction failed on-chain / not yet mined" for the
        #   next several minutes if the tx is stuck. We poll with a FIXED
        #   ~30s interval (NOT exponential — exponential here caused the
        #   old code to sleep >1 hour). Total wait is bounded by
        #   `onchain_confirm_fallback_sec` (default 300s).
        fallback_budget = max(30, int(
            getattr(settings, "onchain_confirm_fallback_sec", 300) or 300
        ))

        confirm: dict = {}
        confirmed_ok = False

        if not receipt_missed:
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
                confirmed_ok = True
            except Exception as ex:
                msg = str(ex)
                if " 400:" in msg and "already claimed" in msg.lower():
                    info(f"{lesson_id}: reward already recorded on backend — ok",
                         source="quiz", wallet=addr)
                    confirm = {"opnEarned": proof.get("rewardAmount", "0"),
                               "alreadyClaimed": True}
                    confirmed_ok = True
                else:
                    confirm = {"error": msg}
        else:
            # Bounded LINEAR poll. Each failed attempt waits ~30s (+jitter)
            # and we stop once we run out of `fallback_budget` seconds.
            deadline = time.monotonic() + fallback_budget
            attempt = 0
            last_err = ""
            while True:
                attempt += 1
                try:
                    confirm = await post_json(
                        session, ctx,
                        f"{LEARN_BASE}/api/quiz/{lesson_id}/confirm-claim",
                        {"txHash": claim.tx_hash},
                        headers=hdrs_quiz(frontend_token),
                    )
                    confirmed_ok = True
                    break
                except Exception as ex:
                    last_err = str(ex)
                    low = last_err.lower()
                    # Final-good: backend already indexed the tx — success.
                    if " 400:" in last_err and "already claimed" in low:
                        info(f"{lesson_id}: reward already recorded on backend — ok",
                             source="quiz", wallet=addr)
                        confirm = {"opnEarned": proof.get("rewardAmount", "0"),
                                   "alreadyClaimed": True}
                        confirmed_ok = True
                        break
                    # Out of budget? Give up now.
                    remaining = deadline - time.monotonic()
                    if remaining <= 5:
                        confirm = {"error": last_err}
                        break
                    # Soft-known transient errors from the IOPN backend:
                    #   "Transaction failed on-chain ..."
                    #   "Transaction not yet mined after retries"
                    # These mean the backend indexer hasn't picked up our tx
                    # yet (could be stuck in mempool). Keep polling at a
                    # fixed 25..35s cadence until the budget runs out.
                    sleep_for = min(remaining, 25.0 + random.uniform(0, 10.0))
                    warn(
                        f"{lesson_id}: confirm-claim not ready (attempt {attempt}) "
                        f"— waiting {sleep_for:.1f}s, {remaining:.0f}s budget left",
                        source="quiz", wallet=addr,
                    )
                    await asyncio.sleep(sleep_for)

        if not confirmed_ok and receipt_missed:
            # Exhausted the fallback budget without the backend confirming.
            # Most likely the tx is stuck in mempool (gas too low, nonce
            # collision, ...). Surface the tx hash so the user can verify
            # on the explorer and re-run the single lesson if needed.
            raise RuntimeError(
                f"{lesson_id}: on-chain claim submitted but tx was not mined "
                f"within {fallback_budget}s (tx={claim.tx_hash}); check "
                f"explorer and re-run this lesson if needed"
            )

        opn_earned = confirm.get("opnEarned") or proof.get("rewardAmount", "0")
        info(f"{lesson_id}: confirmed, earned {opn_earned} wei",
             source="quiz", wallet=addr)
        persist_cookies(session, ctx)
        return {
            "lesson_id": lesson_id, "passed": True, "tx_hash": claim.tx_hash,
            "reward": str(opn_earned), "gas_used": claim.gas_used,
            "score": score, "total": total, "percentage": percentage,
            "confirm": confirm,
            "receipt_via": "backend" if receipt_missed else "rpc",
        }
