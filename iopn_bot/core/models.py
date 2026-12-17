"""SQLAlchemy ORM models for IOPN bot."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class AppMeta(Base):
    """Stores app metadata, including the master-password probe blob."""
    __tablename__ = "app_meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Wallet(Base):
    __tablename__ = "wallets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    address: Mapped[str] = mapped_column(String(42), unique=True, index=True)
    private_key_enc: Mapped[str] = mapped_column(Text)
    seed_phrase_enc: Mapped[str] = mapped_column(Text, default="")
    label: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(32), default="active")  # active | banned | error
    balance_wei: Mapped[str] = mapped_column(String(64), default="0")
    opn_earned: Mapped[str] = mapped_column(String(64), default="0")
    last_activity: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    account: Mapped["Account | None"] = relationship(
        back_populates="wallet", uselist=False, cascade="all, delete-orphan"
    )


class Proxy(Base):
    __tablename__ = "proxies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(16))  # http | https | socks5
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    username: Mapped[str] = mapped_column(String(255), default="")
    password_enc: Mapped[str] = mapped_column(Text, default="")
    country: Mapped[str] = mapped_column(String(8), default="")
    status: Mapped[str] = mapped_column(String(16), default="unknown")  # working | dead | unknown
    last_checked: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    external_ip: Mapped[str] = mapped_column(String(64), default="")
    assigned_wallet_id: Mapped[int | None] = mapped_column(
        ForeignKey("wallets.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class GithubAccount(Base):
    """GitHub login bound 1:1 to a wallet for faucet OAuth linking."""
    __tablename__ = "github_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    login: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    password_enc: Mapped[str] = mapped_column(Text)
    email: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(32), default="active")  # active | linked | error | banned
    github_id: Mapped[str] = mapped_column(String(32), default="")
    assigned_wallet_id: Mapped[int | None] = mapped_column(
        ForeignKey("wallets.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    linked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Account(Base):
    """Binds Wallet <-> Proxy + stores session state (JWT, cookies, fingerprint)."""
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(
        ForeignKey("wallets.id", ondelete="CASCADE"), unique=True
    )
    proxy_id: Mapped[int | None] = mapped_column(
        ForeignKey("proxies.id", ondelete="SET NULL"), nullable=True
    )
    auth_token: Mapped[str] = mapped_column(Text, default="")
    auth_token_exp: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    user_agent: Mapped[str] = mapped_column(Text, default="")
    cookies: Mapped[dict] = mapped_column(JSON, default=dict)
    fingerprint: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    wallet: Mapped["Wallet"] = relationship(back_populates="account")


class TaskRun(Base):
    __tablename__ = "task_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE")
    )
    task_name: Mapped[str] = mapped_column(String(64), index=True)  # faucet | auth | quiz:week1-lesson1 | ...
    status: Mapped[str] = mapped_column(String(32), default="pending")  # pending | ok | fail | skip
    tx_hash: Mapped[str] = mapped_column(String(80), default="")
    reward: Mapped[str] = mapped_column(String(64), default="0")
    error: Mapped[str] = mapped_column(Text, default="")
    response_data: Mapped[dict] = mapped_column(JSON, default=dict)
    executed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class LogEntry(Base):
    __tablename__ = "logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    level: Mapped[str] = mapped_column(String(16), default="INFO")
    source: Mapped[str] = mapped_column(String(64), default="app")
    wallet_address: Mapped[str] = mapped_column(String(42), default="")
    message: Mapped[str] = mapped_column(Text)


class QuizAnswer(Base):
    """Answer bank extracted from HAR: question_id -> option_id."""
    __tablename__ = "quiz_answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lesson_id: Mapped[str] = mapped_column(String(64), index=True)
    question_id: Mapped[str] = mapped_column(String(64), index=True)
    option_id: Mapped[str] = mapped_column(String(64))
    question_text: Mapped[str] = mapped_column(Text, default="")
    option_text: Mapped[str] = mapped_column(Text, default="")
    is_verified: Mapped[bool] = mapped_column(Boolean, default=True)  # from passed submit
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Endpoint(Base):
    """Imported from HAR: endpoint catalog the runner can reproduce."""
    __tablename__ = "endpoints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    host: Mapped[str] = mapped_column(String(255), index=True)
    path: Mapped[str] = mapped_column(String(512), index=True)
    method: Mapped[str] = mapped_column(String(8))
    sample_headers: Mapped[dict] = mapped_column(JSON, default=dict)
    sample_body: Mapped[str] = mapped_column(Text, default="")
    sample_response: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(64), default="")
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
