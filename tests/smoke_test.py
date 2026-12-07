"""Полный smoke-тест Флудилки: HTTP-сценарии против запущенного сервера.

Запуск:  venv\\Scripts\\python tests\\smoke_test.py
Сервер должен слушать http://127.0.0.1:8000.
"""

import http.cookiejar
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from io import BytesIO

from PIL import Image

BASE = os.environ.get("FLUDILKA_URL", "http://127.0.0.1:8000")
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADMIN_PASSWORD = os.environ.get("FLUDILKA_TEST_ADMIN_PASSWORD", "admin123")


def _database_path() -> str:
    sys.path.insert(0, PROJECT_DIR)
    from app import database

    return database.DB_PATH


DB_PATH = _database_path()


def _make_png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (69, 104, 142)).save(buffer, format="PNG")
    return buffer.getvalue()


PNG_1X1 = _make_png()

FAILURES = []
CHECKS = 0


def check(condition, message):
    global CHECKS
    CHECKS += 1
    if not condition:
        FAILURES.append(message)
        print(f"  FAIL: {message}")
    else:
        print(f"  ok: {message}")


class Response:
    def __init__(self, status, url, body):
        self.status = status
        self.url = url
        self.body = body

    def json(self):
        return json.loads(self.body)


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def _open(self, request):
        try:
            with self.opener.open(request, timeout=30) as response:
                return Response(
                    response.status,
                    response.geturl(),
                    response.read().decode("utf-8", "replace"),
                )
        except urllib.error.HTTPError as error:
            return Response(
                error.code,
                error.geturl(),
                error.read().decode("utf-8", "replace"),
            )

    def get(self, path):
        request = urllib.request.Request(
            BASE + path, headers={"User-Agent": "FludilkaSmoke/1.0"}
        )
        return self._open(request)

    def post_form(self, path, data):
        body = urllib.parse.urlencode(data).encode("utf-8")
        request = urllib.request.Request(
            BASE + path,
            data=body,
            headers={
                "User-Agent": "FludilkaSmoke/1.0",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        return self._open(request)

    def post_json(self, path, data):
        body = json.dumps(data).encode("utf-8")
        request = urllib.request.Request(
            BASE + path,
            data=body,
            headers={
                "User-Agent": "FludilkaSmoke/1.0",
                "Content-Type": "application/json",
            },
        )
        return self._open(request)

    def upload(self, path, fields, filename, content, field="file"):
        boundary = "----Fludilka" + uuid.uuid4().hex
        parts = []
        for key, value in fields.items():
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{value}\r\n".encode("utf-8")
            )
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
                f"Content-Type: application/octet-stream\r\n\r\n"
            ).encode("utf-8")
            + content
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        request = urllib.request.Request(
            BASE + path,
            data=body,
            headers={
                "User-Agent": "FludilkaSmoke/1.0",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
        )
        return self._open(request)


def db_one(query, params=()):
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute(query, params).fetchone()
    finally:
        connection.close()


def main():
    print("=== Флудилка.su smoke test ===")
    suffix = str(int(time.time() * 1000))[-7:]
    username = f"smoke_{suffix}"
    password = "smoke123"
    subject = f"Smoke письмо {suffix}"

    print("\n[1] Публичные страницы")
    guest = Client()
    home = guest.get("/")
    check(home.status == 200, "главная отдаёт 200")
    check("Флудилка" in home.body, "логотип на главной")
    check("Общая стена" in home.body, "блок общей стены")
    check("Добро пожаловать" in home.body, "приветствие")

    forum = guest.get("/forum")
    check(forum.status == 200, "форум отдаёт 200")
    for section in ("Флудилка", "Музыка и звук", "Игры и софт", "Творчество"):
        check(section in forum.body, f"раздел «{section}» виден")
    check("Бункер админа" not in forum.body, "скрытый раздел не виден гостю")

    check(guest.get("/login").status == 200, "страница входа 200")
    check(guest.get("/register").status == 200, "страница регистрации 200")
    check(guest.get("/audio").status == 200, "аудиозаписи 200")
    check(guest.get("/photos").status == 200, "фотки 200")
    check(guest.get("/profile/admin").status == 200, "публичный профиль 200")
    check(guest.get("/forum/s/bunker").status == 404, "бункер закрыт для гостя")
    css = guest.get("/static/css/main.css")
    check(css.status == 200 and "--accent" in css.body, "CSS с переменными тем")
    health = guest.get("/healthz")
    check(health.status == 200 and health.json().get("status") == "ok", "healthz ok")
    check(guest.get("/no-such-page").status == 404, "404 для несуществующей страницы")

    print("\n[2] Регистрация и профиль")
    user = Client()
    registered = user.post_form(
        "/register",
        {"username": username, "password": password, "password2": password},
    )
    check(registered.status == 200, "регистрация прошла")
    check("На сайте с" in registered.body, "открылся профиль после регистрации")
    profile = user.get(f"/profile/{username}")
    check(profile.status == 200, "профиль доступен")

    status_result = user.post_json("/api/status", {"status": "Тестовый статус 2007"})
    check(status_result.status == 200 and status_result.json().get("ok"), "API статуса")
    check("Тестовый статус 2007" in user.get(f"/profile/{username}").body, "статус сохранился")

    print("\n[3] Стена, BB-коды и XSS")
    payload = (
        "[b]Жирный[/b] <script>alert('xss')</script> "
        "[color=red]красный[/color] [spoiler]секрет[/spoiler] "
        ">>1 https://example.com/test"
    )
    posted = user.post_form("/wall/post", {"text": payload})
    check(posted.status == 200, "пост на общую стену")
    check("&lt;script&gt;" in posted.body, "script экранирован")
    check("<script>alert('xss')</script>" not in posted.body, "XSS не прошёл")
    check("<strong>Жирный</strong>" in posted.body, "BB [b] работает")
    check('style="color:red"' in posted.body, "BB [color] работает")
    check("bb-spoiler" in posted.body, "BB [spoiler] работает")
    check('class="post-ref"' in posted.body, "ссылка >>1 работает")
    check('class="bb-link"' in posted.body, "автоссылка работает")

    own_wall_text = "Запись у себя на стене, но видна всем"
    own_wall = user.post_form("/wall/post", {"text": own_wall_text, "wall": username})
    check(own_wall.status == 200, "пост на своей стене")
    common_after = user.get("/")
    check(own_wall_text in common_after.body, "своя запись видна на общей стене")
    check("→ на стене" in common_after.body, "на общей стене отмечен владелец записи")

    print("\n[4] Граффити и голосовое")
    graffiti = user.upload("/api/graffiti", {}, "graffiti.png", PNG_1X1)
    check(graffiti.status == 200, "PNG-граффити загружено")
    graffiti_url = graffiti.json().get("url", "")
    check(
        bool(re.fullmatch(r"/uploads/graffiti/[a-f0-9]{32}\.webp", graffiti_url)),
        "граффити сжато в WebP",
    )
    with_graffiti = user.post_form("/wall/post", {"text": "Граффити", "graffiti": graffiti_url})
    check(graffiti_url in with_graffiti.body, "граффити прикреплено к посту")

    fake_wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
    voice = user.upload("/api/voice", {}, "voice.wav", fake_wav)
    check(voice.status == 200, "голосовое загружено")
    voice_url = voice.json().get("url", "")
    check(
        bool(re.fullmatch(r"/uploads/audio/[a-f0-9]{32}\.wav", voice_url)),
        "безопасное имя голосового",
    )
    with_voice = user.post_form("/wall/post", {"text": "Голос", "audio": voice_url})
    check("Голосовое сообщение" in with_voice.body, "голосовое прикреплено к посту")

    print("\n[4b] Фотки и лайки")
    photo_post = user.upload(
        "/wall/post",
        {"text": "Фото с телефона, как в 2007-м"},
        "photo.png",
        PNG_1X1,
        field="photo",
    )
    check(photo_post.status == 200, "запись с фото опубликована")
    photo_match = re.search(r"/uploads/photos/[a-f0-9]{32}\.webp", photo_post.body)
    check(photo_match is not None, "фото сжато в WebP")
    photo_url = photo_match.group(0) if photo_match else ""
    check(photo_url in photo_post.body, "фото видно на стене")
    photos_page = user.get("/photos")
    check(photos_page.status == 200 and photo_url in photos_page.body, "фото попало в галерею")

    photo_row = db_one("SELECT id FROM wall_posts WHERE photo = ?", (photo_url,))
    check(photo_row is not None, "запись с фото есть в базе")
    if photo_row:
        like = user.post_json(f"/api/wall/{photo_row['id']}/like", {})
        like_data = like.json() if like.status == 200 else {}
        check(like.status == 200 and like_data.get("liked") is True, "лайк поставлен")
        check(like_data.get("likes") == 1, "счётчик лайков равен 1")
        unlike = user.post_json(f"/api/wall/{photo_row['id']}/like", {})
        unlike_data = unlike.json() if unlike.status == 200 else {}
        check(unlike_data.get("liked") is False, "лайк снят")
        check(unlike_data.get("likes") == 0, "счётчик лайков обнулился")

    bad_image = user.upload("/api/graffiti", {}, "bad.png", b"this is not an image")
    check(bad_image.status == 400, "не-картинка не принимается")

    print("\n[5] Аудиозаписи")
    track = user.upload(
        "/audio/upload",
        {"artist": "Smoke Artist", "title": f"Track {suffix}"},
        "track.mp3",
        b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 64,
    )
    check(track.status == 200, "трек загружен")
    check(f"Track {suffix}" in track.body, "трек виден в списке")
    tracks_json = user.get("/api/audio/tracks").json()
    check(
        any(item["title"] == f"Track {suffix}" for item in tracks_json["tracks"]),
        "трек есть в JSON-плейлисте",
    )

    print("\n[6] Форум и бамп")
    created = user.post_form(
        "/forum/s/fludilka/new",
        {"title": f"Smoke тема {suffix}", "text": "Первый пост [b]темы[/b]"},
    )
    check(created.status == 200, "тема создана")
    match = re.search(r"/forum/thread/(\d+)", created.url)
    check(match is not None, "получен id темы")
    thread_id = int(match.group(1)) if match else 0
    thread = user.get(f"/forum/thread/{thread_id}")
    check(f"Smoke тема {suffix}" in thread.body, "тема открывается")
    before_bump = db_one("SELECT bumped_at FROM forum_threads WHERE id = ?", (thread_id,))[0]
    time.sleep(1.1)
    reply = user.post_form(
        f"/forum/thread/{thread_id}/reply",
        {"text": "Ответ <img src=x onerror=alert(1)> [quote]цитата[/quote]"},
    )
    check(reply.status == 200, "ответ отправлен")
    check("&lt;img src=x onerror=alert(1)&gt;" in reply.body, "XSS в ответе экранирован")
    check("<img src=x onerror=alert(1)>" not in reply.body, "HTML в ответе не исполнился")
    check('class="bb-quote"' in reply.body, "цитата в ответе работает")
    after_bump = db_one("SELECT bumped_at FROM forum_threads WHERE id = ?", (thread_id,))[0]
    check(after_bump > before_bump, "тема поднялась (бамп)")

    print("\n[7] Письма")
    sent = user.post_form(
        "/messages/new",
        {"recipient": "admin", "subject": subject, "body": "Привет, [b]админ[/b]!"},
    )
    check(sent.status == 200, "письмо отправлено")
    check(subject in user.get("/messages?box=sent").body, "письмо в исходящих")

    admin = Client()
    login = admin.post_form("/login", {"username": "admin", "password": ADMIN_PASSWORD})
    check(login.status == 200, "вход админа")
    inbox = admin.get("/messages?box=inbox")
    check(subject in inbox.body, "письмо пришло админу")
    check("не прочитано" in inbox.body, "статус «не прочитано» показан")

    row = db_one("SELECT id FROM messages WHERE subject = ?", (subject,))
    check(row is not None, "письмо найдено в базе")
    message_id = row["id"] if row else 0
    letter = admin.get(f"/messages/{message_id}")
    check(letter.status == 200 and "Привет" in letter.body, "письмо открывается")
    check("<strong>админ</strong>" in letter.body, "BB-код в письме работает")
    read_row = db_one("SELECT is_read FROM messages WHERE id = ?", (message_id,))
    check(read_row is not None and read_row["is_read"] == 1, "письмо помечено прочитанным")

    print("\n[8] Темы оформления")
    theme = user.post_json("/api/theme", {"theme": "night"})
    check(theme.status == 200 and theme.json().get("theme") == "night", "API темы")
    check('data-theme="night"' in user.get("/").body, "ночная тема применилась")
    user.post_json("/api/theme", {"theme": "classic"})
    check('data-theme="classic"' in user.get("/").body, "классическая тема вернулась")

    print("\n[9] Konami-код и бункер")
    rating_before = db_one("SELECT rating FROM users WHERE username = ?", (username,))["rating"]
    konami = user.post_json("/api/konami", {})
    check(konami.status == 200 and konami.json().get("ok"), "Konami принят")
    rating_after = db_one("SELECT rating FROM users WHERE username = ?", (username,))["rating"]
    check(abs((rating_after - rating_before) - 50) < 0.01, "+50 к рейтингу")
    check("Бункер админа" in user.get("/forum").body, "бункер появился в форуме")
    bunker = user.get("/forum/s/bunker")
    check(bunker.status == 200, "бункер открывается")
    check("Инструкция для своих" in bunker.body, "тема бункера видна")
    again = user.post_json("/api/konami", {})
    check(again.json().get("already") is True, "повторный Konami не начисляет бонус")

    print("\n[10] Аватарка, пароли, выход")
    avatar = user.upload("/settings/avatar", {}, "avatar.png", PNG_1X1)
    check(avatar.status == 200, "аватарка загружена")
    check("/uploads/avatars/" in avatar.body, "аватарка отображается в настройках")
    avatar_row = db_one("SELECT avatar FROM users WHERE username = ?", (username,))
    check(avatar_row["avatar"].startswith("/uploads/avatars/"), "путь аватарки сохранён")
    check(avatar_row["avatar"].endswith(".webp"), "аватарка сжата в WebP")

    password_row = db_one("SELECT password_hash FROM users WHERE username = ?", (username,))
    check(password_row["password_hash"].startswith(("$2a$", "$2b$", "$2y$")), "пароль в bcrypt")
    check(password not in password_row["password_hash"], "пароль не хранится открытым")

    logout = user.post_form("/logout", {})
    check(logout.status == 200, "выход выполнен")
    after_logout = user.get("/profile")
    check("/login" in after_logout.url, "после выхода профиль требует вход")
    check("Демо-аккаунт" in after_logout.body or "Войти" in after_logout.body, "показана форма входа")

    print("\n=== Итог ===")
    print(f"Проверок: {CHECKS}, провалов: {len(FAILURES)}")
    if FAILURES:
        for failure in FAILURES:
            print(f" - {failure}")
        return 1
    print("ВСЁ ОК. Флудилка работает.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
