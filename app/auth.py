"""Аутентификация: bcrypt-пароли, подписанные cookies, текущий пользователь."""

import datetime
import hashlib
import os
import secrets
import sqlite3

from fastapi import HTTPException, Request, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from . import database, security

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRET_PATH = os.path.join(BASE_DIR, ".session_secret")

COOKIE_NAME = "fludilka_session"
MAX_AGE = 60 * 60 * 24 * 30  # 30 дней


def _load_secret() -> str:
    """Секретный ключ живёт в файле, чтобы сессии не терялись при --reload."""
    try:
        with open(SECRET_PATH, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
            if len(value) >= 32:
                return value
    except FileNotFoundError:
        pass
    value = secrets.token_hex(32)
    with open(SECRET_PATH, "w", encoding="utf-8") as fh:
        fh.write(value)
    return value


SECRET_KEY = _load_secret()
_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="fludilka.su.session.v1")


class AuthRequired(Exception):
    """Выбрасывается зависимостью, если действие требует входа."""


class Banned(Exception):
    """Пользователь забанен и не может писать."""

    def __init__(self, reason: str = ""):
        super().__init__(reason)
        self.reason = reason


def make_token(user_id: int) -> str:
    return _serializer.dumps({"uid": int(user_id)})


def parse_token(token: str):
    try:
        data = _serializer.loads(token, max_age=MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict):
        return None
    uid = data.get("uid")
    if isinstance(uid, int) and uid > 0:
        return uid
    return None


_MISSING = object()


def get_current_user(request: Request):
    """Возвращает sqlite3.Row текущего пользователя или None (с кэшем на запрос)."""
    cached = getattr(request.state, "current_user", _MISSING)
    if cached is not _MISSING:
        return cached

    user = None
    token = request.cookies.get(COOKIE_NAME)
    if token:
        uid = parse_token(token)
        if uid:
            with database.db() as conn:
                session_uid = validate_session(conn, token, request.client.host if request.client else "")
                if session_uid is None:
                    # Сессии ещё нет в БД (вошли до обновления) — создаём её на лету.
                    store_session(
                        conn,
                        uid,
                        token,
                        request.client.host if request.client else "",
                        request.headers.get("user-agent", ""),
                    )
                    session_uid = uid
                if session_uid != uid:
                    request.state.current_user = None
                    return None
                user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
                if user is not None:
                    last_seen = user["last_seen"]
                    try:
                        last_dt = datetime.datetime.strptime(last_seen, "%Y-%m-%d %H:%M:%S")
                    except (TypeError, ValueError):
                        last_dt = None
                    if last_dt is None or (datetime.datetime.now() - last_dt).total_seconds() > 60:
                        conn.execute(
                            "UPDATE users SET last_seen = ? WHERE id = ?",
                            (database.now_str(), uid),
                        )
    request.state.current_user = user
    return user


async def require_user(request: Request):
    """FastAPI-dependency: пускает только авторизованных и не забаненных."""
    user = get_current_user(request)
    if user is None:
        raise AuthRequired()
    if user["is_banned"]:
        raise Banned(user["ban_reason"] or "Аккаунт заблокирован администратором.")
    return user


async def require_admin(request: Request):
    user = await require_user(request)
    if not user["is_admin"]:
        raise HTTPException(status_code=403)
    return user


def login_response(response: Response, user_id: int, request: Request | None = None, token: str | None = None) -> Response:
    if token is None:
        token = make_token(user_id)
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=bool(request is not None and security.is_https(request)),
        path="/",
    )
    return response


def logout_response(response: Response) -> Response:
    response.delete_cookie(COOKIE_NAME, path="/")
    return response


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def store_session(
    conn: sqlite3.Connection,
    user_id: int,
    token: str,
    ip: str,
    user_agent: str,
) -> None:
    """Сохраняет сессию в базе для последующего отзыва и просмотра."""
    conn.execute(
        """INSERT INTO sessions
           (user_id, token_hash, created_at, last_used_at, ip, user_agent)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            user_id,
            hash_token(token),
            database.now_str(),
            database.now_str(),
            ip,
            user_agent,
        ),
    )


def validate_session(
    conn: sqlite3.Connection,
    token: str,
    ip: str,
) -> int | None:
    """Проверяет сессию по токену. Обновляет last_used_at. Возвращает user_id или None."""
    token_hash = hash_token(token)
    row = conn.execute(
        "SELECT id, user_id FROM sessions WHERE token_hash = ?", (token_hash,)
    ).fetchone()
    if row is None:
        return None
    conn.execute(
        "UPDATE sessions SET last_used_at = ? WHERE id = ?",
        (database.now_str(), row["id"]),
    )
    return int(row["user_id"])


def destroy_session(conn: sqlite3.Connection, token: str) -> None:
    """Удаляет сессию из базы (отзыв)."""
    conn.execute(
        "DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),)
    )
