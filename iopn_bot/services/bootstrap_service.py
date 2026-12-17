"""Bootstrap loader: imports wallets.txt / proxies.txt into the DB.

Looks for two plain-text files in the project root:

    iopn_bot/wallets.txt   — one private key (0x... or 64 hex chars)
                             OR one BIP-39 mnemonic per line.

    iopn_bot/proxies.txt   — one proxy per line, any supported format:
                             socks5://user:pass@host:port
                             http://host:port
                             host:port:user:pass
                             host:port
                             user:pass@host:port

Called automatically at app start (after master password is entered) and
also from the GUI buttons "Import wallets.txt" / "Import proxies.txt".

Import is idempotent: duplicate wallets/proxies are skipped, the call can
be re-run safely after editing the files.

After importing, performs 1:1 wallet↔proxy assignment for any unassigned
wallets (only_unassigned=True — won't touch existing bindings).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from core.config import ROOT_DIR
from core.logger import info, warn
from services.proxy_service import assign_proxies_to_wallets, import_lines as import_proxy_lines
from services.wallet_service import import_secrets


WALLETS_FILE = ROOT_DIR / "wallets.txt"
PROXIES_FILE = ROOT_DIR / "proxies.txt"
GITHUB_FILE = ROOT_DIR / "github_accounts.txt"
HARS_DIR = ROOT_DIR / "hars"
# Also check the default Documents folder for HARs recorded in the browser.
FALLBACK_HARS_DIRS = [
    Path(os.path.expanduser(r"~\Documents\iopn")),
]


@dataclass
class BootstrapResult:
    wallets_file: Path
    proxies_file: Path
    wallets_added: int = 0
    wallets_skipped: int = 0
    wallets_errors: list[str] | None = None
    proxies_added: int = 0
    proxies_skipped: int = 0
    proxies_bad: list[str] | None = None
    bound: int = 0
    github_added: int = 0
    github_skipped: int = 0
    github_bound: int = 0
    hars_files: list[Path] = field(default_factory=list)
    hars_verified_answers: int = 0
    hars_candidate_answers: int = 0
    hars_lessons: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        parts = []
        if self.wallets_file.exists():
            parts.append(
                f"wallets.txt: +{self.wallets_added} added, "
                f"{self.wallets_skipped} duplicates"
                + (f", {len(self.wallets_errors or [])} errors" if self.wallets_errors else "")
            )
        else:
            parts.append("wallets.txt: not found")
        if self.proxies_file.exists():
            parts.append(
                f"proxies.txt: +{self.proxies_added} added, "
                f"{self.proxies_skipped} duplicates"
                + (f", {len(self.proxies_bad or [])} bad lines" if self.proxies_bad else "")
            )
        else:
            parts.append("proxies.txt: not found")
        parts.append(f"bound {self.bound} wallet<->proxy")
        if self.github_added or self.github_skipped or self.github_bound:
            parts.append(
                f"github_accounts.txt: +{self.github_added} added, "
                f"{self.github_skipped} duplicates, bound {self.github_bound}"
            )
        if self.hars_files:
            parts.append(
                f"HARs: {len(self.hars_files)} file(s), "
                f"{self.hars_verified_answers} verified answers "
                f"across {len(self.hars_lessons)} lesson(s)"
            )
        return " | ".join(parts)


def _read_lines(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as ex:
        warn(f"cannot read {path.name}: {ex}", source="bootstrap")
        return []
    lines: list[str] = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        lines.append(s)
    return lines


def import_wallets_file(path: Path = WALLETS_FILE) -> tuple[int, int, list[str]]:
    """Return (added, skipped, errors)."""
    if not path.exists():
        return 0, 0, []
    lines = _read_lines(path)
    if not lines:
        return 0, 0, []
    res = import_secrets(lines)
    if res["added"]:
        info(f"wallets.txt -> +{res['added']} wallets imported",
             source="bootstrap")
    return res["added"], res["skipped"], res["errors"]


def import_github_file(path: Path = GITHUB_FILE) -> tuple[int, int, list[str]]:
    """Return (added, skipped, bad_lines)."""
    if not path.exists():
        return 0, 0, []
    lines = _read_lines(path)
    if not lines:
        return 0, 0, []
    from services.github_account_service import import_lines as import_github_lines

    res = import_github_lines(lines)
    if res["added"]:
        info(f"github_accounts.txt -> +{res['added']} GitHub accounts imported",
             source="bootstrap")
    return res["added"], res["skipped"], res["bad"]


def import_proxies_file(path: Path = PROXIES_FILE) -> tuple[int, int, list[str]]:
    """Return (added, skipped, bad_lines)."""
    if not path.exists():
        return 0, 0, []
    lines = _read_lines(path)
    if not lines:
        return 0, 0, []
    res = import_proxy_lines(lines)
    if res["added"]:
        info(f"proxies.txt -> +{res['added']} proxies imported",
             source="bootstrap")
    return res["added"], res["skipped"], res["bad"]


def _discover_hars() -> list[Path]:
    """Return all *.har files found in iopn_bot/hars/ or the fallback Documents
    folder. Project dir takes priority; fallback is merged in only if the project
    dir is empty, so that once you copy HARs into the project they 'stick'."""
    found: list[Path] = []
    try:
        HARS_DIR.mkdir(parents=True, exist_ok=True)
        found.extend(sorted(HARS_DIR.glob("*.har")))
    except Exception:
        pass
    if not found:
        for d in FALLBACK_HARS_DIRS:
            if d.exists():
                found.extend(sorted(d.glob("*.har")))
    return found


def import_hars_from_folder(paths: list[Path] | None = None,
                            *, replace: bool = False) -> dict:
    """Import every HAR found into the quiz answer bank. Idempotent.

    Returns {files, verified_answers, candidate_answers, lessons}.
    """
    from services.har_service import import_har_files  # lazy: avoid circular

    if paths is None:
        paths = _discover_hars()
    if not paths:
        return {"files": [], "verified_answers": 0, "candidate_answers": 0,
                "lessons": {}}
    try:
        rep = import_har_files([str(p) for p in paths], replace=replace)
    except Exception as ex:
        warn(f"HAR import failed: {ex}", source="bootstrap")
        return {"files": [str(p) for p in paths], "verified_answers": 0,
                "candidate_answers": 0, "lessons": {}, "error": str(ex)}
    info(
        f"HARs imported: {len(rep.files)} file(s), "
        f"{rep.verified_answers} verified answers "
        f"across {len(rep.quiz_lessons)} lesson(s)",
        source="bootstrap",
    )
    return {
        "files": rep.files,
        "verified_answers": rep.verified_answers,
        "candidate_answers": rep.candidate_answers,
        "lessons": dict(rep.quiz_lessons),
    }


def bootstrap_from_files(*, auto_bind: bool = True,
                         auto_import_hars: bool = True) -> BootstrapResult:
    """Run full bootstrap: wallets.txt + proxies.txt + 1:1 binding.

    Safe to call multiple times — everything is deduplicated.
    """
    result = BootstrapResult(wallets_file=WALLETS_FILE, proxies_file=PROXIES_FILE)

    w_added, w_skipped, w_errors = import_wallets_file()
    result.wallets_added = w_added
    result.wallets_skipped = w_skipped
    result.wallets_errors = w_errors

    p_added, p_skipped, p_bad = import_proxies_file()
    result.proxies_added = p_added
    result.proxies_skipped = p_skipped
    result.proxies_bad = p_bad

    if auto_bind:
        try:
            result.bound = assign_proxies_to_wallets(only_unassigned=True)
        except Exception as ex:
            warn(f"auto-bind failed: {ex}", source="bootstrap")

    g_added, g_skipped, g_bad = import_github_file()
    result.github_added = g_added
    result.github_skipped = g_skipped
    if g_added or g_skipped:
        try:
            from services.github_account_service import assign_github_to_wallets
            result.github_bound = assign_github_to_wallets(only_unassigned=True)
        except Exception as ex:
            warn(f"github auto-bind failed: {ex}", source="bootstrap")

    if auto_import_hars:
        try:
            paths = _discover_hars()
            if paths:
                rep = import_hars_from_folder(paths, replace=False)
                result.hars_files = [Path(p) for p in rep.get("files", [])]
                result.hars_verified_answers = rep.get("verified_answers", 0)
                result.hars_candidate_answers = rep.get("candidate_answers", 0)
                result.hars_lessons = rep.get("lessons", {})
        except Exception as ex:
            warn(f"HAR auto-import failed: {ex}", source="bootstrap")

        # Merge in user-supplied plain-text answer dump (answers.txt).
        # Must run AFTER HAR import so the fuzzy matcher has a question
        # catalog to match against.
        try:
            from services.answers_txt_service import (
                ANSWERS_FILE, import_answers_file,
            )
            if ANSWERS_FILE.exists():
                import_answers_file(ANSWERS_FILE)
        except Exception as ex:
            warn(f"answers.txt import failed: {ex}", source="bootstrap")

    info(f"bootstrap: {result.summary()}", source="bootstrap")
    return result
