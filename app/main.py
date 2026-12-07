"""Fludilka.su — FastAPI-приложение с серверным рендерингом."""

import asyncio
import os
import re
import sqlite3
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, database, maintenance, security, utils

BASE_DIR = utils.BASE_DIR
UPLOAD_DIR = utils.UPLOAD_DIR
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")
THEMES = ("classic", "night", "pink", "green")

for _sub in ("avatars", "graffiti", "audio", "photos"):
    os.makedirs(os.path.join(UPLOAD_DIR, _sub), exist_ok=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    database.init_db()
    backup_task = asyncio.create_task(maintenance.auto_backup_loop())
    try:
        yield
    finally:
        backup_task.cancel()
        with suppress(asyncio.CancelledError):
            await backup_task


app = FastAPI(title="Флудилка.su", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.filters["bbcode"] = utils.bbcode
templates.env.filters["dt"] = utils.fmt_dt
templates.env.filters["date"] = utils.fmt_date
templates.env.filters["ago"] = utils.time_ago
templates.env.filters["filesize"] = utils.format_size
templates.env.globals["SITE_NAME"] = "Флудилка.su"


@app.middleware("http")
async def security_headers(request: Request, call_next):
    if not security.origin_ok(request):
        return JSONResponse({"ok": False, "error": "Запрос пришёл с чужого сайта."}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
    )
    if security.is_https(request):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


def _hidden_ok(user) -> bool:
    return bool(user and (user["is_admin"] or user["konami_used"]))


def _online_count(conn) -> int:
    cutoff = (datetime.now() - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    return conn.execute("SELECT COUNT(*) AS c FROM users WHERE last_seen >= ?", (cutoff,)).fetchone()["c"]


def _online_users(conn, limit: int = 8):
    cutoff = (datetime.now() - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    return conn.execute(
        """SELECT username, avatar FROM users
           WHERE last_seen >= ? ORDER BY last_seen DESC LIMIT ?""",
        (cutoff, limit),
    ).fetchall()


def _mail_counts(conn, user_id: int) -> dict:
    inbox = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE recipient_id = ? AND deleted_by_recipient = 0",
        (user_id,),
    ).fetchone()["c"]
    unread = conn.execute(
        """SELECT COUNT(*) AS c FROM messages
           WHERE recipient_id = ? AND deleted_by_recipient = 0 AND is_read = 0""",
        (user_id,),
    ).fetchone()["c"]
    sent = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE sender_id = ? AND deleted_by_sender = 0",
        (user_id,),
    ).fetchone()["c"]
    return {"inbox": inbox, "unread": unread, "sent": sent}


def _unread_notifications(conn, user_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS c FROM notifications WHERE user_id = ? AND is_read = 0",
        (user_id,),
    ).fetchone()["c"]


def _friend_requests(conn, user_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS c FROM friendships WHERE friend_id = ? AND status = 'pending'",
        (user_id,),
    ).fetchone()["c"]


_MENTION_RE = re.compile(r"(?<![A-Za-zА-Яа-яЁё0-9_])@([A-Za-zА-Яа-яЁё0-9_-]{3,20})")
_REF_RE = re.compile(r">>(\d{1,9})")


def _notify_mentions(conn, text: str, actor_id: int, url: str) -> None:
    for username in {match.group(1) for match in _MENTION_RE.finditer(text or "")}:
        row = conn.execute(
            "SELECT id FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if row is not None:
            database.notify(
                conn,
                row["id"],
                actor_id,
                "mention",
                f"@{username}, тебя упомянули",
                url,
            )


def _notify_refs(conn, text: str, actor_id: int, thread_id: int) -> None:
    for raw_id in {match.group(1) for match in _REF_RE.finditer(text or "")}:
        row = conn.execute(
            "SELECT p.author_id FROM forum_posts p WHERE p.id = ? AND p.thread_id = ?",
            (int(raw_id), thread_id),
        ).fetchone()
        if row is not None:
            database.notify(
                conn,
                row["author_id"],
                actor_id,
                "quote",
                "Тебя процитировали на форуме",
                f"/forum/thread/{thread_id}#post-{raw_id}",
            )


def _notify_wall_refs(conn, text: str, actor_id: int) -> None:
    for raw_id in {match.group(1) for match in _REF_RE.finditer(text or "")}:
        row = conn.execute(
            "SELECT author_id FROM wall_posts WHERE id = ?",
            (int(raw_id),),
        ).fetchone()
        if row is not None:
            database.notify(
                conn,
                row["author_id"],
                actor_id,
                "quote",
                "Тебя процитировали на стене",
                f"/#wall-{raw_id}",
            )


def _site_stats(conn) -> dict:
    users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    wall = conn.execute("SELECT COUNT(*) AS c FROM wall_posts").fetchone()["c"]
    forum = conn.execute("SELECT COUNT(*) AS c FROM forum_posts").fetchone()["c"]
    threads = conn.execute("SELECT COUNT(*) AS c FROM forum_threads").fetchone()["c"]
    photos = conn.execute(
        "SELECT COUNT(*) AS c FROM wall_posts WHERE photo != ''"
    ).fetchone()["c"]
    return {
        "users": users,
        "wall": wall,
        "forum": forum,
        "threads": threads,
        "photos": photos,
        "posts": wall + forum,
        "online": _online_count(conn),
    }


def render(request: Request, template_name: str, user=None, status_code: int = 200, **ctx):
    if user is None:
        user = auth.get_current_user(request)
    theme = "classic"
    if user is not None and user["theme"] in THEMES:
        theme = user["theme"]

    unread = 0
    notifications_unread = 0
    friend_requests = 0
    online = 0
    online_users = []
    with database.db() as conn:
        if user is not None:
            unread = conn.execute(
                """SELECT COUNT(*) AS c FROM messages
                   WHERE recipient_id = ? AND deleted_by_recipient = 0 AND is_read = 0""",
                (user["id"],),
            ).fetchone()["c"]
            notifications_unread = _unread_notifications(conn, user["id"])
            friend_requests = _friend_requests(conn, user["id"])
        online = _online_count(conn)
        online_users = _online_users(conn)

    ctx.update(
        request=request,
        user=user,
        theme=theme,
        unread=unread,
        notifications_unread=notifications_unread,
        friend_requests=friend_requests,
        online_count=online,
        online_users=online_users,
        slogan=utils.random_slogan(),
        path=request.url.path,
    )
    return templates.TemplateResponse(
        request=request,
        name=template_name,
        context=ctx,
        status_code=status_code,
    )


def redirect(url: str, msg: str = "", err: str = "", status_code: int = 303) -> RedirectResponse:
    if msg or err:
        base, hash_sep, fragment = url.partition("#")
        params = []
        if msg:
            params.append("msg=" + quote(msg))
        if err:
            params.append("err=" + quote(err))
        separator = "&" if "?" in base else "?"
        base = base + separator + "&".join(params)
        if hash_sep:
            base = base + "#" + fragment
        url = base
    return RedirectResponse(url, status_code=status_code)


def _safe_next(value: str) -> str:
    value = (value or "").strip()
    if value.startswith("/") and not value.startswith("//"):
        return value
    return "/"


def _ignored_ids(conn, user_id: int) -> list[int]:
    """Возвращает список ID пользователей в игноре у user_id."""
    rows = conn.execute(
        "SELECT ignored_id FROM user_ignores WHERE user_id = ?", (user_id,)
    ).fetchall()
    return [r["ignored_id"] for r in rows]


@app.exception_handler(auth.AuthRequired)
async def auth_required_handler(request: Request, _exc):
    target = "/login?next=" + quote(str(request.url.path))
    return redirect(target, err="Для этого действия нужно войти на Флудилку.")


@app.exception_handler(auth.Banned)
async def banned_handler(request: Request, exc: auth.Banned):
    return render(
        request,
        "error.html",
        code=403,
        title="Аккаунт заблокирован",
        message=exc.reason or "Администратор закрыл тебе доступ. Если это ошибка — напиши ему.",
        status_code=403,
    )


@app.exception_handler(404)
async def not_found_handler(request: Request, _exc):
    return render(
        request,
        "error.html",
        code=404,
        title="Страница не найдена",
        message="Такой страницы здесь нет. Возможно, её съел злой админ или она была в 2007-м.",
        status_code=404,
    )


@app.get("/healthz")
@app.get("/health")
def healthz():
    return {"status": "ok", "app": "fludilka.su", "year": 2007}


@app.get("/offline")
def offline_page(request: Request):
    return render(request, "offline.html", user=None)


# ---------------------------------------------------------------------------
# Главная и стена
# ---------------------------------------------------------------------------


@app.get("/")
def index(request: Request):
    user = auth.get_current_user(request)
    with database.db() as conn:
        database.publish_due_scheduled_posts(conn)
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    per_page = 40
    with database.db() as conn:
        viewer_id = user["id"] if user else 0
        ignored = _ignored_ids(conn, viewer_id)
        ignored_filter = (
            " AND w.author_id NOT IN ({})".format(",".join("?" for _ in ignored))
            if ignored
            else "")
        ignored_params = tuple(ignored)
        total = conn.execute(
            """SELECT COUNT(*) AS c FROM wall_posts
               WHERE owner_id IS NULL OR owner_id = author_id""" + ignored_filter,
            ignored_params,
        ).fetchone()["c"]
        posts = conn.execute(
            """SELECT w.*, u.username, u.avatar, u.rating AS author_rating,
                      o.username AS owner_username,
                      (SELECT COUNT(*) FROM wall_likes l WHERE l.post_id = w.id) AS likes,
                      EXISTS(SELECT 1 FROM wall_likes l
                             WHERE l.post_id = w.id AND l.user_id = ?) AS liked
                FROM wall_posts w
                JOIN users u ON u.id = w.author_id
                LEFT JOIN users o ON o.id = w.owner_id
                WHERE w.owner_id IS NULL OR w.owner_id = w.author_id""" + ignored_filter + """
                ORDER BY w.id DESC LIMIT ? OFFSET ?""",
            (viewer_id, *ignored_params, per_page, (page - 1) * per_page),
        ).fetchall()
        best_posts = conn.execute(
            """SELECT w.*, u.username, u.avatar, u.rating AS author_rating,
                      o.username AS owner_username,
                      (SELECT COUNT(*) FROM wall_likes l WHERE l.post_id = w.id) AS likes,
                      EXISTS(SELECT 1 FROM wall_likes l
                             WHERE l.post_id = w.id AND l.user_id = ?) AS liked
               FROM wall_posts w
               JOIN users u ON u.id = w.author_id
               LEFT JOIN users o ON o.id = w.owner_id
               WHERE (w.owner_id IS NULL OR w.owner_id = w.author_id)
                 AND w.created_at >= ?
               ORDER BY likes DESC, w.id DESC LIMIT 3""",
            (viewer_id, (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")),
        ).fetchall()
        stats = _site_stats(conn)
        top_tracks = conn.execute(
            """SELECT a.*, u.username FROM audio_tracks a
               JOIN users u ON u.id = a.user_id ORDER BY a.id DESC LIMIT 5"""
        ).fetchall()
        top_photos = conn.execute(
            """SELECT w.id, w.photo, w.album, w.created_at, u.username, u.avatar
               FROM wall_posts w JOIN users u ON u.id = w.author_id
               WHERE w.photo != '' ORDER BY w.id DESC LIMIT 8"""
        ).fetchall()
        latest_poll = conn.execute(
            "SELECT * FROM polls ORDER BY id DESC LIMIT 1"
        ).fetchone()
        new_wall = 0
        if user is not None:
            seen = user["last_wall_seen"] or ""
            if seen:
                new_wall = conn.execute(
                    """SELECT COUNT(*) AS c FROM wall_posts
                       WHERE (owner_id IS NULL OR owner_id = author_id) AND created_at > ?""",
                    (seen,),
                ).fetchone()["c"]
            conn.execute(
                "UPDATE users SET last_wall_seen = ? WHERE id = ?",
                (database.now_str(), user["id"]),
            )
        # Tags for wall posts
        post_tags = {}
        if user is not None:
            post_ids = [p["id"] for p in posts]
            if post_ids:
                placeholders = ",".join("?" for _ in post_ids)
                rows = conn.execute(
                    f"""SELECT wpt.wall_post_id, t.id, t.name, t.slug
                           FROM wall_post_tags wpt
                           JOIN tags t ON t.id = wpt.tag_id
                           WHERE wpt.wall_post_id IN ({placeholders})""",
                    post_ids,
                ).fetchall()
                for r in rows:
                    post_tags.setdefault(r["wall_post_id"], []).append(
                        {"id": r["id"], "name": r["name"], "slug": r["slug"]}
                    )
    pages = max(1, (total + per_page - 1) // per_page)
    return render(
        request,
        "index.html",
        user=user,
        posts=posts,
        best_posts=best_posts,
        stats=stats,
        top_tracks=top_tracks,
        top_photos=top_photos,
        latest_poll=latest_poll,
        page=page,
        pages=pages,
        new_wall=new_wall,
        post_tags=post_tags,
    )


@app.post("/wall/post")
async def wall_post(
    request: Request,
    text: str = Form(""),
    graffiti: str = Form(""),
    audio: str = Form(""),
    wall: str = Form(""),
    album: str = Form(""),
    photo: UploadFile | None = File(None),
    publish_at: str = Form(""),
    user=Depends(auth.require_user),
):
    if not security.check_rate(request, "wall", 10, 60):
        return redirect("/", err="Слишком часто. Подожди минутку, как в 2007-м на диалапе.")
    text = utils.clean_text(text, 5000)
    album = utils.clean_text(album, 60)
    graffiti = utils.valid_upload_path(graffiti, "graffiti", {"png", "jpg", "jpeg", "webp"})
    audio = utils.valid_upload_path(audio, "audio", {"wav", "webm", "ogg", "mp3"})
    has_photo = bool(photo is not None and photo.filename)

    owner_id = None
    back = "/"
    with database.db() as conn:
        if wall.strip():
            owner = conn.execute(
                "SELECT id, username FROM users WHERE username_lower = ?",
                (wall.strip().casefold(),),
            ).fetchone()
            if owner is None:
                return redirect("/", err="Пользователь для записи на стене не найден.")
            owner_id = owner["id"]
            back = "/profile/" + quote(owner["username"], safe="")

        if not text and not graffiti and not audio and not has_photo:
            return redirect(
                back,
                err="Пустая запись: напиши текст, прикрепи фото, нарисуй граффити или запиши голос.",
            )

        photo_url = ""
        if has_photo:
            data = await photo.read()
            try:
                photo_url = utils.save_image_upload(
                    data,
                    "photos",
                    photo.filename or "photo.jpg",
                    max_bytes=12 * 1024 * 1024,
                    max_size=(1600, 1600),
                    quality=82,
                )
            except ValueError as exc:
                return redirect(back, err=str(exc))

        publish_at_clean = ""
        if publish_at.strip():
            from datetime import datetime as _dt
            try:
                _dt.strptime(publish_at.strip(), "%Y-%m-%d %H:%M")
                publish_at_clean = publish_at.strip()
            except ValueError:
                pass

        if publish_at_clean:
            cur = conn.execute(
                """INSERT INTO scheduled_posts
                   (author_id, owner_id, text, photo, album, publish_at, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (user["id"], owner_id, text, photo_url, album, publish_at_clean, database.now_str()),
            )
            post_id = cur.lastrowid
            msg = "Запись запланирована на " + publish_at_clean
        else:
            cur = conn.execute(
                "INSERT INTO wall_posts (author_id, owner_id, text, graffiti, audio, photo, album, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user["id"], owner_id, text, graffiti, audio, photo_url, album, database.now_str()),
            )
            post_id = cur.lastrowid
            rating_add = 1 + (2 if graffiti else 0) + (1 if audio else 0) + (2 if photo_url else 0)
            conn.execute("UPDATE users SET rating = rating + ? WHERE id = ?", (rating_add, user["id"]))
            if owner_id:
                database.notify(
                    conn,
                    owner_id,
                    user["id"],
                    "wall",
                    f"{user['username']} оставил запись на твоей стене",
                    back + f"#wall-{post_id}",
                )
            _notify_mentions(conn, text, user["id"], back + f"#wall-{post_id}")
            database.save_tags_for_entity(conn, "wall", post_id, text)
            _notify_wall_refs(conn, text, user["id"])
            msg = "Запись опубликована."

    return redirect(back, msg=msg)


@app.post("/wall/{post_id}/delete")
def wall_delete(post_id: int, request: Request, user=Depends(auth.require_user)):
    back = "/"
    with database.db() as conn:
        post = conn.execute(
            """SELECT w.*, o.username AS owner_username
               FROM wall_posts w LEFT JOIN users o ON o.id = w.owner_id
               WHERE w.id = ?""",
            (post_id,),
        ).fetchone()
        if post is None:
            raise HTTPException(status_code=404)
        allowed = (
            post["author_id"] == user["id"]
            or post["owner_id"] == user["id"]
            or bool(user["is_admin"])
        )
        if not allowed:
            return redirect("/", err="Это не твоя запись — руки прочь.")
        conn.execute("DELETE FROM wall_posts WHERE id = ?", (post_id,))
        if post["owner_username"]:
            back = "/profile/" + quote(post["owner_username"], safe="")

    utils.remove_upload(post["graffiti"])
    utils.remove_upload(post["audio"])
    utils.remove_upload(post["photo"])
    return redirect(back, msg="Запись удалена.")


@app.get("/wall/{post_id}/edit")
def wall_edit_page(post_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        post = conn.execute(
            """SELECT w.*, u.username, o.username AS owner_username
               FROM wall_posts w JOIN users u ON u.id = w.author_id
               LEFT JOIN users o ON o.id = w.owner_id WHERE w.id = ?""",
            (post_id,),
        ).fetchone()
    if post is None:
        raise HTTPException(status_code=404)
    if post["author_id"] != user["id"] and not user["is_admin"]:
        raise HTTPException(status_code=403)
    return render(request, "edit.html", user=user, kind="wall", item=post)


@app.post("/wall/{post_id}/edit")
def wall_edit_save(
    post_id: int,
    request: Request,
    text: str = Form(""),
    album: str = Form(""),
    user=Depends(auth.require_user),
):
    text = utils.clean_text(text, 5000)
    album = utils.clean_text(album, 60)
    with database.db() as conn:
        post = conn.execute("SELECT * FROM wall_posts WHERE id = ?", (post_id,)).fetchone()
        if post is None:
            raise HTTPException(status_code=404)
        if post["author_id"] != user["id"] and not user["is_admin"]:
            raise HTTPException(status_code=403)
        conn.execute(
            "UPDATE wall_posts SET text = ?, album = ?, edited_at = ? WHERE id = ?",
            (text, album, database.now_str(), post_id),
        )
        conn.execute(
            """INSERT INTO post_edit_history
               (post_type, post_id, old_text, new_text, edited_by, edited_at)
               VALUES ('wall', ?, ?, ?, ?, ?)""",
            (post_id, post["text"], text, user["id"], database.now_str()),
        )
        owner = conn.execute(
            "SELECT username FROM users WHERE id = ?", (post["owner_id"],)
        ).fetchone() if post["owner_id"] else None
    back = f"/profile/{quote(owner['username'], safe='')}" if owner else "/"
    return redirect(back + f"#wall-{post_id}", msg="Запись обновлена.")


@app.get("/photos")
def photos_page(request: Request):
    user = auth.get_current_user(request)
    album = utils.clean_text(request.query_params.get("album", ""), 60)
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    per_page = 40
    with database.db() as conn:
        where = "w.photo != ''"
        params = []
        if album:
            where += " AND w.album = ?"
            params.append(album)
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM wall_posts w WHERE {where}", params
        ).fetchone()["c"]
        photos = conn.execute(
            f"""SELECT w.id, w.photo, w.text, w.album, w.created_at, w.owner_id,
                       u.username, u.avatar,
                       o.username AS owner_username,
                       (SELECT COUNT(*) FROM wall_likes l WHERE l.post_id = w.id) AS likes
                FROM wall_posts w
                JOIN users u ON u.id = w.author_id
                LEFT JOIN users o ON o.id = w.owner_id
                WHERE {where}
                ORDER BY w.id DESC LIMIT ? OFFSET ?""",
            params + [per_page, (page - 1) * per_page],
        ).fetchall()
        albums = conn.execute(
            """SELECT album, COUNT(*) AS c FROM wall_posts
               WHERE photo != '' AND album != '' GROUP BY album ORDER BY album"""
        ).fetchall()
    pages = max(1, (total + per_page - 1) // per_page)
    return render(
        request, "photos.html", user=user, photos=photos, albums=albums,
        album=album, page=page, pages=pages,
    )


# ---------------------------------------------------------------------------
# Регистрация, вход, профиль, настройки
# ---------------------------------------------------------------------------


@app.get("/login")
def login_page(request: Request):
    user = auth.get_current_user(request)
    if user is not None:
        return redirect("/")
    return render(
        request,
        "login.html",
        user=user,
        tab="login",
        next_url=_safe_next(request.query_params.get("next", "/")),
    )


@app.post("/login")
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next_url: str = Form("/", alias="next"),
):
    if not security.check_rate(request, "login", 12, 60):
        return redirect("/login", err="Слишком много попыток входа. Подожди минуту.")
    username = username.strip()
    with database.db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
    if row is None or not database.verify_password(password, row["password_hash"]):
        return redirect(
            "/login",
            err="Неверный логин или пароль. В 2007-м такого не было.",
        )
    if row["is_banned"]:
        return redirect("/login", err=row["ban_reason"] or "Аккаунт заблокирован.")
    token = auth.make_token(row["id"])
    response = redirect(_safe_next(next_url), msg=f"С возвращением, {row['username']}!")
    auth.login_response(response, row["id"], request, token=token)
    client_ip = request.client.host if request.client else ""
    with database.db() as conn:
        auth.store_session(
            conn,
            row["id"],
            token,
            client_ip,
            request.headers.get("user-agent", ""),
        )
    return response


@app.get("/register")
def register_page(request: Request):
    user = auth.get_current_user(request)
    if user is not None:
        return redirect("/")
    return render(request, "login.html", user=user, tab="register", next_url="/")


@app.post("/register")
def register_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    password2: str = Form(""),
    next_url: str = Form("/", alias="next"),
):
    if not security.check_rate(request, "register", 4, 3600):
        return redirect("/register", err="Слишком много регистраций с этого IP. Попробуй позже.")
    username = username.strip()
    if not utils.valid_username(username):
        return redirect(
            "/register",
            err="Логин: 3–20 символов, буквы, цифры, дефис или подчёркивание.",
        )
    if len(password) < 4 or len(password) > 64:
        return redirect("/register", err="Пароль должен быть от 4 до 64 символов.")
    if password != password2:
        return redirect("/register", err="Пароли не совпадают. Проверь раскладку.")

    with database.db() as conn:
        exists = conn.execute(
            "SELECT id FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if exists is not None:
            return redirect("/register", err="Такой логин уже занят. Придумай другой.")
        cur = conn.execute(
            """INSERT INTO users
               (username, username_lower, password_hash, avatar, status, rating, theme,
                is_admin, konami_used, created_at, last_seen)
               VALUES (?, ?, ?, '', '', 100, 'classic', 0, 0, ?, ?)""",
            (
                username,
                username.casefold(),
                database.hash_password(password),
                database.now_str(),
                database.now_str(),
            ),
        )
        new_id = cur.lastrowid

    response = redirect(
        "/profile/" + quote(username, safe=""),
        msg="Регистрация прошла. Добро пожаловать в 2007-й!",
    )
    token = auth.make_token(new_id)
    auth.login_response(response, new_id, request, token=token)
    client_ip = request.client.host if request.client else ""
    with database.db() as conn:
        auth.store_session(
            conn,
            new_id,
            token,
            client_ip,
            request.headers.get("user-agent", ""),
        )
    return response


@app.post("/logout")
def logout(request: Request):
    token = request.cookies.get("fludilka_session", "")
    response = auth.logout_response(redirect("/", msg="Вы вышли. Приходите ещё."))
    if token:
        with database.db() as conn:
            auth.destroy_session(conn, token)
    return response


# ---------------------------------------------------------------------------
# Сессии пользователя
# ---------------------------------------------------------------------------


@app.get("/sessions")
def sessions_page(request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        rows = conn.execute(
            """SELECT id, created_at, last_used_at, ip, user_agent
               FROM sessions WHERE user_id = ?
               ORDER BY last_used_at DESC""",
            (user["id"],),
        ).fetchall()
    return render(request, "sessions.html", user=user, sessions=rows)


@app.post("/sessions/{session_id}/revoke")
def revoke_session(session_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        row = conn.execute(
            "SELECT token_hash FROM sessions WHERE id = ? AND user_id = ?",
            (session_id, user["id"]),
        ).fetchone()
        if row is not None:
            conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            # Если отзываем текущую сессию, удаляем куку.
            current_token = request.cookies.get("fludilka_session", "")
            if current_token and auth.hash_token(current_token) == row["token_hash"]:
                response = redirect("/sessions", msg="Сессия отозвана. Вы вышли.")
                return auth.logout_response(response)
    return redirect("/sessions", msg="Сессия отозвана.")


@app.get("/profile")
def my_profile(request: Request, user=Depends(auth.require_user)):
    return redirect("/profile/" + quote(user["username"], safe=""))


@app.get("/profile/{username}")
def profile_page(username: str, request: Request):
    me = auth.get_current_user(request)
    with database.db() as conn:
        profile_user = conn.execute(
            "SELECT * FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if profile_user is None:
            raise HTTPException(status_code=404)
        viewer_id = me["id"] if me else 0
        posts = conn.execute(
            """SELECT w.*, u.username, u.avatar, u.rating AS author_rating,
                      o.username AS owner_username,
                      (SELECT COUNT(*) FROM wall_likes l WHERE l.post_id = w.id) AS likes,
                      EXISTS(SELECT 1 FROM wall_likes l
                             WHERE l.post_id = w.id AND l.user_id = ?) AS liked
               FROM wall_posts w
               JOIN users u ON u.id = w.author_id
               LEFT JOIN users o ON o.id = w.owner_id
               WHERE w.owner_id = ?
               ORDER BY w.id DESC LIMIT 60""",
            (viewer_id, profile_user["id"]),
        ).fetchall()
        # Tags for wall posts
        post_tags = {}
        post_ids = [p["id"] for p in posts]
        if post_ids:
            placeholders = ",".join("?" for _ in post_ids)
            rows = conn.execute(
                f"""SELECT wpt.wall_post_id, t.id, t.name, t.slug
                       FROM wall_post_tags wpt
                       JOIN tags t ON t.id = wpt.tag_id
                       WHERE wpt.wall_post_id IN ({placeholders})""",
                post_ids,
            ).fetchall()
            for r in rows:
                post_tags.setdefault(r["wall_post_id"], []).append(
                    {"id": r["id"], "name": r["name"], "slug": r["slug"]}
                )
        stats = {
            "wall": conn.execute(
                "SELECT COUNT(*) AS c FROM wall_posts WHERE owner_id = ?", (profile_user["id"],)
            ).fetchone()["c"],
            "forum": conn.execute(
                "SELECT COUNT(*) AS c FROM forum_posts WHERE author_id = ?", (profile_user["id"],)
            ).fetchone()["c"],
            "threads": conn.execute(
                "SELECT COUNT(*) AS c FROM forum_threads WHERE author_id = ?", (profile_user["id"],)
            ).fetchone()["c"],
            "photos": conn.execute(
                "SELECT COUNT(*) AS c FROM wall_posts WHERE owner_id = ? AND photo != ''",
                (profile_user["id"],),
            ).fetchone()["c"],
        }
        friends = conn.execute(
            """SELECT u.id, u.username, u.avatar FROM friendships f
               JOIN users u ON u.id = CASE f.user_id WHEN ? THEN f.friend_id ELSE f.user_id END
               WHERE (f.user_id = ? OR f.friend_id = ?) AND f.status = 'accepted'
               ORDER BY u.username LIMIT 12""",
            (profile_user["id"], profile_user["id"], profile_user["id"]),
        ).fetchall()
        friend_count = conn.execute(
            """SELECT COUNT(*) AS c FROM friendships
               WHERE (user_id = ? OR friend_id = ?) AND status = 'accepted'""",
            (profile_user["id"], profile_user["id"]),
        ).fetchone()["c"]
        friend_status = ""
        if me is not None and me["id"] != profile_user["id"]:
            row = conn.execute(
                """SELECT * FROM friendships
                   WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)
                   LIMIT 1""",
                (me["id"], profile_user["id"], profile_user["id"], me["id"]),
            ).fetchone()
            if row is not None:
                if row["status"] == "accepted":
                    friend_status = "friends"
                elif row["user_id"] == me["id"]:
                    friend_status = "outgoing"
                else:
                    friend_status = "incoming"
    is_me = bool(me is not None and me["id"] == profile_user["id"])
    return render(
        request,
        "profile.html",
        user=me,
        profile_user=profile_user,
        posts=posts,
        post_tags=post_tags,
        stats=stats,
        is_me=is_me,
        friends=friends,
        friend_count=friend_count,
        friend_status=friend_status,
    )


@app.get("/friends")
def friends_page(request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        friends = conn.execute(
            """SELECT f.*, u.username, u.avatar,
                      CASE WHEN f.user_id = ? THEN f.friend_id ELSE f.user_id END AS peer_id
               FROM friendships f
               JOIN users u ON u.id = CASE f.user_id WHEN ? THEN f.friend_id ELSE f.user_id END
               WHERE (f.user_id = ? OR f.friend_id = ?) AND f.status = 'accepted'
               ORDER BY u.username""",
            (user["id"], user["id"], user["id"], user["id"]),
        ).fetchall()
        incoming = conn.execute(
            """SELECT f.*, u.username, u.avatar FROM friendships f
               JOIN users u ON u.id = f.user_id
               WHERE f.friend_id = ? AND f.status = 'pending' ORDER BY f.id DESC""",
            (user["id"],),
        ).fetchall()
        outgoing = conn.execute(
            """SELECT f.*, u.username, u.avatar FROM friendships f
               JOIN users u ON u.id = f.friend_id
               WHERE f.user_id = ? AND f.status = 'pending' ORDER BY f.id DESC""",
            (user["id"],),
        ).fetchall()
    return render(
        request, "friends.html", user=user, friends=friends,
        incoming=incoming, outgoing=outgoing,
    )


@app.post("/friends/request/{username}")
def friend_request(username: str, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        target = conn.execute(
            "SELECT id, username FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if target is None or target["id"] == user["id"]:
            raise HTTPException(status_code=404)
        existing = conn.execute(
            """SELECT * FROM friendships
               WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)
               LIMIT 1""",
            (user["id"], target["id"], target["id"], user["id"]),
        ).fetchone()
        if existing is not None:
            if existing["status"] == "accepted":
                return redirect(f"/profile/{quote(target['username'], safe='')}", msg="Вы уже друзья.")
            if existing["user_id"] == target["id"]:
                conn.execute(
                    "UPDATE friendships SET status = 'accepted' WHERE id = ?", (existing["id"],)
                )
                database.notify(
                    conn, target["id"], user["id"], "friend",
                    f"{user['username']} принял заявку в друзья",
                    f"/profile/{quote(user['username'], safe='')}",
                )
                return redirect(f"/profile/{quote(target['username'], safe='')}", msg="Заявка принята. Теперь вы друзья.")
            return redirect(f"/profile/{quote(target['username'], safe='')}", msg="Заявка уже отправлена.")
        conn.execute(
            "INSERT INTO friendships (user_id, friend_id, status, created_at) VALUES (?, ?, 'pending', ?)",
            (user["id"], target["id"], database.now_str()),
        )
        database.notify(
            conn, target["id"], user["id"], "friend",
            f"{user['username']} хочет добавить тебя в друзья",
            "/friends",
        )
    return redirect(f"/profile/{quote(target['username'], safe='')}", msg="Заявка в друзья отправлена.")


@app.post("/friends/accept/{friendship_id}")
def friend_accept(friendship_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        row = conn.execute(
            "SELECT * FROM friendships WHERE id = ? AND friend_id = ? AND status = 'pending'",
            (friendship_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404)
        conn.execute("UPDATE friendships SET status = 'accepted' WHERE id = ?", (friendship_id,))
        requester = conn.execute(
            "SELECT username FROM users WHERE id = ?", (row["user_id"],)
        ).fetchone()
        database.notify(
            conn, row["user_id"], user["id"], "friend",
            f"{user['username']} принял заявку в друзья",
            f"/profile/{quote(user['username'], safe='')}",
        )
    return redirect("/friends", msg=f"Теперь вы друзья с {requester['username']}.")


@app.post("/friends/remove/{username}")
def friend_remove(username: str, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        target = conn.execute(
            "SELECT id FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404)
        conn.execute(
            """DELETE FROM friendships
               WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)""",
            (user["id"], target["id"], target["id"], user["id"]),
        )
    return redirect("/friends", msg="Пользователь удалён из друзей.")


# ---------------------------------------------------------------------------
# Игнор пользователей
# ---------------------------------------------------------------------------


@app.get("/ignores")
def ignores_page(request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        ignored = conn.execute(
            """SELECT u.id, u.username, u.avatar, i.created_at
               FROM user_ignores i
               JOIN users u ON u.id = i.ignored_id
               WHERE i.user_id = ?
               ORDER BY i.id DESC""",
            (user["id"],),
        ).fetchall()
    return render(request, "ignores.html", user=user, ignored=ignored)


@app.post("/ignores/{username}")
def ignore_user(username: str, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        target = conn.execute(
            "SELECT id FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if target is None or target["id"] == user["id"]:
            raise HTTPException(status_code=404)
        conn.execute(
            """INSERT OR IGNORE INTO user_ignores (user_id, ignored_id, created_at)
               VALUES (?, ?, ?)""",
            (user["id"], target["id"], database.now_str()),
        )
    return redirect("/ignores", msg=f"Пользователь {username} добавлен в игнор.")


@app.post("/ignores/{username}/remove")
def unignore_user(username: str, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        target = conn.execute(
            "SELECT id FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404)
        conn.execute(
            """DELETE FROM user_ignores
               WHERE user_id = ? AND ignored_id = ?""",
            (user["id"], target["id"]),
        )
    return redirect("/ignores", msg=f"Пользователь {username} удалён из игнора.")


@app.get("/settings")
def settings_page(request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        stats = _site_stats(conn)
    return render(request, "settings.html", user=user, stats=stats)


@app.post("/settings")
def settings_save(
    request: Request,
    status: str = Form(""),
    theme: str = Form("classic"),
    user=Depends(auth.require_user),
):
    status = utils.clean_text(status, 140)
    if theme not in THEMES:
        theme = "classic"
    with database.db() as conn:
        conn.execute(
            "UPDATE users SET status = ?, theme = ? WHERE id = ?",
            (status, theme, user["id"]),
        )
    return redirect("/settings", msg="Настройки сохранены.")


@app.post("/settings/avatar")
async def settings_avatar(
    request: Request,
    file: UploadFile = File(...),
    user=Depends(auth.require_user),
):
    data = await file.read()
    try:
        url = utils.save_image_upload(
            data,
            "avatars",
            file.filename or "avatar.png",
            max_bytes=6 * 1024 * 1024,
            max_size=(240, 240),
            quality=84,
            square=True,
        )
    except ValueError as exc:
        return redirect("/settings", err=str(exc))
    old_avatar = user["avatar"]
    with database.db() as conn:
        conn.execute("UPDATE users SET avatar = ? WHERE id = ?", (url, user["id"]))
    if old_avatar:
        utils.remove_upload(old_avatar)
    return redirect("/settings", msg="Аватарка обновлена. Почти как в 2007-м.")


@app.post("/settings/password")
def settings_password(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    new_password2: str = Form(""),
    user=Depends(auth.require_user),
):
    if not database.verify_password(current_password, user["password_hash"]):
        return redirect("/settings", err="Текущий пароль неверный.")
    if len(new_password) < 4 or len(new_password) > 64:
        return redirect("/settings", err="Новый пароль должен быть от 4 до 64 символов.")
    if new_password != new_password2:
        return redirect("/settings", err="Новые пароли не совпадают.")
    with database.db() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (database.hash_password(new_password), user["id"]),
        )
    return redirect("/settings", msg="Пароль изменён.")


# ---------------------------------------------------------------------------
# JSON API: статус, тема, граффити, голос, Konami
# ---------------------------------------------------------------------------


async def _json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


@app.post("/api/status")
async def api_status(request: Request, user=Depends(auth.require_user)):
    data = await _json_body(request)
    status = utils.clean_text(data.get("status", ""), 140)
    with database.db() as conn:
        conn.execute("UPDATE users SET status = ? WHERE id = ?", (status, user["id"]))
    return {"ok": True, "status": status}


@app.post("/api/theme")
async def api_theme(request: Request):
    user = auth.get_current_user(request)
    data = await _json_body(request)
    theme = data.get("theme")
    if theme not in THEMES:
        return JSONResponse({"ok": False, "error": "Неизвестная тема"}, status_code=400)
    if user is not None:
        with database.db() as conn:
            conn.execute("UPDATE users SET theme = ? WHERE id = ?", (theme, user["id"]))
    return {"ok": True, "theme": theme}


@app.post("/api/graffiti")
async def api_graffiti(request: Request, file: UploadFile = File(...), user=Depends(auth.require_user)):
    if not security.check_rate(request, "graffiti", 12, 600):
        return JSONResponse({"ok": False, "error": "Слишком часто. Подожди немного."}, status_code=429)
    data = await file.read()
    try:
        url = utils.save_image_upload(
            data,
            "graffiti",
            file.filename or "graffiti.png",
            max_bytes=6 * 1024 * 1024,
            max_size=(400, 200),
            quality=86,
        )
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return {"ok": True, "url": url}


@app.post("/api/voice")
async def api_voice(request: Request, file: UploadFile = File(...), user=Depends(auth.require_user)):
    if not security.check_rate(request, "voice", 12, 600):
        return JSONResponse({"ok": False, "error": "Слишком часто. Подожди немного."}, status_code=429)
    data = await file.read()
    try:
        url = utils.save_upload(
            data,
            "audio",
            {"wav", "webm", "ogg", "mp3"},
            file.filename or "voice.wav",
            12 * 1024 * 1024,
        )
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return {"ok": True, "url": url}


@app.post("/api/wall/{post_id}/like")
def api_wall_like(post_id: int, request: Request, user=Depends(auth.require_user)):
    if not security.check_rate(request, "like", 90, 60):
        return JSONResponse({"ok": False, "error": "Слишком часто. Подожди немного."}, status_code=429)
    with database.db() as conn:
        post = conn.execute("SELECT id, author_id FROM wall_posts WHERE id = ?", (post_id,)).fetchone()
        if post is None:
            raise HTTPException(status_code=404)
        existing = conn.execute(
            "SELECT 1 FROM wall_likes WHERE post_id = ? AND user_id = ?",
            (post_id, user["id"]),
        ).fetchone()
        if existing:
            conn.execute(
                "DELETE FROM wall_likes WHERE post_id = ? AND user_id = ?",
                (post_id, user["id"]),
            )
            liked = False
        else:
            conn.execute(
                "INSERT INTO wall_likes (post_id, user_id, created_at) VALUES (?, ?, ?)",
                (post_id, user["id"], database.now_str()),
            )
            liked = True
            database.notify(
                conn,
                post["author_id"],
                user["id"],
                "like",
                f"{user['username']} поставил лайк твоей записи",
                f"/#wall-{post_id}",
            )
        likes = conn.execute(
            "SELECT COUNT(*) AS c FROM wall_likes WHERE post_id = ?", (post_id,)
        ).fetchone()["c"]
    return {"ok": True, "liked": liked, "likes": likes}


@app.post("/api/konami")
def api_konami(request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        row = conn.execute(
            "SELECT konami_used, rating FROM users WHERE id = ?", (user["id"],)
        ).fetchone()
        if row["konami_used"]:
            return {
                "ok": True,
                "already": True,
                "rating": row["rating"],
                "message": "Код уже был активирован. Бункер ждёт тебя.",
                "url": "/forum/s/bunker",
            }
        new_rating = row["rating"] + 50
        conn.execute(
            "UPDATE users SET konami_used = 1, rating = ? WHERE id = ?",
            (new_rating, user["id"]),
        )
    return {
        "ok": True,
        "already": False,
        "rating": new_rating,
        "message": "Konami-код принят! +50 к рейтингу и доступ в «Бункер админа».",
        "url": "/forum/s/bunker",
    }


# ---------------------------------------------------------------------------
# Форум
# ---------------------------------------------------------------------------


@app.get("/forum")
def forum_index(request: Request):
    user = auth.get_current_user(request)
    hidden = _hidden_ok(user)
    with database.db() as conn:
        sections = conn.execute(
            """SELECT s.*,
                      (SELECT COUNT(*) FROM forum_threads t WHERE t.section_id = s.id) AS threads_count,
                      (SELECT COUNT(*) FROM forum_posts p
                        JOIN forum_threads t2 ON t2.id = p.thread_id
                        WHERE t2.section_id = s.id) AS posts_count,
                      (SELECT MAX(t3.bumped_at) FROM forum_threads t3 WHERE t3.section_id = s.id) AS last_activity
               FROM forum_sections s
               WHERE s.is_hidden = 0 OR ?
               ORDER BY s.sort_order, s.id""",
            (1 if hidden else 0,),
        ).fetchall()
        recent = conn.execute(
            """SELECT t.id, t.title, t.bumped_at, t.views, u.username,
                      s.title AS section_title, s.slug AS section_slug
               FROM forum_threads t
               JOIN users u ON u.id = t.author_id
               JOIN forum_sections s ON s.id = t.section_id
               WHERE s.is_hidden = 0 OR ?
               ORDER BY t.bumped_at DESC LIMIT 8""",
            (1 if hidden else 0,),
        ).fetchall()
        new_posts = 0
        if user is not None:
            seen = user["last_forum_seen"] or ""
            if seen:
                new_posts = conn.execute(
                    """SELECT COUNT(*) AS c FROM forum_posts p
                       JOIN forum_threads t ON t.id = p.thread_id
                       JOIN forum_sections s ON s.id = t.section_id
                       WHERE p.created_at > ? AND (s.is_hidden = 0 OR ?)""",
                    (seen, 1 if hidden else 0),
                ).fetchone()["c"]
    return render(
        request, "forum.html", user=user, sections=sections, recent=recent,
        new_posts=new_posts,
    )


@app.get("/forum/s/{slug}")
def forum_section(slug: str, request: Request):
    user = auth.get_current_user(request)
    hidden = _hidden_ok(user)
    seen = (user["last_forum_seen"] or "") if user is not None else ""
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    per_page = 40
    with database.db() as conn:
        section = conn.execute(
            "SELECT * FROM forum_sections WHERE slug = ?", (slug,)
        ).fetchone()
        if section is None or (section["is_hidden"] and not hidden):
            raise HTTPException(status_code=404)
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM forum_threads WHERE section_id = ?",
            (section["id"],),
        ).fetchone()["c"]
        threads = conn.execute(
            """SELECT t.*, u.username, u.avatar,
                      MAX((SELECT COUNT(*) FROM forum_posts p WHERE p.thread_id = t.id) - 1, 0) AS replies,
                      (SELECT COUNT(*) FROM forum_posts p4
                        WHERE p4.thread_id = t.id AND p4.created_at > ?) AS new_posts,
                      (SELECT u2.username FROM forum_posts p2 JOIN users u2 ON u2.id = p2.author_id
                        WHERE p2.thread_id = t.id ORDER BY p2.id DESC LIMIT 1) AS last_author,
                      (SELECT p3.created_at FROM forum_posts p3
                        WHERE p3.thread_id = t.id ORDER BY p3.id DESC LIMIT 1) AS last_post_at
               FROM forum_threads t
               JOIN users u ON u.id = t.author_id
               WHERE t.section_id = ?
               ORDER BY t.is_pinned DESC, t.bumped_at DESC LIMIT ? OFFSET ?""",
            (seen, section["id"], per_page, (page - 1) * per_page),
        ).fetchall()
    pages = max(1, (total + per_page - 1) // per_page)
    return render(
        request, "forum.html", user=user, section=section, threads=threads,
        page=page, pages=pages,
    )


@app.post("/forum/s/{slug}/new")
def forum_new_thread(
    slug: str,
    request: Request,
    title: str = Form(""),
    text: str = Form(""),
    user=Depends(auth.require_user),
):
    if not security.check_rate(request, "forum_new", 6, 300):
        return redirect("/forum/s/" + quote(slug, safe=""), err="Слишком часто создаёшь темы. Подожди.")
    title = utils.clean_text(title, 120)
    text = utils.clean_text(text, 20000)
    back = "/forum/s/" + quote(slug, safe="")
    if len(title) < 3:
        return redirect(back, err="Заголовок темы — минимум 3 символа.")
    if not text:
        return redirect(back, err="Первое сообщение не может быть пустым.")

    hidden = _hidden_ok(user)
    with database.db() as conn:
        section = conn.execute(
            "SELECT * FROM forum_sections WHERE slug = ?", (slug,)
        ).fetchone()
        if section is None or (section["is_hidden"] and not hidden):
            raise HTTPException(status_code=404)
        now = database.now_str()
        cur = conn.execute(
            "INSERT INTO forum_threads (section_id, author_id, title, is_pinned, views, created_at, bumped_at) "
            "VALUES (?, ?, ?, 0, 0, ?, ?)",
            (section["id"], user["id"], title, now, now),
        )
        thread_id = cur.lastrowid
        post_cur = conn.execute(
            "INSERT INTO forum_posts (thread_id, author_id, text, created_at) VALUES (?, ?, ?, ?)",
            (thread_id, user["id"], text, now),
        )
        post_id = post_cur.lastrowid
        conn.execute("UPDATE users SET rating = rating + 1 WHERE id = ?", (user["id"],))
        _notify_mentions(conn, text, user["id"], f"/forum/thread/{thread_id}#post-{post_id}")
    return redirect(f"/forum/thread/{thread_id}#post-{post_id}", msg="Тема создана.")


@app.get("/forum/thread/{thread_id}")
def forum_thread(thread_id: int, request: Request):
    user = auth.get_current_user(request)
    hidden = _hidden_ok(user)
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    per_page = 40
    with database.db() as conn:
        thread = conn.execute(
            """SELECT t.*, s.title AS section_title, s.slug AS section_slug, s.is_hidden,
                      u.username AS author_name
               FROM forum_threads t
               JOIN forum_sections s ON s.id = t.section_id
               JOIN users u ON u.id = t.author_id
               WHERE t.id = ?""",
            (thread_id,),
        ).fetchone()
        if thread is None or (thread["is_hidden"] and not hidden):
            raise HTTPException(status_code=404)
        conn.execute("UPDATE forum_threads SET views = views + 1 WHERE id = ?", (thread_id,))
        thread = conn.execute(
            """SELECT t.*, s.title AS section_title, s.slug AS section_slug, s.is_hidden,
                      u.username AS author_name
               FROM forum_threads t
               JOIN forum_sections s ON s.id = t.section_id
               JOIN users u ON u.id = t.author_id
               WHERE t.id = ?""",
            (thread_id,),
        ).fetchone()
        total_posts = conn.execute(
            "SELECT COUNT(*) AS c FROM forum_posts WHERE thread_id = ?", (thread_id,)
        ).fetchone()["c"]
        posts = conn.execute(
            """SELECT p.*, u.username, u.avatar, u.rating, u.is_admin
               FROM forum_posts p JOIN users u ON u.id = p.author_id
               WHERE p.thread_id = ? ORDER BY p.id ASC LIMIT ? OFFSET ?""",
            (thread_id, per_page, (page - 1) * per_page),
        ).fetchall()
        if user is not None:
            conn.execute(
                "UPDATE users SET last_forum_seen = ? WHERE id = ?",
                (database.now_str(), user["id"]),
            )
            # Reactions for each post
            post_ids = [p["id"] for p in posts]
            reactions = {}
            if post_ids:
                placeholders = ",".join("?" for _ in post_ids)
                rows = conn.execute(
                    f"""SELECT post_id, emoji, COUNT(*) AS c
                           FROM forum_reactions
                           WHERE post_id IN ({placeholders})
                           GROUP BY post_id, emoji""",
                    post_ids,
                ).fetchall()
                for r in rows:
                    reactions.setdefault(r["post_id"], {})[r["emoji"]] = r["c"]
                # User's own reactions
                my_rows = conn.execute(
                    f"""SELECT post_id, emoji FROM forum_reactions
                           WHERE post_id IN ({placeholders}) AND user_id = ?""",
                    [*post_ids, user["id"]],
                ).fetchall()
                my_reactions = {}
                for r in my_rows:
                    my_reactions.setdefault(r["post_id"], set()).add(r["emoji"])
            else:
                my_reactions = {}
            # Subscription status
            subscribed = conn.execute(
                "SELECT 1 FROM topic_subscriptions WHERE thread_id = ? AND user_id = ?",
                (thread_id, user["id"]),
            ).fetchone() is not None
        else:
            reactions = {}
            my_reactions = {}
            subscribed = False
        # Tags for each post
        post_tags = {}
        for p in posts:
            post_tags[p["id"]] = database.get_tags_for_forum_post(conn, p["id"])
    pages = max(1, (total_posts + per_page - 1) // per_page)
    return render(
        request, "thread.html", user=user, thread=thread, posts=posts,
        page=page, pages=pages, total_posts=total_posts,
        reactions=reactions, my_reactions=my_reactions, subscribed=subscribed,
        post_tags=post_tags,
    )


@app.post("/forum/thread/{thread_id}/reply")
async def forum_reply(
    thread_id: int,
    request: Request,
    text: str = Form(""),
    photo: UploadFile | None = File(None),
    user=Depends(auth.require_user),
):
    if not security.check_rate(request, "forum_reply", 15, 300):
        return redirect(f"/forum/thread/{thread_id}", err="Слишком часто отвечаешь. Подожди немного.")
    text = utils.clean_text(text, 20000)
    back = f"/forum/thread/{thread_id}"
    if not text and not (photo is not None and photo.filename):
        return redirect(back, err="Пустое сообщение не отправится.")

    hidden = _hidden_ok(user)
    with database.db() as conn:
        thread = conn.execute(
            """SELECT t.*, s.is_hidden FROM forum_threads t
               JOIN forum_sections s ON s.id = t.section_id WHERE t.id = ?""",
            (thread_id,),
        ).fetchone()
        if thread is None or (thread["is_hidden"] and not hidden):
            raise HTTPException(status_code=404)
        if thread["is_closed"] and not user["is_admin"]:
            return redirect(back, err="Тема закрыта. Новые ответы запрещены.")
        now = database.now_str()
        photo_url = ""
        if photo is not None and photo.filename:
            data = await photo.read()
            try:
                photo_url = utils.save_image_upload(
                    data,
                    "photos",
                    photo.filename or "photo.jpg",
                    max_bytes=12 * 1024 * 1024,
                    max_size=(1600, 1600),
                    quality=82,
                )
            except ValueError as exc:
                return redirect(back, err=str(exc))
        cur = conn.execute(
            "INSERT INTO forum_posts (thread_id, author_id, text, photo, created_at) VALUES (?, ?, ?, ?, ?)",
            (thread_id, user["id"], text, photo_url, now),
        )
        post_id = cur.lastrowid
        conn.execute("UPDATE forum_threads SET bumped_at = ? WHERE id = ?", (now, thread_id))
        conn.execute("UPDATE users SET rating = rating + 1 WHERE id = ?", (user["id"],))
        database.notify(
            conn,
            thread["author_id"],
            user["id"],
            "forum_reply",
            f"{user['username']} ответил в теме «{thread['title']}»",
            f"{back}#post-{post_id}",
        )
        _notify_refs(conn, text, user["id"], thread_id)
        _notify_mentions(conn, text, user["id"], f"{back}#post-{post_id}")
        database.save_tags_for_entity(conn, "forum", post_id, text)
    return redirect(f"{back}#post-{post_id}", msg="Ответ добавлен, тема поднята.")


@app.get("/forum/post/{post_id}/edit")
def forum_post_edit_page(post_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        post = conn.execute(
            """SELECT p.*, u.username, t.title AS thread_title, s.is_hidden
               FROM forum_posts p JOIN users u ON u.id = p.author_id
               JOIN forum_threads t ON t.id = p.thread_id
               JOIN forum_sections s ON s.id = t.section_id
               WHERE p.id = ?""",
            (post_id,),
        ).fetchone()
    if post is None or (post["is_hidden"] and not _hidden_ok(user)):
        raise HTTPException(status_code=404)
    if post["author_id"] != user["id"] and not user["is_admin"]:
        raise HTTPException(status_code=403)
    return render(request, "edit.html", user=user, kind="forum_post", item=post)


@app.post("/forum/post/{post_id}/edit")
def forum_post_edit_save(
    post_id: int,
    request: Request,
    text: str = Form(""),
    user=Depends(auth.require_user),
):
    text = utils.clean_text(text, 20000)
    if not text:
        return redirect(f"/forum/post/{post_id}/edit", err="Сообщение не может быть пустым.")
    with database.db() as conn:
        post = conn.execute("SELECT * FROM forum_posts WHERE id = ?", (post_id,)).fetchone()
        if post is None:
            raise HTTPException(status_code=404)
        if post["author_id"] != user["id"] and not user["is_admin"]:
            raise HTTPException(status_code=403)
        conn.execute(
            "UPDATE forum_posts SET text = ?, edited_at = ? WHERE id = ?",
            (text, database.now_str(), post_id),
        )
        conn.execute(
            """INSERT INTO post_edit_history
               (post_type, post_id, old_text, new_text, edited_by, edited_at)
               VALUES ('forum', ?, ?, ?, ?, ?)""",
            (post_id, post["text"], text, user["id"], database.now_str()),
        )
    return redirect(f"/forum/thread/{post['thread_id']}#post-{post_id}", msg="Сообщение обновлено.")


@app.post("/forum/post/{post_id}/delete")
def forum_post_delete(post_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        post = conn.execute(
            """SELECT p.*, s.is_hidden FROM forum_posts p
               JOIN forum_threads t ON t.id = p.thread_id
               JOIN forum_sections s ON s.id = t.section_id WHERE p.id = ?""",
            (post_id,),
        ).fetchone()
        if post is None or (post["is_hidden"] and not _hidden_ok(user)):
            raise HTTPException(status_code=404)
        if post["author_id"] != user["id"] and not user["is_admin"]:
            return redirect(f"/forum/thread/{post['thread_id']}", err="Чужое сообщение удалять нельзя.")
        thread_id = post["thread_id"]
        conn.execute("DELETE FROM forum_posts WHERE id = ?", (post_id,))
        left = conn.execute(
            "SELECT COUNT(*) AS c FROM forum_posts WHERE thread_id = ?", (thread_id,)
        ).fetchone()["c"]
        if left == 0:
            conn.execute("DELETE FROM forum_threads WHERE id = ?", (thread_id,))
            return redirect("/forum", msg="Сообщение и опустевшая тема удалены.")
    return redirect(f"/forum/thread/{thread_id}", msg="Сообщение удалено.")


@app.post("/forum/post/{post_id}/react")
def forum_react(post_id: int, request: Request, user=Depends(auth.require_user)):
    emoji = utils.clean_text(request.form.get("emoji", ""), 10) or "❤"
    with database.db() as conn:
        post = conn.execute(
            "SELECT id, thread_id FROM forum_posts WHERE id = ?", (post_id,)
        ).fetchone()
        if post is None:
            raise HTTPException(status_code=404)
        existing = conn.execute(
            """SELECT id FROM forum_reactions
               WHERE post_id = ? AND user_id = ? AND emoji = ?""",
            (post_id, user["id"], emoji),
        ).fetchone()
        if existing is not None:
            conn.execute(
                "DELETE FROM forum_reactions WHERE id = ?", (existing["id"],)
            )
            action = "removed"
        else:
            conn.execute(
                """INSERT INTO forum_reactions (post_id, user_id, emoji, created_at)
                   VALUES (?, ?, ?, ?)""",
                (post_id, user["id"], emoji, database.now_str()),
            )
            action = "added"
    # Notify post author
    with database.db() as conn:
        post_owner = conn.execute(
            "SELECT author_id FROM forum_posts WHERE id = ?", (post_id,)
        ).fetchone()
        if post_owner and post_owner["author_id"] != user["id"]:
            database.notify(
                conn,
                post_owner["author_id"],
                user["id"],
                "reaction",
                f"{user['username']} отреагировал на ваше сообщение {emoji}",
                f"/forum/thread/{post['thread_id']}#post-{post_id}",
            )
    return {"ok": True, "action": action, "emoji": emoji}


@app.get("/forum/thread/{thread_id}/subscribe")
def subscribe_thread(thread_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        thread = conn.execute(
            "SELECT id FROM forum_threads WHERE id = ?", (thread_id,)
        ).fetchone()
        if thread is None:
            raise HTTPException(status_code=404)
        conn.execute(
            """INSERT OR IGNORE INTO topic_subscriptions (thread_id, user_id, created_at)
               VALUES (?, ?, ?)""",
            (thread_id, user["id"], database.now_str()),
        )
    return redirect(f"/forum/thread/{thread_id}", msg="Подписка оформлена. Придёт уведомление о новых ответах.")


@app.get("/forum/thread/{thread_id}/unsubscribe")
def unsubscribe_thread(thread_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        conn.execute(
            """DELETE FROM topic_subscriptions
               WHERE thread_id = ? AND user_id = ?""",
            (thread_id, user["id"]),
        )
    return redirect(f"/forum/thread/{thread_id}", msg="Подписка отменена.")


@app.get("/forum/thread/{thread_id}/edit")
def forum_thread_edit_page(thread_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        thread = conn.execute(
            """SELECT t.*, s.is_hidden FROM forum_threads t
               JOIN forum_sections s ON s.id = t.section_id WHERE t.id = ?""",
            (thread_id,),
        ).fetchone()
    if thread is None or (thread["is_hidden"] and not _hidden_ok(user)):
        raise HTTPException(status_code=404)
    if thread["author_id"] != user["id"] and not user["is_admin"]:
        raise HTTPException(status_code=403)
    return render(request, "edit.html", user=user, kind="thread", item=thread)


@app.post("/forum/thread/{thread_id}/edit")
def forum_thread_edit_save(
    thread_id: int,
    request: Request,
    title: str = Form(""),
    user=Depends(auth.require_user),
):
    title = utils.clean_text(title, 120)
    if len(title) < 3:
        return redirect(f"/forum/thread/{thread_id}/edit", err="Заголовок — минимум 3 символа.")
    with database.db() as conn:
        thread = conn.execute("SELECT * FROM forum_threads WHERE id = ?", (thread_id,)).fetchone()
        if thread is None:
            raise HTTPException(status_code=404)
        if thread["author_id"] != user["id"] and not user["is_admin"]:
            raise HTTPException(status_code=403)
        conn.execute("UPDATE forum_threads SET title = ? WHERE id = ?", (title, thread_id))
    return redirect(f"/forum/thread/{thread_id}", msg="Заголовок темы обновлён.")


# ---------------------------------------------------------------------------
# Уведомления, жалобы и админка
# ---------------------------------------------------------------------------


@app.get("/notifications")
def notifications_page(request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        notes = conn.execute(
            """SELECT n.*, u.username AS actor_name, u.avatar AS actor_avatar
               FROM notifications n LEFT JOIN users u ON u.id = n.actor_id
               WHERE n.user_id = ? ORDER BY n.id DESC LIMIT 100""",
            (user["id"],),
        ).fetchall()
        conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
    return render(request, "notifications.html", user=user, notes=notes)


@app.post("/notifications/read")
def notifications_read(request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
    return redirect("/notifications", msg="Все уведомления прочитаны.")


@app.post("/report")
def report_content(
    request: Request,
    target_type: str = Form(""),
    target_id: int = Form(0),
    reason: str = Form(""),
    user=Depends(auth.require_user),
):
    if not security.check_rate(request, "report", 10, 3600):
        return redirect("/", err="Слишком много жалоб. Подожди немного.")
    target_type = target_type if target_type in ("wall", "forum_post", "forum_thread") else ""
    reason = utils.clean_text(reason, 500)
    if not target_type or not target_id or not reason:
        return redirect("/", err="Опиши, что не так, и попробуй снова.")
    with database.db() as conn:
        conn.execute(
            "INSERT INTO reports (reporter_id, target_type, target_id, reason, status, created_at) "
            "VALUES (?, ?, ?, ?, 'open', ?)",
            (user["id"], target_type, target_id, reason, database.now_str()),
        )
        admins = conn.execute("SELECT id FROM users WHERE is_admin = 1").fetchall()
        for admin in admins:
            database.notify(
                conn, admin["id"], user["id"], "report",
                f"Новая жалоба от {user['username']}", "/admin#reports",
            )
    return redirect("/", msg="Жалоба отправлена админу. Спасибо за бдительность.")


@app.get("/admin")
def admin_page(request: Request, user=Depends(auth.require_admin)):
    with database.db() as conn:
        stats = _site_stats(conn)
        reports = conn.execute(
            """SELECT r.*, u.username AS reporter_name
               FROM reports r JOIN users u ON u.id = r.reporter_id
               WHERE r.status = 'open' ORDER BY r.id DESC LIMIT 100"""
        ).fetchall()
        users = conn.execute(
            """SELECT id, username, rating, is_admin, is_banned, created_at, last_seen
               FROM users ORDER BY id DESC LIMIT 100"""
        ).fetchall()
        threads = conn.execute(
            """SELECT t.id, t.title, t.is_pinned, t.is_closed, u.username
               FROM forum_threads t JOIN users u ON u.id = t.author_id
               ORDER BY t.id DESC LIMIT 80"""
        ).fetchall()
        audit = conn.execute(
            """SELECT a.*, u.username AS admin_name
               FROM admin_audit_log a
               LEFT JOIN users u ON u.id = a.admin_id
               ORDER BY a.id DESC LIMIT 100"""
        ).fetchall()
    return render(
        request, "admin.html", user=user, stats=stats, reports=reports,
        users=users, threads=threads, audit=audit, health=maintenance.disk_health(),
    )


@app.post("/admin/user/{user_id}/ban")
def admin_ban_user(
    user_id: int,
    request: Request,
    reason: str = Form(""),
    user=Depends(auth.require_admin),
):
    if user_id == user["id"]:
        return redirect("/admin", err="Себя банить не надо.")
    reason = utils.clean_text(reason, 200) or "Нарушение правил Флудилки."
    client_ip = request.client.host if request.client else ""
    with database.db() as conn:
        conn.execute(
            "UPDATE users SET is_banned = 1, ban_reason = ? WHERE id = ?",
            (reason, user_id),
        )
        database.audit_log(
            conn, user["id"], "ban", "user", user_id,
            f"reason={reason}", client_ip,
        )
        for wh in database.get_active_webhooks(conn, "ban"):
            database.send_webhook(
                wh["url"],
                {"event": "ban", "admin": user["username"], "user_id": user_id, "reason": reason},
            )
    return redirect("/admin", msg="Пользователь забанен.")


@app.post("/admin/user/{user_id}/unban")
def admin_unban_user(user_id: int, request: Request, user=Depends(auth.require_admin)):
    client_ip = request.client.host if request.client else ""
    with database.db() as conn:
        conn.execute(
            "UPDATE users SET is_banned = 0, ban_reason = '' WHERE id = ?", (user_id,)
        )
        database.audit_log(
            conn, user["id"], "unban", "user", user_id,
            "", client_ip,
        )
    return redirect("/admin", msg="Пользователь разбанен.")


@app.post("/admin/forum/thread/{thread_id}/pin")
def admin_pin_thread(thread_id: int, request: Request, user=Depends(auth.require_admin)):
    client_ip = request.client.host if request.client else ""
    with database.db() as conn:
        conn.execute(
            "UPDATE forum_threads SET is_pinned = CASE is_pinned WHEN 0 THEN 1 ELSE 0 END WHERE id = ?",
            (thread_id,),
        )
        database.audit_log(
            conn, user["id"], "pin_thread", "thread", thread_id,
            "", client_ip,
        )
    return redirect("/admin", msg="Закрепление темы переключено.")


@app.post("/admin/forum/thread/{thread_id}/close")
def admin_close_thread(thread_id: int, request: Request, user=Depends(auth.require_admin)):
    client_ip = request.client.host if request.client else ""
    with database.db() as conn:
        conn.execute(
            "UPDATE forum_threads SET is_closed = CASE is_closed WHEN 0 THEN 1 ELSE 0 END WHERE id = ?",
            (thread_id,),
        )
        database.audit_log(
            conn, user["id"], "close_thread", "thread", thread_id,
            "", client_ip,
        )
    return redirect("/admin", msg="Закрытие темы переключено.")


@app.post("/admin/forum/thread/{thread_id}/delete")
def admin_delete_thread(thread_id: int, request: Request, user=Depends(auth.require_admin)):
    client_ip = request.client.host if request.client else ""
    with database.db() as conn:
        conn.execute("DELETE FROM forum_threads WHERE id = ?", (thread_id,))
        database.audit_log(
            conn, user["id"], "delete_thread", "thread", thread_id,
            "", client_ip,
        )
    return redirect("/admin", msg="Тема удалена.")


@app.post("/admin/report/{report_id}/resolve")
def admin_resolve_report(report_id: int, request: Request, user=Depends(auth.require_admin)):
    client_ip = request.client.host if request.client else ""
    with database.db() as conn:
        report = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        conn.execute("UPDATE reports SET status = 'closed' WHERE id = ?", (report_id,))
        database.audit_log(
            conn, user["id"], "resolve_report", "report", report_id,
            "", client_ip,
        )
        if report:
            for wh in database.get_active_webhooks(conn, "report"):
                database.send_webhook(
                    wh["url"],
                    {"event": "report_resolved", "admin": user["username"], "report_id": report_id,
                     "target_type": report["target_type"], "target_id": report["target_id"]},
                )
    return redirect("/admin#reports", msg="Жалоба закрыта.")


# ---------------------------------------------------------------------------
# Опросы
# ---------------------------------------------------------------------------


@app.get("/polls")
def polls_page(request: Request):
    user = auth.get_current_user(request)
    with database.db() as conn:
        rows = conn.execute(
            """SELECT p.*, u.username FROM polls p JOIN users u ON u.id = p.user_id
               ORDER BY p.id DESC LIMIT 50"""
        ).fetchall()
        options = conn.execute(
            """SELECT o.*, (SELECT COUNT(*) FROM poll_votes v WHERE v.option_id = o.id) AS votes
               FROM poll_options o ORDER BY o.poll_id, o.sort_order, o.id"""
        ).fetchall()
        my_votes = {}
        if user is not None:
            my_votes = {
                row["poll_id"]: row["option_id"]
                for row in conn.execute(
                    "SELECT poll_id, option_id FROM poll_votes WHERE user_id = ?", (user["id"],)
                ).fetchall()
            }
    grouped = {}
    for option in options:
        grouped.setdefault(option["poll_id"], []).append(option)
    polls = []
    for row in rows:
        item = dict(row)
        item["options"] = grouped.get(row["id"], [])
        item["my_vote"] = my_votes.get(row["id"])
        item["total_votes"] = sum(option["votes"] for option in item["options"])
        polls.append(item)
    return render(request, "polls.html", user=user, polls=polls)


@app.post("/polls/new")
def poll_create(
    request: Request,
    question: str = Form(""),
    options: str = Form(""),
    user=Depends(auth.require_user),
):
    if not security.check_rate(request, "poll_new", 4, 3600):
        return redirect("/polls", err="Слишком много опросов. Подожди немного.")
    question = utils.clean_text(question, 160)
    option_lines = [utils.clean_text(line, 100) for line in options.splitlines()]
    option_lines = [line for line in option_lines if line][:8]
    if len(question) < 5 or len(option_lines) < 2:
        return redirect("/polls", err="Нужен вопрос и хотя бы два варианта ответа.")
    with database.db() as conn:
        cur = conn.execute(
            "INSERT INTO polls (user_id, question, is_closed, created_at) VALUES (?, ?, 0, ?)",
            (user["id"], question, database.now_str()),
        )
        poll_id = cur.lastrowid
        for index, line in enumerate(option_lines):
            conn.execute(
                "INSERT INTO poll_options (poll_id, text, sort_order) VALUES (?, ?, ?)",
                (poll_id, line, index),
            )
        conn.execute("UPDATE users SET rating = rating + 1 WHERE id = ?", (user["id"],))
    return redirect("/polls", msg="Опрос создан. Посмотрим, что скажет народ.")


@app.post("/polls/{poll_id}/vote")
def poll_vote(
    poll_id: int,
    request: Request,
    option_id: int = Form(0),
    user=Depends(auth.require_user),
):
    with database.db() as conn:
        poll = conn.execute("SELECT * FROM polls WHERE id = ?", (poll_id,)).fetchone()
        if poll is None:
            raise HTTPException(status_code=404)
        if poll["is_closed"]:
            return redirect("/polls", err="Опрос уже закрыт.")
        option = conn.execute(
            "SELECT * FROM poll_options WHERE id = ? AND poll_id = ?", (option_id, poll_id)
        ).fetchone()
        if option is None:
            return redirect("/polls", err="Такого варианта нет.")
        existing = conn.execute(
            "SELECT 1 FROM poll_votes WHERE poll_id = ? AND user_id = ?", (poll_id, user["id"])
        ).fetchone()
        if existing is not None:
            return redirect("/polls", err="Ты уже голосовал в этом опросе.")
        conn.execute(
            "INSERT INTO poll_votes (poll_id, user_id, option_id, created_at) VALUES (?, ?, ?, ?)",
            (poll_id, user["id"], option_id, database.now_str()),
        )
        database.notify(
            conn, poll["user_id"], user["id"], "poll",
            f"{user['username']} проголосовал в твоём опросе",
            "/polls",
        )
    return redirect("/polls", msg="Голос принят.")


@app.post("/polls/{poll_id}/close")
def poll_close(poll_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        poll = conn.execute("SELECT * FROM polls WHERE id = ?", (poll_id,)).fetchone()
        if poll is None:
            raise HTTPException(status_code=404)
        if poll["user_id"] != user["id"] and not user["is_admin"]:
            raise HTTPException(status_code=403)
        conn.execute("UPDATE polls SET is_closed = 1 WHERE id = ?", (poll_id,))
    return redirect("/polls", msg="Опрос закрыт.")


# ---------------------------------------------------------------------------
# Аудиозаписи
# ---------------------------------------------------------------------------


@app.get("/audio")
def audio_page(request: Request):
    user = auth.get_current_user(request)
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    per_page = 50
    with database.db() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM audio_tracks").fetchone()["c"]
        tracks = conn.execute(
            """SELECT a.*, u.username FROM audio_tracks a
               JOIN users u ON u.id = a.user_id
               ORDER BY a.id DESC LIMIT ? OFFSET ?""",
            (per_page, (page - 1) * per_page),
        ).fetchall()
    pages = max(1, (total + per_page - 1) // per_page)
    return render(request, "audio.html", user=user, tracks=tracks, page=page, pages=pages)


@app.post("/audio/upload")
async def audio_upload(
    request: Request,
    artist: str = Form(""),
    title: str = Form(""),
    file: UploadFile = File(...),
    user=Depends(auth.require_user),
):
    if not security.check_rate(request, "audio_upload", 10, 600):
        return redirect("/audio", err="Слишком много загрузок. Подожди немного.")
    artist = utils.clean_text(artist, 80)
    title = utils.clean_text(title, 120)
    if not artist or not title:
        return redirect("/audio", err="Укажи исполнителя и название трека.")
    data = await file.read()
    try:
        url = utils.save_upload(
            data,
            "audio",
            {"mp3", "ogg", "wav"},
            file.filename or "track.mp3",
            20 * 1024 * 1024,
        )
    except ValueError as exc:
        return redirect("/audio", err=str(exc))

    with database.db() as conn:
        conn.execute(
            "INSERT INTO audio_tracks (user_id, artist, title, filename, size, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user["id"], artist, title, url, len(data), database.now_str()),
        )
        conn.execute("UPDATE users SET rating = rating + 1 WHERE id = ?", (user["id"],))
    return redirect("/audio", msg="Трек загружен. Добавляй в плейлист и слушай.")


@app.post("/audio/{track_id}/delete")
def audio_delete(track_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        track = conn.execute("SELECT * FROM audio_tracks WHERE id = ?", (track_id,)).fetchone()
        if track is None:
            raise HTTPException(status_code=404)
        if track["user_id"] != user["id"] and not user["is_admin"]:
            return redirect("/audio", err="Чужой трек удалять нельзя.")
        conn.execute("DELETE FROM audio_tracks WHERE id = ?", (track_id,))
    utils.remove_upload(track["filename"])
    return redirect("/audio", msg="Трек удалён.")


@app.get("/api/audio/tracks")
def api_audio_tracks():
    with database.db() as conn:
        rows = conn.execute(
            """SELECT a.id, a.artist, a.title, a.filename, a.created_at, u.username
               FROM audio_tracks a JOIN users u ON u.id = a.user_id
               ORDER BY a.id DESC LIMIT 100"""
        ).fetchall()
    return {
        "tracks": [
            {
                "id": row["id"],
                "artist": row["artist"],
                "title": row["title"],
                "url": row["filename"],
                "username": row["username"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
    }


# ---------------------------------------------------------------------------
# Поиск, RSS и случайная запись
# ---------------------------------------------------------------------------


def _fts_query(query: str) -> str:
    """Превращает обычную строку в FTS5-запрос: термы через OR для широкого поиска."""
    terms = [t.strip() for t in query.split() if t.strip()]
    if not terms:
        return ""
    escaped = [f'"{t.replace(chr(34), chr(34) + chr(34))}"' for t in terms]
    return " OR ".join(escaped)


@app.get("/tags")
def tags_page(request: Request):
    user = auth.get_current_user(request)
    with database.db() as conn:
        tags = database.get_all_tags(conn)
    return render(request, "tags.html", user=user, tags=tags)


@app.get("/tag/{slug}")
def tag_page(request: Request, slug: str):
    user = auth.get_current_user(request)
    with database.db() as conn:
        tag = conn.execute("SELECT * FROM tags WHERE slug = ?", (slug,)).fetchone()
        if tag is None:
            raise HTTPException(status_code=404)
        wall_posts = get_tag_wall_posts(conn, slug)
        forum_posts = get_tag_forum_posts(conn, slug)
    return render(
        request,
        "tag.html",
        user=user,
        tag=dict(tag),
        wall_posts=wall_posts,
        forum_posts=forum_posts,
    )


@app.get("/api/search/suggest")
def search_suggest(request: Request):
    q = utils.clean_text(request.query_params.get("q", ""), 50)
    suggestions = []
    if len(q) >= 2:
        like = f"%{q}%"
        with database.db() as conn:
            users = conn.execute(
                "SELECT username FROM users WHERE username LIKE ? LIMIT 5",
                (like,),
            ).fetchall()
            tags = conn.execute(
                "SELECT name FROM tags WHERE name LIKE ? LIMIT 5",
                (like,),
            ).fetchall()
            for u in users:
                suggestions.append({"type": "user", "label": u["username"], "url": f"/profile/{u['username']}"})
            for t in tags:
                suggestions.append({"type": "tag", "label": f"#{t['name']}", "url": f"/tag/{t['name'].lower()}"})
    return JSONResponse(suggestions)


@app.get("/search")
def search_page(request: Request):
    user = auth.get_current_user(request)
    query = utils.clean_text(request.query_params.get("q", ""), 100)
    results = {"wall": [], "forum": [], "users": [], "audio": [], "polls": []}
    if query:
        fts = _fts_query(query)
        like = f"%{query}%"
        hidden_ok = 1 if _hidden_ok(user) else 0
        with database.db() as conn:
            use_fts = True
            try:
                conn.execute("SELECT count(*) FROM fts_wall_posts LIMIT 1")
            except sqlite3.OperationalError:
                use_fts = False

            if use_fts and fts:
                results["wall"] = conn.execute(
                    """SELECT w.id, w.text, w.created_at, u.username
                       FROM fts_wall_posts f
                       JOIN wall_posts w ON w.id = f.rowid
                       JOIN users u ON u.id = w.author_id
                       WHERE fts_wall_posts MATCH ?
                       ORDER BY w.id DESC LIMIT 20""",
                    (fts,),
                ).fetchall()
                results["forum"] = conn.execute(
                    """SELECT p.id, p.text, p.created_at, p.thread_id, t.title, u.username
                       FROM fts_forum_posts f
                       JOIN forum_posts p ON p.id = f.rowid
                       JOIN users u ON u.id = p.author_id
                       JOIN forum_threads t ON t.id = p.thread_id
                       JOIN forum_sections s ON s.id = t.section_id
                       WHERE fts_forum_posts MATCH ? AND (s.is_hidden = 0 OR ?)
                       ORDER BY p.id DESC LIMIT 20""",
                    (fts, hidden_ok),
                ).fetchall()
                results["users"] = conn.execute(
                    """SELECT u.id, u.username, u.avatar, u.status FROM fts_users f
                       JOIN users u ON u.id = f.rowid
                       WHERE fts_users MATCH ?
                       ORDER BY u.username LIMIT 20""",
                    (fts,),
                ).fetchall()
                results["audio"] = conn.execute(
                    """SELECT a.id, a.artist, a.title, a.filename, u.username
                       FROM fts_audio_tracks f
                       JOIN audio_tracks a ON a.id = f.rowid
                       JOIN users u ON u.id = a.user_id
                       WHERE fts_audio_tracks MATCH ?
                       ORDER BY a.id DESC LIMIT 20""",
                    (fts,),
                ).fetchall()
                results["polls"] = conn.execute(
                    """SELECT p.* FROM fts_polls f
                       JOIN polls p ON p.id = f.rowid
                       WHERE fts_polls MATCH ?
                       ORDER BY p.id DESC LIMIT 10""",
                    (fts,),
                ).fetchall()
            else:
                results["wall"] = conn.execute(
                    """SELECT w.id, w.text, w.created_at, u.username
                       FROM wall_posts w JOIN users u ON u.id = w.author_id
                       WHERE w.text LIKE ? ORDER BY w.id DESC LIMIT 20""",
                    (like,),
                ).fetchall()
                results["forum"] = conn.execute(
                    """SELECT p.id, p.text, p.created_at, p.thread_id, t.title, u.username
                       FROM forum_posts p JOIN users u ON u.id = p.author_id
                       JOIN forum_threads t ON t.id = p.thread_id
                       JOIN forum_sections s ON s.id = t.section_id
                       WHERE p.text LIKE ? AND (s.is_hidden = 0 OR ?)
                       ORDER BY p.id DESC LIMIT 20""",
                    (like, hidden_ok),
                ).fetchall()
                results["users"] = conn.execute(
                    """SELECT id, username, avatar, status FROM users
                       WHERE username LIKE ? OR status LIKE ? ORDER BY username LIMIT 20""",
                    (like, like),
                ).fetchall()
                results["audio"] = conn.execute(
                    """SELECT a.id, a.artist, a.title, a.filename, u.username
                       FROM audio_tracks a JOIN users u ON u.id = a.user_id
                       WHERE a.artist LIKE ? OR a.title LIKE ? ORDER BY a.id DESC LIMIT 20""",
                    (like, like),
                ).fetchall()
                results["polls"] = conn.execute(
                    "SELECT * FROM polls WHERE question LIKE ? ORDER BY id DESC LIMIT 10",
                    (like,),
                ).fetchall()
    return render(request, "search.html", user=user, query=query, results=results)


@app.get("/random")
def random_post():
    with database.db() as conn:
        row = conn.execute(
            "SELECT id FROM wall_posts ORDER BY RANDOM() LIMIT 1"
        ).fetchone()
    if row is None:
        return redirect("/")
    return redirect(f"/#wall-{row['id']}")


def _rss_document(title: str, link: str, description: str, items: list[str]) -> Response:
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"><channel>'
        f"<title>{xml_escape(title)}</title>"
        f"<link>{xml_escape(link)}</link>"
        f"<description>{xml_escape(description)}</description>"
        + "".join(items)
        + "</channel></rss>"
    )
    return Response(content=body, media_type="application/rss+xml; charset=utf-8")


@app.get("/rss/wall.xml")
def rss_wall(request: Request):
    with database.db() as conn:
        rows = conn.execute(
            """SELECT w.id, w.text, w.created_at, u.username
               FROM wall_posts w JOIN users u ON u.id = w.author_id
               ORDER BY w.id DESC LIMIT 30"""
        ).fetchall()
    base = str(request.base_url).rstrip("/")
    items = []
    for row in rows:
        title = f"{row['username']}: {row['text'][:70] or 'запись на стене'}"
        items.append(
            "<item>"
            f"<title>{xml_escape(title)}</title>"
            f"<link>{xml_escape(base + '/#wall-' + str(row['id']))}</link>"
            f"<guid>{xml_escape(base + '/#wall-' + str(row['id']))}</guid>"
            f"<pubDate>{xml_escape(row['created_at'])}</pubDate>"
            f"<description>{xml_escape(row['text'])}</description>"
            "</item>"
        )
    return _rss_document("Флудилка.su — общая стена", base + "/", "Свежие записи", items)


@app.get("/rss/forum.xml")
def rss_forum(request: Request):
    with database.db() as conn:
        rows = conn.execute(
            """SELECT t.id, t.title, t.bumped_at, u.username, s.title AS section
               FROM forum_threads t JOIN users u ON u.id = t.author_id
               JOIN forum_sections s ON s.id = t.section_id
               WHERE s.is_hidden = 0 ORDER BY t.bumped_at DESC LIMIT 30"""
        ).fetchall()
    base = str(request.base_url).rstrip("/")
    items = []
    for row in rows:
        link = base + f"/forum/thread/{row['id']}"
        items.append(
            "<item>"
            f"<title>{xml_escape(row['title'])}</title>"
            f"<link>{xml_escape(link)}</link>"
            f"<guid>{xml_escape(link)}</guid>"
            f"<pubDate>{xml_escape(row['bumped_at'])}</pubDate>"
            f"<description>{xml_escape(row['section'] + ' · ' + row['username'])}</description>"
            "</item>"
        )
    return _rss_document("Флудилка.su — форум", base + "/forum", "Свежие темы", items)


# ---------------------------------------------------------------------------
# Личные сообщения
# ---------------------------------------------------------------------------


@app.get("/messages")
def messages_page(request: Request, user=Depends(auth.require_user)):
    box = request.query_params.get("box", "inbox")
    if box not in ("inbox", "sent"):
        box = "inbox"
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1
    per_page = 50
    with database.db() as conn:
        counts = _mail_counts(conn, user["id"])
        if box == "sent":
            total = counts["sent"]
            letters = conn.execute(
                """SELECT m.*, u.username AS peer, u.avatar AS peer_avatar
                   FROM messages m JOIN users u ON u.id = m.recipient_id
                   WHERE m.sender_id = ? AND m.deleted_by_sender = 0
                   ORDER BY m.id DESC LIMIT ? OFFSET ?""",
                (user["id"], per_page, (page - 1) * per_page),
            ).fetchall()
        else:
            total = counts["inbox"]
            letters = conn.execute(
                """SELECT m.*, u.username AS peer, u.avatar AS peer_avatar
                   FROM messages m JOIN users u ON u.id = m.sender_id
                   WHERE m.recipient_id = ? AND m.deleted_by_recipient = 0
                   ORDER BY m.id DESC LIMIT ? OFFSET ?""",
                (user["id"], per_page, (page - 1) * per_page),
            ).fetchall()
    pages = max(1, (total + per_page - 1) // per_page)
    return render(
        request,
        "messages.html",
        user=user,
        mode="list",
        box=box,
        letters=letters,
        counts=counts,
        page=page,
        pages=pages,
    )


@app.get("/messages/new")
def message_compose(request: Request, user=Depends(auth.require_user)):
    to = request.query_params.get("to", "")
    subject = request.query_params.get("subject", "")
    with database.db() as conn:
        counts = _mail_counts(conn, user["id"])
    return render(
        request,
        "messages.html",
        user=user,
        mode="compose",
        to=to,
        subject=subject,
        counts=counts,
    )


@app.post("/messages/new")
async def message_send(
    request: Request,
    recipient: str = Form(""),
    subject: str = Form(""),
    body: str = Form(""),
    photo: UploadFile | None = File(None),
    user=Depends(auth.require_user),
):
    if not security.check_rate(request, "mail", 20, 300):
        return redirect("/messages/new", err="Слишком много писем. Подожди немного.")
    recipient = recipient.strip()
    subject = utils.clean_text(subject, 150)
    body = utils.clean_text(body, 20000)
    if not recipient or not subject or not body:
        return redirect("/messages/new", err="Заполни получателя, тему и текст письма.")
    with database.db() as conn:
        target = conn.execute(
            "SELECT id, username FROM users WHERE username_lower = ?", (recipient.casefold(),)
        ).fetchone()
        if target is None:
            return redirect("/messages/new", err="Такого получателя на Флудилке нет.")
        if target["id"] == user["id"]:
            return redirect("/messages/new", err="Себе писать письма — это уже диагноз.")
        photo_url = ""
        if photo is not None and photo.filename:
            data = await photo.read()
            try:
                photo_url = utils.save_image_upload(
                    data,
                    "photos",
                    photo.filename or "photo.jpg",
                    max_bytes=12 * 1024 * 1024,
                    max_size=(1600, 1600),
                    quality=82,
                )
            except ValueError as exc:
                return redirect("/messages/new", err=str(exc))
        cur = conn.execute(
            "INSERT INTO messages (sender_id, recipient_id, subject, body, photo, is_read, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
            (user["id"], target["id"], subject, body, photo_url, database.now_str()),
        )
        database.notify(
            conn,
            target["id"],
            user["id"],
            "message",
            f"{user['username']} прислал письмо: {subject}",
            f"/messages/{cur.lastrowid}",
        )
    return redirect("/messages?box=sent", msg="Письмо отправлено. Почтальон уже побежал.")


@app.get("/messages/{message_id}")
def message_view(message_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        letter = conn.execute(
            """SELECT m.*, s.username AS sender_name, s.avatar AS sender_avatar,
                      r.username AS recipient_name, r.avatar AS recipient_avatar
               FROM messages m
               JOIN users s ON s.id = m.sender_id
               JOIN users r ON r.id = m.recipient_id
               WHERE m.id = ?""",
            (message_id,),
        ).fetchone()
        if letter is None:
            raise HTTPException(status_code=404)
        if letter["sender_id"] != user["id"] and letter["recipient_id"] != user["id"]:
            raise HTTPException(status_code=404)
        if letter["sender_id"] == user["id"] and letter["deleted_by_sender"]:
            raise HTTPException(status_code=404)
        if letter["recipient_id"] == user["id"] and letter["deleted_by_recipient"]:
            raise HTTPException(status_code=404)
        if letter["recipient_id"] == user["id"] and not letter["is_read"]:
            conn.execute("UPDATE messages SET is_read = 1 WHERE id = ?", (message_id,))
            letter = conn.execute(
                """SELECT m.*, s.username AS sender_name, s.avatar AS sender_avatar,
                          r.username AS recipient_name, r.avatar AS recipient_avatar
                   FROM messages m
                   JOIN users s ON s.id = m.sender_id
                   JOIN users r ON r.id = m.recipient_id
                   WHERE m.id = ?""",
                (message_id,),
            ).fetchone()
        counts = _mail_counts(conn, user["id"])
    return render(
        request,
        "messages.html",
        user=user,
        mode="view",
        letter=letter,
        counts=counts,
    )


@app.post("/messages/{message_id}/delete")
def message_delete(message_id: int, request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        letter = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        if letter is None:
            raise HTTPException(status_code=404)
        if letter["sender_id"] == user["id"]:
            conn.execute(
                "UPDATE messages SET deleted_by_sender = 1 WHERE id = ?", (message_id,)
            )
        elif letter["recipient_id"] == user["id"]:
            conn.execute(
                "UPDATE messages SET deleted_by_recipient = 1 WHERE id = ?", (message_id,)
            )
        else:
            raise HTTPException(status_code=404)
        conn.execute(
            "DELETE FROM messages WHERE deleted_by_sender = 1 AND deleted_by_recipient = 1"
        )
    return redirect("/messages", msg="Письмо удалено из твоего ящика.")


@app.post("/messages/read-all")
def messages_read_all(request: Request, user=Depends(auth.require_user)):
    with database.db() as conn:
        conn.execute(
            "UPDATE messages SET is_read = 1 WHERE recipient_id = ? AND deleted_by_recipient = 0",
            (user["id"],),
        )
    return redirect("/messages", msg="Все входящие отмечены прочитанными.")
