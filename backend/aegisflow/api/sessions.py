"""Phiên đăng nhập của chủ sở hữu: DB chỉ giữ SHA-256 của token. Mọi mốc giờ lấy từ một clock."""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import Connection, Engine, Row, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError

from aegisflow.contracts.base import Contract, Id
from aegisflow.db.tables import actor, login_throttle, owner_credential, safe_setting, session

COOKIE = "__Host-aegisflow"
IDLE_TIMEOUT = timedelta(days=30)
MAX_AGE = timedelta(days=30)
THROTTLE_WINDOW = timedelta(seconds=60)
MAX_FAILURES = 5

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


class Actor(Contract):
    id: Id
    kind: Literal["owner", "manager", "worker"]


def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(token: str) -> str:
    return hmac.new(token.encode(), b"csrf", hashlib.sha256).hexdigest()


def revoke(conn: Connection, now: datetime, token: str | None = None) -> int:
    """Thu hồi phiên của token; không đưa token thì thu hồi mọi phiên. Trả số phiên."""
    statement = update(session).where(session.c.revoked_at.is_(None)).values(revoked_at=now)
    if token is not None:
        statement = statement.where(session.c.token_sha256 == _sha256(token))
    return conn.execute(statement).rowcount


def lock_throttle(conn: Connection) -> Row:
    """Khóa hàng login_throttle. Login và owner-recover khóa hàng này trước hàng chủ."""
    conn.execute(pg_insert(login_throttle).values(singleton=True).on_conflict_do_nothing())
    return conn.execute(select(login_throttle).with_for_update()).one()


