"""EVM wallet generation, import, signing and balance helpers.

Private keys and mnemonics are encrypted at rest with the master-password via
`core.crypto`. The master-password is held only in `core.config.settings` and
never persisted. A wallet is an entry in the `wallets` table and also owns a
companion row in `accounts` that stores session state (JWT etc).
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass
from datetime import datetime

from eth_account import Account
from eth_account.messages import encode_defunct
from sqlalchemy import select
from web3 import HTTPProvider, Web3

from core.config import RPC_URL, settings
from core.crypto import decrypt, encrypt
from core.db import get_session
from core.logger import debug, error, info
from core.models import Account as AccountRow
from core.models import Wallet


# Enable HD-mnemonic support once per process
Account.enable_unaudited_hdwallet_features()

_w3: Web3 | None = None


def _web3() -> Web3:
    global _w3
    if _w3 is None:
        _w3 = Web3(HTTPProvider(RPC_URL, request_kwargs={"timeout": 20}))
    return _w3


# ---------------------------------------------------------------------------
# Pool of realistic User-Agent strings (bundled fingerprint seed)
# ---------------------------------------------------------------------------
_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
]


def random_user_agent() -> str:
    return random.choice(_USER_AGENTS)


# ---------------------------------------------------------------------------
# Secret validation / normalisation
# ---------------------------------------------------------------------------

_PK_RE = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")


def _normalise_pk(pk: str) -> str:
    pk = pk.strip()
    if not _PK_RE.match(pk):
        raise ValueError("invalid private key")
    return pk if pk.startswith("0x") else "0x" + pk


def _looks_like_mnemonic(s: str) -> bool:
    parts = s.strip().split()
    return len(parts) in (12, 15, 18, 21, 24)


# ---------------------------------------------------------------------------
# Generation / import
# ---------------------------------------------------------------------------

@dataclass
class WalletSecret:
    address: str
    private_key: str
    mnemonic: str = ""


def _acct_from_mnemonic(mnemonic: str) -> WalletSecret:
    acct = Account.from_mnemonic(mnemonic)
    return WalletSecret(
        address=acct.address,
        private_key=acct.key.hex(),
        mnemonic=mnemonic,
    )


def _acct_from_pk(pk: str) -> WalletSecret:
    pk = _normalise_pk(pk)
    acct = Account.from_key(pk)
    return WalletSecret(address=acct.address, private_key=pk)


def generate_wallets(count: int, label_prefix: str = "wallet") -> list[int]:
    """Create `count` new random wallets. Returns list of inserted DB ids."""
    pw = settings.master_password
    if not pw:
        raise RuntimeError("Master password not set")
    ids: list[int] = []
    with get_session() as s:
        existing_max = s.scalar(select(Wallet.id).order_by(Wallet.id.desc())) or 0
        for i in range(count):
            acct, mnemonic = Account.create_with_mnemonic()
            w = Wallet(
                address=acct.address,
                private_key_enc=encrypt(acct.key.hex(), pw),
                seed_phrase_enc=encrypt(mnemonic, pw),
                label=f"{label_prefix}-{existing_max + i + 1}",
                status="active",
            )
            s.add(w); s.flush()
            s.add(AccountRow(wallet_id=w.id, user_agent=random_user_agent()))
            ids.append(w.id)
    info(f"Generated {len(ids)} wallets", source="wallet")
    return ids


def import_secrets(lines: list[str]) -> dict:
    """Import wallets from lines of text (private keys OR BIP-39 mnemonics)."""
    pw = settings.master_password
    if not pw:
        raise RuntimeError("Master password not set")
    added = 0; skipped = 0; errors: list[str] = []
    with get_session() as s:
        existing = {addr.lower() for (addr,) in s.execute(select(Wallet.address)).all()}
        for raw in lines:
            line = (raw or "").strip()
            if not line or line.startswith("#"):
                continue
            try:
                if _looks_like_mnemonic(line):
                    sec = _acct_from_mnemonic(line)
                else:
                    sec = _acct_from_pk(line)
            except Exception as ex:
                errors.append(f"{line[:20]}...: {ex}"); continue

            if sec.address.lower() in existing:
                skipped += 1; continue

            w = Wallet(
                address=sec.address,
                private_key_enc=encrypt(sec.private_key, pw),
                seed_phrase_enc=encrypt(sec.mnemonic, pw) if sec.mnemonic else "",
                label="imported",
                status="active",
            )
            s.add(w); s.flush()
            s.add(AccountRow(wallet_id=w.id, user_agent=random_user_agent()))
            existing.add(sec.address.lower())
            added += 1
    info(f"Import wallets: added={added}, skipped={skipped}, errors={len(errors)}", source="wallet")
    return {"added": added, "skipped": skipped, "errors": errors}


def delete_wallets(ids: list[int]) -> int:
    if not ids:
        return 0
    with get_session() as s:
        rows = s.execute(select(Wallet).where(Wallet.id.in_(ids))).scalars().all()
        for r in rows:
            s.delete(r)
    info(f"Deleted {len(ids)} wallets", source="wallet")
    return len(ids)


# ---------------------------------------------------------------------------
# Secret access (requires master-password already loaded)
# ---------------------------------------------------------------------------

def decrypt_pk(wallet_id: int) -> str:
    pw = settings.master_password
    if not pw:
        raise RuntimeError("Master password not set")
    with get_session() as s:
        w = s.get(Wallet, wallet_id)
        if not w:
            raise ValueError("wallet not found")
        return decrypt(w.private_key_enc, pw)


def sign_message(wallet_id: int, message: str) -> str:
    """EIP-191 personal_sign — used by /api/auth/verify. Returns 0x-prefixed hex."""
    pk = decrypt_pk(wallet_id)
    signed = Account.sign_message(encode_defunct(text=message), private_key=pk)
    sig_hex = signed.signature.hex()
    return sig_hex if sig_hex.startswith("0x") else "0x" + sig_hex


# ---------------------------------------------------------------------------
# On-chain helpers
# ---------------------------------------------------------------------------

def fetch_balance_wei(address: str) -> int:
    try:
        return _web3().eth.get_balance(Web3.to_checksum_address(address))
    except Exception as ex:
        debug(f"balance fetch failed for {address}: {ex}", source="wallet")
        return -1


def refresh_balances(wallet_ids: list[int] | None = None) -> int:
    """Update `balance_wei` for all or selected wallets. Returns #updated."""
    updated = 0
    with get_session() as s:
        q = select(Wallet)
        if wallet_ids:
            q = q.where(Wallet.id.in_(wallet_ids))
        for w in s.execute(q).scalars().all():
            bal = fetch_balance_wei(w.address)
            if bal >= 0:
                w.balance_wei = str(bal)
                w.last_activity = datetime.utcnow()
                updated += 1
    info(f"Refreshed balances for {updated} wallets", source="wallet")
    return updated


def format_opn(wei_str: str) -> str:
    try:
        return f"{int(wei_str) / 1e18:.4f}"
    except Exception:
        return "0.0000"
