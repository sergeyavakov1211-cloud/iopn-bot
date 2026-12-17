"""Import and 1:1 bind GitHub logins to wallets (for faucet OAuth)."""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import select

from core.crypto import decrypt, encrypt
from core.db import get_session
from core.logger import info, warn
from core.models import Account, GithubAccount, Wallet

_LOGIN_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,37}[a-zA-Z0-9])?$")


def _parse_line(line: str) -> tuple[str, str, str] | None:
    """Parse login:password or login:password:email."""
    parts = line.strip().split(":")
    if len(parts) < 2:
        return None
    login = parts[0].strip()
    password = parts[1].strip()
    email = parts[2].strip() if len(parts) > 2 else ""
    if not login or not password or not _LOGIN_RE.match(login):
        return None
    return login, password, email


def import_lines(lines: list[str]) -> dict:
    """Return {added, skipped, bad}."""
    added = skipped = 0
    bad: list[str] = []
    with get_session() as s:
        for raw in lines:
            parsed = _parse_line(raw)
            if not parsed:
                if raw.strip():
                    bad.append(raw[:80])
                continue
            login, password, email = parsed
            exists = s.execute(
                select(GithubAccount).where(GithubAccount.login == login)
            ).scalar_one_or_none()
            if exists:
                skipped += 1
                continue
            s.add(GithubAccount(
                login=login,
                password_enc=encrypt(password),
                email=email,
            ))
            added += 1
    info(f"Import GitHub accounts: added={added}, skipped={skipped}, bad={len(bad)}",
         source="github")
    return {"added": added, "skipped": skipped, "bad": bad}


def assign_github_to_wallets(*, only_unassigned: bool = True) -> int:
    """Bind each wallet without a GitHub account to a free login (1:1)."""
    paired = 0
    with get_session() as s:
        q_w = select(Wallet).where(Wallet.status == "active").order_by(Wallet.id)
        if only_unassigned:
            assigned = {
                wid for (wid,) in s.execute(
                    select(GithubAccount.assigned_wallet_id).where(
                        GithubAccount.assigned_wallet_id.isnot(None)
                    )
                ).all()
            }
            wallets = [w for w in s.execute(q_w).scalars().all() if w.id not in assigned]
        else:
            wallets = s.execute(q_w).scalars().all()

        taken = {
            wid for (wid,) in s.execute(
                select(GithubAccount.assigned_wallet_id).where(
                    GithubAccount.assigned_wallet_id.isnot(None)
                )
            ).all()
        }
        free = [
            g for g in s.execute(
                select(GithubAccount)
                .where(GithubAccount.status.in_(["active", "error"]))
                .order_by(GithubAccount.id.asc())
            ).scalars().all()
            if g.assigned_wallet_id is None
        ]

        for w, g in zip(wallets, free):
            if w.id in taken:
                continue
            g.assigned_wallet_id = w.id
            paired += 1
            taken.add(w.id)
    info(f"Assigned GitHub accounts to {paired} wallets", source="github")
    return paired


def get_github_for_wallet(wallet_id: int) -> tuple[str, str] | None:
    """Return (login, plaintext_password) for wallet, or None."""
    with get_session() as s:
        row = s.execute(
            select(GithubAccount).where(GithubAccount.assigned_wallet_id == wallet_id)
        ).scalar_one_or_none()
        if not row:
            return None
        try:
            password = decrypt(row.password_enc)
        except Exception as ex:
            warn(f"cannot decrypt GitHub password for {row.login}: {ex}", source="github")
            return None
        return row.login, password


def mark_github_linked(wallet_id: int, *, login: str, github_id: str = "") -> None:
    with get_session() as s:
        row = s.execute(
            select(GithubAccount).where(GithubAccount.assigned_wallet_id == wallet_id)
        ).scalar_one_or_none()
        if row:
            row.status = "linked"
            row.github_id = github_id or row.github_id
            row.linked_at = datetime.utcnow()
            row.last_error = ""
        acct = s.execute(
            select(Account).where(Account.wallet_id == wallet_id)
        ).scalar_one_or_none()
        if acct:
            fp = dict(acct.fingerprint or {})
            fp["github_linked"] = True
            fp["github_login"] = login
            if github_id:
                fp["github_id"] = github_id
            acct.fingerprint = fp


def mark_github_error(wallet_id: int, message: str) -> None:
    with get_session() as s:
        row = s.execute(
            select(GithubAccount).where(GithubAccount.assigned_wallet_id == wallet_id)
        ).scalar_one_or_none()
        if row:
            row.status = "error"
            row.last_error = (message or "")[:500]
