"""Saved assistant chats. A chat belongs to the person who wrote it; nobody else can read it."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select

from db.models import ChatSession
from services.auth import CurrentUser
from services.db import session_scope


@dataclass(frozen=True)
class ChatInfo:
    id: int
    title: str
    updated_at: datetime


def _mine(user: CurrentUser):
    return select(ChatSession).where(ChatSession.tenant_id == user.tenant_id, ChatSession.user_id == user.id)


def _title(state: dict) -> str:
    v = state["values"]
    text = ": ".join(x for x in (v.get("buyer"), v.get("commodity")) if x) or "New shipment"
    return text + (f" (shipment #{state['shipment_id']})" if state["shipment_id"] else " (not saved yet)")


def save(user: CurrentUser, chat_id: int | None, state: dict, log: list) -> int:
    with session_scope() as s:
        row = s.scalar(_mine(user).where(ChatSession.id == chat_id)) if chat_id else None
        if row is None:
            row = ChatSession(tenant_id=user.tenant_id, user_id=user.id)
            s.add(row)
        row.title = _title(state)
        row.state = {**state, "values": dict(state["values"]), "containers": [dict(c) for c in state["containers"]]}
        row.log = [list(line) for line in log]
        row.updated_at = datetime.now(timezone.utc)
        s.flush()
        return row.id


def list_chats(user: CurrentUser) -> list[ChatInfo]:
    with session_scope() as s:
        rows = s.scalars(_mine(user).order_by(ChatSession.updated_at.desc(), ChatSession.id.desc())).all()
        return [ChatInfo(r.id, r.title, r.updated_at) for r in rows]


def load(user: CurrentUser, chat_id: int) -> tuple[dict, list]:
    with session_scope() as s:
        row = s.scalar(_mine(user).where(ChatSession.id == chat_id))
        if row is None:
            raise LookupError("Chat not found")
        return row.state, row.log
