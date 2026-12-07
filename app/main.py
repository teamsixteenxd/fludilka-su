"""Fludilka.su — FastAPI-приложение с серверным рендерингом."""

import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, database, utils

BASE_DIR = utils.BASE_DIR
UPLOAD_DIR = utils.UPLOAD_DIR
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")

for _sub in ("avatars", "graffiti", "audio", "photos"):
    os.makedirs(os.path.join(UPLOAD_DIR, _sub), exist_ok=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    database.init_db()
    yield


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
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "same-origin"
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
    row = conn.execute(
        """SELECT
             SUM(CASE WHEN recipient_id = ? THEN 1 ELSE 0 END) AS inbox,
             SUM(CASE WHEN recipient_id = ? AND is_read = 0 THEN 1 ELSE 0 END) AS unread,
             SUM(CASE WHEN sender_id = ? THEN 1 ELSE 0 END) AS sent
           FROM messages WHERE recipient_id = ? OR sender_id = ?""",
        (user_id, user_id, user_id, user_id, user_id),
    ).fetchone()
    return {
        "inbox": row["inbox"] or 0,
        "unread": row["unread"] or 0,
        "sent": row["sent"] or 0,
    }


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
    if user is not None and user["theme"] in ("classic", "night"):
        theme = user["theme"]

    unread = 0
    online = 0
    online_users = []
    with database.db() as conn:
        if user is not None:
            unread = conn.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE recipient_id = ? AND is_read = 0",
                (user["id"],),
            ).fetchone()["c"]
        online = _online_count(conn)
        online_users = _online_users(conn)

    ctx.update(
        request=request,
        user=user,
        theme=theme,
        unread=unread,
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


@app.exception_handler(auth.AuthRequired)
async def auth_required_handler(request: Request, _exc):
    target = "/login?next=" + quote(str(request.url.path))
    return redirect(target, err="Для этого действия нужно войти на Флудилку.")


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


# ---------------------------------------------------------------------------
# Главная и стена
# ---------------------------------------------------------------------------


@app.get("/")
def index(request: Request):
    user = auth.get_current_user(request)
    with database.db() as conn:
        viewer_id = user["id"] if user else 0
        posts = conn.execute(
            """SELECT w.*, u.username, u.avatar, u.rating AS author_rating,
                      o.username AS owner_username,
                      (SELECT COUNT(*) FROM wall_likes l WHERE l.post_id = w.id) AS likes,
                      EXISTS(SELECT 1 FROM wall_likes l
                             WHERE l.post_id = w.id AND l.user_id = ?) AS liked
               FROM wall_posts w
               JOIN users u ON u.id = w.author_id
               LEFT JOIN users o ON o.id = w.owner_id
               WHERE w.owner_id IS NULL OR w.owner_id = w.author_id
               ORDER BY w.id DESC LIMIT 40""",
            (viewer_id,),
        ).fetchall()
        stats = _site_stats(conn)
        top_tracks = conn.execute(
            """SELECT a.*, u.username FROM audio_tracks a
               JOIN users u ON u.id = a.user_id ORDER BY a.id DESC LIMIT 5"""
        ).fetchall()
        top_photos = conn.execute(
            """SELECT w.id, w.photo, w.created_at, u.username, u.avatar
               FROM wall_posts w JOIN users u ON u.id = w.author_id
               WHERE w.photo != '' ORDER BY w.id DESC LIMIT 8"""
        ).fetchall()
    return render(
        request,
        "index.html",
        user=user,
        posts=posts,
        stats=stats,
        top_tracks=top_tracks,
        top_photos=top_photos,
    )


@app.post("/wall/post")
async def wall_post(
    request: Request,
    text: str = Form(""),
    graffiti: str = Form(""),
    audio: str = Form(""),
    wall: str = Form(""),
    photo: UploadFile | None = File(None),
    user=Depends(auth.require_user),
):
    text = utils.clean_text(text, 5000)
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

        conn.execute(
            "INSERT INTO wall_posts (author_id, owner_id, text, graffiti, audio, photo, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user["id"], owner_id, text, graffiti, audio, photo_url, database.now_str()),
        )
        rating_add = 1 + (2 if graffiti else 0) + (1 if audio else 0) + (2 if photo_url else 0)
        conn.execute("UPDATE users SET rating = rating + ? WHERE id = ?", (rating_add, user["id"]))

    return redirect(back, msg="Запись опубликована.")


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


@app.get("/photos")
def photos_page(request: Request):
    user = auth.get_current_user(request)
    with database.db() as conn:
        photos = conn.execute(
            """SELECT w.id, w.photo, w.text, w.created_at, w.owner_id,
                      u.username, u.avatar,
                      o.username AS owner_username,
                      (SELECT COUNT(*) FROM wall_likes l WHERE l.post_id = w.id) AS likes
               FROM wall_posts w
               JOIN users u ON u.id = w.author_id
               LEFT JOIN users o ON o.id = w.owner_id
               WHERE w.photo != ''
               ORDER BY w.id DESC LIMIT 80"""
        ).fetchall()
    return render(request, "photos.html", user=user, photos=photos)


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
    response = redirect(_safe_next(next_url), msg=f"С возвращением, {row['username']}!")
    return auth.login_response(response, row["id"])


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
    return auth.login_response(response, new_id)


@app.post("/logout")
def logout():
    return auth.logout_response(redirect("/", msg="Вы вышли. Приходите ещё."))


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
    is_me = bool(me is not None and me["id"] == profile_user["id"])
    return render(
        request,
        "profile.html",
        user=me,
        profile_user=profile_user,
        posts=posts,
        stats=stats,
        is_me=is_me,
    )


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
    if theme not in ("classic", "night"):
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
    if theme not in ("classic", "night"):
        return JSONResponse({"ok": False, "error": "Неизвестная тема"}, status_code=400)
    if user is not None:
        with database.db() as conn:
            conn.execute("UPDATE users SET theme = ? WHERE id = ?", (theme, user["id"]))
    return {"ok": True, "theme": theme}


@app.post("/api/graffiti")
async def api_graffiti(file: UploadFile = File(...), user=Depends(auth.require_user)):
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
async def api_voice(file: UploadFile = File(...), user=Depends(auth.require_user)):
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
def api_wall_like(post_id: int, user=Depends(auth.require_user)):
    with database.db() as conn:
        post = conn.execute("SELECT id FROM wall_posts WHERE id = ?", (post_id,)).fetchone()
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
        "message": "Konami-код принят! +50% к рейтингу и доступ в «Бункер админа».",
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
    return render(request, "forum.html", user=user, sections=sections, recent=recent)


@app.get("/forum/s/{slug}")
def forum_section(slug: str, request: Request):
    user = auth.get_current_user(request)
    hidden = _hidden_ok(user)
    with database.db() as conn:
        section = conn.execute(
            "SELECT * FROM forum_sections WHERE slug = ?", (slug,)
        ).fetchone()
        if section is None or (section["is_hidden"] and not hidden):
            raise HTTPException(status_code=404)
        threads = conn.execute(
            """SELECT t.*, u.username, u.avatar,
                      MAX((SELECT COUNT(*) FROM forum_posts p WHERE p.thread_id = t.id) - 1, 0) AS replies,
                      (SELECT u2.username FROM forum_posts p2 JOIN users u2 ON u2.id = p2.author_id
                        WHERE p2.thread_id = t.id ORDER BY p2.id DESC LIMIT 1) AS last_author,
                      (SELECT p3.created_at FROM forum_posts p3
                        WHERE p3.thread_id = t.id ORDER BY p3.id DESC LIMIT 1) AS last_post_at
               FROM forum_threads t
               JOIN users u ON u.id = t.author_id
               WHERE t.section_id = ?
               ORDER BY t.is_pinned DESC, t.bumped_at DESC""",
            (section["id"],),
        ).fetchall()
    return render(request, "forum.html", user=user, section=section, threads=threads)


@app.post("/forum/s/{slug}/new")
def forum_new_thread(
    slug: str,
    request: Request,
    title: str = Form(""),
    text: str = Form(""),
    user=Depends(auth.require_user),
):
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
    return redirect(f"/forum/thread/{thread_id}#post-{post_id}", msg="Тема создана.")


@app.get("/forum/thread/{thread_id}")
def forum_thread(thread_id: int, request: Request):
    user = auth.get_current_user(request)
    hidden = _hidden_ok(user)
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
        posts = conn.execute(
            """SELECT p.*, u.username, u.avatar, u.rating, u.is_admin
               FROM forum_posts p JOIN users u ON u.id = p.author_id
               WHERE p.thread_id = ? ORDER BY p.id ASC""",
            (thread_id,),
        ).fetchall()
    return render(request, "thread.html", user=user, thread=thread, posts=posts)


@app.post("/forum/thread/{thread_id}/reply")
def forum_reply(
    thread_id: int,
    request: Request,
    text: str = Form(""),
    user=Depends(auth.require_user),
):
    text = utils.clean_text(text, 20000)
    back = f"/forum/thread/{thread_id}"
    if not text:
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
        now = database.now_str()
        cur = conn.execute(
            "INSERT INTO forum_posts (thread_id, author_id, text, created_at) VALUES (?, ?, ?, ?)",
            (thread_id, user["id"], text, now),
        )
        post_id = cur.lastrowid
        conn.execute("UPDATE forum_threads SET bumped_at = ? WHERE id = ?", (now, thread_id))
        conn.execute("UPDATE users SET rating = rating + 1 WHERE id = ?", (user["id"],))
    return redirect(f"{back}#post-{post_id}", msg="Ответ добавлен, тема поднята.")


# ---------------------------------------------------------------------------
# Аудиозаписи
# ---------------------------------------------------------------------------


@app.get("/audio")
def audio_page(request: Request):
    user = auth.get_current_user(request)
    with database.db() as conn:
        tracks = conn.execute(
            """SELECT a.*, u.username FROM audio_tracks a
               JOIN users u ON u.id = a.user_id ORDER BY a.id DESC LIMIT 100"""
        ).fetchall()
    return render(request, "audio.html", user=user, tracks=tracks)


@app.post("/audio/upload")
async def audio_upload(
    request: Request,
    artist: str = Form(""),
    title: str = Form(""),
    file: UploadFile = File(...),
    user=Depends(auth.require_user),
):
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
# Личные сообщения
# ---------------------------------------------------------------------------


@app.get("/messages")
def messages_page(request: Request, user=Depends(auth.require_user)):
    box = request.query_params.get("box", "inbox")
    if box not in ("inbox", "sent"):
        box = "inbox"
    with database.db() as conn:
        counts = _mail_counts(conn, user["id"])
        if box == "sent":
            letters = conn.execute(
                """SELECT m.*, u.username AS peer, u.avatar AS peer_avatar
                   FROM messages m JOIN users u ON u.id = m.recipient_id
                   WHERE m.sender_id = ? ORDER BY m.id DESC LIMIT 100""",
                (user["id"],),
            ).fetchall()
        else:
            letters = conn.execute(
                """SELECT m.*, u.username AS peer, u.avatar AS peer_avatar
                   FROM messages m JOIN users u ON u.id = m.sender_id
                   WHERE m.recipient_id = ? ORDER BY m.id DESC LIMIT 100""",
                (user["id"],),
            ).fetchall()
    return render(
        request,
        "messages.html",
        user=user,
        mode="list",
        box=box,
        letters=letters,
        counts=counts,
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
def message_send(
    request: Request,
    recipient: str = Form(""),
    subject: str = Form(""),
    body: str = Form(""),
    user=Depends(auth.require_user),
):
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
        conn.execute(
            "INSERT INTO messages (sender_id, recipient_id, subject, body, is_read, created_at) VALUES (?, ?, ?, ?, 0, ?)",
            (user["id"], target["id"], subject, body, database.now_str()),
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
