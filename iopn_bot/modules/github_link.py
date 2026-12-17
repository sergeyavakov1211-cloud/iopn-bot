"""Link a GitHub account to a wallet on faucet.iopn.tech (required for claims)."""
from __future__ import annotations

from services.github_link_service import link_github_for_wallet

from .base import RunContext


async def run_github_link(ctx: RunContext) -> dict:
    return await link_github_for_wallet(ctx)
