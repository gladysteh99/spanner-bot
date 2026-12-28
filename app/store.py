"""Every chat and message, in Postgres (SQLite when DATABASE_URL is empty, for local dev).

Times are Unix seconds, so they mean the same thing in both databases.
"""

from __future__ import annotations

import time
from functools import lru_cache

from sqlalchemy import ForeignKey, String, Text, create_engine, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

LOCAL_DB = "sqlite:///./local.db"
REPLY_WINDOW = 24 * 3600  # Meta: free-form replies only this long after their last message
FOREVER = 4102444800.0  # year 2100: "bot off until someone turns it on"

# Marks staff messages in the history Claude reads (see prompts/system.md).
STAFF_TAG = "[Staff]"


class Base(DeclarativeBase):
    pass


class Chat(Base):
    __tablename__ = "chats"
    id: Mapped[int] = mapped_column(primary_key=True)
    phone: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    needs_reply: Mapped[bool] = mapped_column(default=False)
    paused_until: Mapped[float] = mapped_column(default=0.0)
    last_customer_at: Mapped[float] = mapped_column(default=0.0)
    last_message_at: Mapped[float] = mapped_column(default=0.0, index=True)
    # Newest customer message that already has an answer (from the bot or staff).
    answered_id: Mapped[int] = mapped_column(default=0)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    wa_id: Mapped[str | None] = mapped_column(String(200), unique=True)  # Meta's message id
    sender: Mapped[str] = mapped_column(String(10))  # customer, bot, staff
    staff_name: Mapped[str] = mapped_column(String(50), default="")
    type: Mapped[str] = mapped_column(String(20), default="text")
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="")  # sent, delivered, read, failed
    created_at: Mapped[float]


_STATUS_BEFORE = {"delivered": ["sent"], "read": ["sent", "delivered"], "failed": ["sent"]}


def _db_url(url: str) -> str:
    """Neon and Render hand out postgres:// URLs; SQLAlchemy wants the driver named."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    return url or LOCAL_DB


class Store:
    def __init__(self, url: str = ""):
        self.engine = create_engine(_db_url(url), pool_pre_ping=True)
        Base.metadata.create_all(self.engine)

    def _session(self) -> Session:
        return Session(self.engine, expire_on_commit=False)

    # ------------------------------------------------------------ writing

    def _get_or_create(self, phone: str) -> int:
        with self._session() as s:
            found = s.scalar(select(Chat.id).where(Chat.phone == phone))
            if found:
                return found
            chat = Chat(phone=phone)
            s.add(chat)
            try:
                s.commit()
                return chat.id
            except IntegrityError:  # two first messages at once
                s.rollback()
                return s.scalar(select(Chat.id).where(Chat.phone == phone))

    def add_incoming(self, wa_id: str, phone: str, name: str, kind: str, body: str) -> bool:
        """Save a customer message. False if we already have it (Meta retries webhooks)."""
        chat_id, now = self._get_or_create(phone), time.time()
        with self._session() as s:
            s.add(
                Message(
                    chat_id=chat_id,
                    wa_id=wa_id,
                    sender="customer",
                    type=kind,
                    body=body,
                    created_at=now,
                )
            )
            values = {"last_customer_at": now, "last_message_at": now}
            if name:
                values["name"] = name[:200]
            if kind != "text":  # the bot can't handle these yet, so a person should look
                values["needs_reply"] = True
            try:
                s.flush()
            except IntegrityError:
                s.rollback()
                return False
            s.execute(update(Chat).where(Chat.id == chat_id).values(**values))
            s.commit()
            return True

    def add_outgoing(
        self,
        chat_id: int,
        sender: str,
        body: str,
        *,
        ok: bool,
        wa_id: str | None = None,
        staff_name: str = "",
    ) -> Message:
        now = time.time()
        with self._session() as s:
            m = Message(
                chat_id=chat_id,
                wa_id=wa_id,
                sender=sender,
                staff_name=staff_name,
                body=body,
                status="sent" if ok else "failed",
                created_at=now,
            )
            s.add(m)
            s.execute(update(Chat).where(Chat.id == chat_id).values(last_message_at=now))
            s.commit()
            return m

    def set_status(self, wa_id: str, status: str) -> None:
        """Delivery updates can arrive out of order; never go from read back to delivered."""
        before = _STATUS_BEFORE.get(status)
        if before:
            with self._session() as s:
                where = (Message.wa_id == wa_id, Message.status.in_(before))
                s.execute(update(Message).where(*where).values(status=status))
                s.commit()

    def update_chat(self, chat_id: int, **values) -> None:
        with self._session() as s:
            s.execute(update(Chat).where(Chat.id == chat_id).values(**values))
            s.commit()

    # ------------------------------------------------------------ reading

    def chat(self, chat_id: int) -> Chat | None:
        with self._session() as s:
            return s.get(Chat, chat_id)

    def chat_by_phone(self, phone: str) -> Chat | None:
        with self._session() as s:
            return s.scalar(select(Chat).where(Chat.phone == phone))

    def chats(self, limit: int = 200) -> list[tuple[Chat, Message | None]]:
        """Every chat with its last message: waiting for a person first, then newest."""
        last = select(func.max(Message.id)).group_by(Message.chat_id)
        with self._session() as s:
            rows = s.execute(
                select(Chat, Message)
                .outerjoin(Message, (Message.chat_id == Chat.id) & Message.id.in_(last))
                .order_by(Chat.needs_reply.desc(), Chat.last_message_at.desc())
                .limit(limit)
            )
            return [(c, m) for c, m in rows]

    def messages(self, chat_id: int, limit: int = 200) -> list[Message]:
        """The newest messages, oldest first."""
        with self._session() as s:
            q = select(Message).where(Message.chat_id == chat_id)
            return list(s.scalars(q.order_by(Message.id.desc()).limit(limit)))[::-1]

    def newest_customer_id(self, chat_id: int) -> int:
        with self._session() as s:
            q = select(func.max(Message.id))
            return s.scalar(q.where(Message.chat_id == chat_id, Message.sender == "customer")) or 0

    def history(self, chat: Chat, limit: int = 20) -> list[dict]:
        """The chat as Claude messages, ending with everything still unanswered."""
        rows = [m for m in self.messages(chat.id, limit) if m.status != "failed"]
        waiting = [m for m in rows if m.sender == "customer" and m.id > chat.answered_id]
        rows = [m for m in rows if m not in waiting] + waiting

        out: list[dict] = []
        for m in rows:
            role = "user" if m.sender == "customer" else "assistant"
            text = f"{STAFF_TAG} {m.body}" if m.sender == "staff" else m.body
            if out and out[-1]["role"] == role:
                out[-1]["content"] += f"\n{text}"
            else:
                out.append({"role": role, "content": text})
        while out and out[0]["role"] != "user":  # Claude needs a user message first
            out.pop(0)
        return out


@lru_cache
def get_store(url: str) -> Store:
    return Store(url)