class SessionStore:
    def __init__(
        self,
        engine: Engine,
        *,
        clock: Clock = utcnow,
        idle_timeout: timedelta = IDLE_TIMEOUT,
        max_age: timedelta = MAX_AGE,
        throttle_window: timedelta = THROTTLE_WINDOW,
    ) -> None:
        self.engine = engine
        self.clock = clock
        self.idle_timeout = idle_timeout
        self.max_age = max_age
        self.throttle_window = throttle_window
        self.hasher = PasswordHasher()
        # Chưa có chủ vẫn kiểm với một hash cùng tham số, để thời gian trả lời như nhau.
        self._no_owner_hash = self.hasher.hash(secrets.token_urlsafe(32))

    def _live(self, token: str, now: datetime) -> tuple:
        return (
            session.c.token_sha256 == _sha256(token),
            session.c.revoked_at.is_(None),
            session.c.expires_at > now,
            session.c.last_seen_at > now - self.idle_timeout,
            actor.c.id == session.c.actor_id,
        )

    def peek(self, token: str) -> Actor | None:
        """Actor của phiên còn hạn, không tính lại thời gian rảnh (dùng để kiểm lại phiên)."""
        query = select(actor.c.id, actor.c.kind).where(*self._live(token, self.clock()))
        with self.engine.connect() as conn:
            row = conn.execute(query).first()
        return Actor(id=row.id, kind=row.kind) if row else None

    def use(self, token: str) -> Actor | None:
        """Như peek, đồng thời tính lại thời gian rảnh.

        Lệnh ghi đang chạy giữ FOR SHARE trên hàng phiên: lúc đó bỏ qua việc tính lại chứ không đợi,
        và quyết định cho vào chỉ dựa trên một lần đọc thường.
        """
        now = self.clock()
        free = (
            select(session.c.token_sha256)
            .where(*self._live(token, now))
            .with_for_update(key_share=True, skip_locked=True, of=session)
            .correlate(None)
        )
        touch = update(session).where(session.c.token_sha256.in_(free)).values(last_seen_at=now)
        query = select(actor.c.id, actor.c.kind).where(*self._live(token, now))
        with self.engine.begin() as conn:
            conn.execute(touch)
            row = conn.execute(query).first()
        return Actor(id=row.id, kind=row.kind) if row else None

    def hold(self, conn: Connection, token: str) -> bool:
        """Phiên còn hạn? Giữ FOR SHARE đến hết giao dịch nên thu hồi phải đợi lệnh ghi xong."""
        query = select(session.c.actor_id).where(*self._live(token, self.clock()))
        return conn.execute(query.with_for_update(read=True, of=session)).first() is not None

    def _verify(self, hashed: str, password: str) -> bool:
        try:
            return self.hasher.verify(hashed, password)
        except VerificationError:
            return False

    def verify_password(self, conn: Connection, password: str) -> Row | timedelta | Literal["wrong"]:
        throttle = lock_throttle(conn)
        now = self.clock()
        if throttle.blocked_until and throttle.blocked_until > now:
            return throttle.blocked_until - now
        owner = conn.execute(select(owner_credential).with_for_update()).first()
        matched = self._verify(owner.password_hash if owner else self._no_owner_hash, password)
        if owner is None or not matched:
            failures = (0 if throttle.blocked_until else throttle.failures) + 1
            until = now + self.throttle_window if failures >= MAX_FAILURES else None
            conn.execute(update(login_throttle).values(failures=failures, blocked_until=until))
            return "wrong"
        conn.execute(update(login_throttle).values(failures=0, blocked_until=None))
        return owner

    def _create(
        self, conn: Connection, owner: Row, presented: str | None, *, passwordless: bool
    ) -> tuple[str, Actor, datetime]:
        now = self.clock()
        if presented:
            revoke(conn, now, presented)
        token = secrets.token_urlsafe(32)
        expires_at = now + self.max_age
        conn.execute(
            insert(session).values(
                token_sha256=_sha256(token),
                actor_id=owner.actor_id,
                created_at=now,
                last_seen_at=now,
                expires_at=expires_at,
                passwordless=passwordless,
            )
        )
        return token, Actor(id=owner.actor_id, kind="owner"), expires_at

    def login(self, password: str, presented: str | None) -> tuple[str, Actor] | timedelta | Literal["wrong"]:
        with self.engine.begin() as conn:
            owner = self.verify_password(conn, password)
            if isinstance(owner, (str, timedelta)):
                return owner
            token, actor, _expires_at = self._create(conn, owner, presented, passwordless=False)
            return token, actor

    def local_login(self, presented: str | None) -> tuple[str, Actor, datetime] | None:
        from aegisflow.api.commands import lock_key

        with self.engine.begin() as conn:
            owner = conn.execute(select(owner_credential).with_for_update()).first()
            if owner is None:
                return None
            if presented:
                conn.execute(
                    select(session.c.token_sha256)
                    .where(session.c.token_sha256 == _sha256(presented))
                    .with_for_update()
                ).first()
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:lock)"),
                {"lock": lock_key("settings", "", "setting", "password_login")},
            )
            if password_required(conn):
                return None
            if presented:
                now = self.clock()
                live = conn.execute(
                    select(session.c.expires_at)
                    .select_from(session.join(actor, actor.c.id == session.c.actor_id))
                    .where(
                        *self._live(presented, now),
                        session.c.passwordless.is_(True),
                        session.c.actor_id == owner.actor_id,
                    )
                    .with_for_update(of=session)
                ).first()
                if live is not None:
                    conn.execute(
                        update(session)
                        .where(session.c.token_sha256 == _sha256(presented))
                        .values(last_seen_at=now)
                    )
                    return presented, Actor(id=owner.actor_id, kind="owner"), live.expires_at
            return self._create(conn, owner, presented, passwordless=True)

    def logout(self, token: str) -> None:
        with self.engine.begin() as conn:
            revoke(conn, self.clock(), token)


def password_required(conn: Connection) -> bool:
    try:
        value = conn.scalar(select(safe_setting.c.value).where(safe_setting.c.key == "password_login"))
    except SQLAlchemyError:
        return True
    return not (isinstance(value, dict) and set(value) == {"required"} and value["required"] is False)
