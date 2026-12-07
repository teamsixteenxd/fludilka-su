"""SQLite-хранилище Флудилки: схема, подключение и демо-данные.

База создаётся автоматически при первом запуске приложения.
"""

import datetime
import os
import secrets
import sqlite3
from contextlib import contextmanager

from passlib.context import CryptContext

from .storage import DB_PATH, ensure_dirs

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CREDENTIALS_PATH = os.path.join(BASE_DIR, ".credentials.txt")

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def now_str() -> str:
    """Текущее время в формате, который понимает SQLite и шаблоны."""
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return pwd_context.verify(password, password_hash)
    except (ValueError, TypeError):
        return False


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def db():
    """Контекстный менеджер: коммит при успехе, откат при ошибке."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    username_lower TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    avatar TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    rating REAL NOT NULL DEFAULT 100,
    theme TEXT NOT NULL DEFAULT 'classic',
    is_admin INTEGER NOT NULL DEFAULT 0,
    is_banned INTEGER NOT NULL DEFAULT 0,
    ban_reason TEXT NOT NULL DEFAULT '',
    konami_used INTEGER NOT NULL DEFAULT 0,
    last_forum_seen TEXT NOT NULL DEFAULT '',
    last_wall_seen TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wall_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    owner_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    text TEXT NOT NULL DEFAULT '',
    graffiti TEXT NOT NULL DEFAULT '',
    audio TEXT NOT NULL DEFAULT '',
    photo TEXT NOT NULL DEFAULT '',
    album TEXT NOT NULL DEFAULT '',
    edited_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wall_likes (
    post_id INTEGER NOT NULL REFERENCES wall_posts(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (post_id, user_id)
);

CREATE TABLE IF NOT EXISTS forum_sections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_hidden INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS forum_threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section_id INTEGER NOT NULL REFERENCES forum_sections(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    is_closed INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    bumped_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS forum_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL REFERENCES forum_threads(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    edited_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audio_tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    deleted_by_sender INTEGER NOT NULL DEFAULT 0,
    deleted_by_recipient INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reporter_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    target_type TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS friendships (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    friend_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    UNIQUE(user_id, friend_id)
);

CREATE TABLE IF NOT EXISTS polls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    is_closed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS poll_options (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS poll_votes (
    poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    option_id INTEGER NOT NULL REFERENCES poll_options(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (poll_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_wall_owner ON wall_posts(owner_id, id);
CREATE INDEX IF NOT EXISTS idx_wall_likes_post ON wall_likes(post_id);
CREATE INDEX IF NOT EXISTS idx_threads_section ON forum_threads(section_id, bumped_at);
CREATE INDEX IF NOT EXISTS idx_posts_thread ON forum_posts(thread_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_recipient ON messages(recipient_id, id);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, is_read, id);
CREATE INDEX IF NOT EXISTS idx_reports_status ON reports(status, id);
CREATE INDEX IF NOT EXISTS idx_friendships_user ON friendships(user_id, status);
CREATE INDEX IF NOT EXISTS idx_poll_options ON poll_options(poll_id, sort_order);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    slug TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wall_post_tags (
    wall_post_id INTEGER NOT NULL REFERENCES wall_posts(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (wall_post_id, tag_id)
);
CREATE TABLE IF NOT EXISTS forum_post_tags (
    forum_post_id INTEGER NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (forum_post_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_tags_slug ON tags(slug);
CREATE INDEX IF NOT EXISTS idx_wall_post_tags_tag ON wall_post_tags(tag_id);
CREATE INDEX IF NOT EXISTS idx_forum_post_tags_tag ON forum_post_tags(tag_id);

CREATE TABLE IF NOT EXISTS admin_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT '',
    target_id INTEGER NOT NULL DEFAULT 0,
    details TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_admin ON admin_audit_log(admin_id, created_at);

CREATE TABLE IF NOT EXISTS user_ignores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ignored_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    UNIQUE(user_id, ignored_id)
);
CREATE INDEX IF NOT EXISTS idx_ignores_user ON user_ignores(user_id);

CREATE TABLE IF NOT EXISTS forum_reactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    emoji TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(post_id, user_id, emoji)
);
CREATE INDEX IF NOT EXISTS idx_reactions_post ON forum_reactions(post_id);

CREATE TABLE IF NOT EXISTS topic_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL REFERENCES forum_threads(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    UNIQUE(thread_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_subscriptions_thread ON topic_subscriptions(thread_id);
CREATE INDEX IF NOT EXISTS idx_subscriptions_user ON topic_subscriptions(user_id);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token_hash);
"""

SECTIONS = [
    ("fludilka", "Флудилка", "Треп обо всём, флуд, оффтоп и ламповые срачи.", 0, 10),
    ("music", "Музыка и звук", "Плёнки, mp3, nightcore и всё, что звучит из колонок.", 0, 20),
    ("games", "Игры и софт", "Старые квесты, CS 1.6, кряки, моды и вечные переустановки Windows.", 0, 30),
    ("creative", "Творчество", "Стихи, граффити, арт и кривые пиксели.", 0, 40),
    ("bunker", "Бункер админа", "Скрытый раздел. Вход только после Konami-кода.", 1, 50),
]


def _ago(**kwargs) -> str:
    return (datetime.datetime.now() - datetime.timedelta(**kwargs)).strftime("%Y-%m-%d %H:%M:%S")


def _seed_sections(conn: sqlite3.Connection) -> None:
    for slug, title, description, hidden, order in SECTIONS:
        conn.execute(
            """INSERT INTO forum_sections (slug, title, description, is_hidden, sort_order)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(slug) DO NOTHING""",
            (slug, title, description, hidden, order),
        )


def _write_credentials(entries) -> None:
    """Пишет локальный файл с паролями, чтобы не светить их в README."""
    lines = [
        "# Флудилка.su — локальные пароли. Не коммить и не публиковать.",
        "# Файл создан автоматически при первом запуске базы.",
        "",
    ]
    for username, password in entries:
        lines.append(f"{username}: {password}")
    try:
        with open(CREDENTIALS_PATH, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        try:
            os.chmod(CREDENTIALS_PATH, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def _seed_demo(conn: sqlite3.Connection) -> None:
    """Наполняет пустую базу демо-жизнью.

    Пароли генерируются случайно и сохраняются в .credentials.txt рядом с
    проектом. Для тестов можно задать FLUDILKA_SEED_ADMIN_PASSWORD и
    FLUDILKA_SEED_DEMO_PASSWORD.
    """
    if conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] > 0:
        return

    admin_password = os.environ.get("FLUDILKA_SEED_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
    demo_password = os.environ.get("FLUDILKA_SEED_DEMO_PASSWORD") or secrets.token_urlsafe(10)

    demo_users = [
        ("admin", admin_password, "Слежу за порядком с 2007 года. Не флудите — забаню.", 150, 1, "classic"),
        ("KrivoyGraf", demo_password, "Рисую мышкой. Без мышки — не рисую.", 112, 0, "classic"),
        ("DJ_Vint", demo_password, "Плёнка, винил и ночные рейвы. Nightcore — это диагноз.", 127, 0, "night"),
        ("Lena2007", demo_password, "Верните мой 2007-й!!!", 104, 0, "classic"),
    ]
    _write_credentials([
        ("admin", admin_password),
        ("KrivoyGraf", demo_password),
        ("DJ_Vint", demo_password),
        ("Lena2007", demo_password),
    ])

    ids = {}
    for i, (name, password, status, rating, is_admin, theme) in enumerate(demo_users):
        cur = conn.execute(
            """INSERT INTO users
               (username, username_lower, password_hash, avatar, status, rating, theme,
                is_admin, konami_used, created_at, last_seen)
               VALUES (?, ?, ?, '', ?, ?, ?, ?, 0, ?, ?)""",
            (
                name,
                name.casefold(),
                hash_password(password),
                status,
                rating,
                theme,
                is_admin,
                _ago(days=820 - i * 35),
                _ago(minutes=4 + i * 7),
            ),
        )
        ids[name] = cur.lastrowid

    wall = [
        (ids["admin"], None, "[b]Добро пожаловать на Флудилку![/b]\n\n"
         "Это ламповый уголок рунета образца 2007 года: общая стена, форум, "
         "граффити мышкой и голосовые с эффектами. Регистрируйтесь, но без СМС — почти.\n\n"
         "[i]Ваш админ.[/i]", _ago(days=3)),
        (ids["KrivoyGraf"], None, "Нарисовал граффити мышкой на общей стене. "
         "Кто скажет, что криво — пусть сначала попробует сам.\n\n[spoiler]Мышка была с шариком.[/spoiler]", _ago(days=2, hours=4)),
        (ids["DJ_Vint"], None, "Слушайте [b]Nightcore[/b] — это не музыка, это состояние души. "
         "Скинул в аудиозаписи пару треков, качайте, пока сервер не лёг.", _ago(days=1, hours=9)),
        (ids["Lena2007"], ids["admin"], "Админ, а почему у меня аватарка не грузится? "
         "Я её с телефона через Bluetooth скинула. [quote]Слежу за порядком с 2007 года.[/quote]",
         _ago(hours=18)),
        (ids["admin"], ids["Lena2007"], "Потому что формат надо jpg или png, а не .3gp. "
         "Загрузи в настройках — всё будет.", _ago(hours=15)),
        (ids["DJ_Vint"], ids["KrivoyGraf"], "Заценил твоё граффити. Кривовато, но по-ламповому. "
         "Нарисуй мне обложку для микстейпа >>1", _ago(hours=7)),
    ]
    for author, owner, text, created in wall:
        conn.execute(
            "INSERT INTO wall_posts (author_id, owner_id, text, graffiti, audio, created_at) VALUES (?, ?, ?, '', '', ?)",
            (author, owner, text, created),
        )

    section_ids = {
        row["slug"]: row["id"] for row in conn.execute("SELECT id, slug FROM forum_sections").fetchall()
    }

    def add_thread(slug, author, title, body, created, replies):
        cur = conn.execute(
            "INSERT INTO forum_threads (section_id, author_id, title, is_pinned, views, created_at, bumped_at) "
            "VALUES (?, ?, ?, 0, ?, ?, ?)",
            (section_ids[slug], ids[author], title, 40 + len(title), created, created),
        )
        thread_id = cur.lastrowid
        conn.execute(
            "INSERT INTO forum_posts (thread_id, author_id, text, created_at) VALUES (?, ?, ?, ?)",
            (thread_id, ids[author], body, created),
        )
        last = created
        for reply_author, reply_text, reply_created in replies:
            conn.execute(
                "INSERT INTO forum_posts (thread_id, author_id, text, created_at) VALUES (?, ?, ?, ?)",
                (thread_id, ids[reply_author], reply_text, reply_created),
            )
            last = reply_created
        conn.execute("UPDATE forum_threads SET bumped_at = ? WHERE id = ?", (last, thread_id))
        return thread_id

    add_thread(
        "fludilka", "admin", "Кто из какого года? Перекличка олдов",
        "[b]Итак, признавайтесь: кто с какого года в интернете?[/b]\n\n"
        "Я с 2004-го, начинал с диалапа и гостевых книг. У кого ещё сохранился ICQ?",
        _ago(days=6),
        [
            ("Lena2007", "С 2007-го! У меня был ICQ 6 и телефон Siemens. [i]Аська[/i] — это святое.", _ago(days=5, hours=20)),
            ("DJ_Vint", "С 2003-го. Сидел на модеме, качал один трек за ночь.\n\n"
             "[quote]У кого ещё сохранился ICQ?[/quote]\nУ меня номер помню до сих пор: 6 цифр, не скажу какие.", _ago(days=4, hours=2)),
            ("KrivoyGraf", ">>1\nА я в 2007-м на uCoz первый сайт сделал. Там ещё счётчик посещений был с котами.", _ago(days=2, hours=3)),
        ],
    )
    add_thread(
        "fludilka", "KrivoyGraf", "Помогите настроить uCoz, не грузится баннер",
        "Поставил себе на сайт баннер 468x60, а он не грузится. Может, хостинг кривой?\n"
        "Кто шарит, подскажите. [spoiler]Скриншот прилагаю мысленно.[/spoiler]",
        _ago(days=4, hours=6),
        [
            ("admin", "Проверь путь к картинке. Наверняка залил в /img/, а в коде /images/. "
             "И без пробелов в имени файла, а то IE 6 обидится.", _ago(days=4, hours=1)),
            ("DJ_Vint", "А ещё лучше — выкинь uCoz и напиши руками. Но это не точно.", _ago(days=3, hours=5)),
        ],
    )
    add_thread(
        "music", "DJ_Vint", "Nightcore — это грех или благословение?",
        "Спорим тут с одним товарищем. Он говорит, что nightcore убивает песни, а я говорю, что это [b]ускоряет жизнь[/b].\n\n"
        "Ваш вердикт? [color=#9D4EDD]Только честно.[/color]",
        _ago(days=5),
        [
            ("Lena2007", "Обожаю nightcore! Особенно когда +30% и голос как у белки. >>1", _ago(days=4, hours=22)),
            ("admin", "Главное — не включать это в 3 часа ночи соседям. А так — благословение.", _ago(days=3, hours=11)),
            ("KrivoyGraf", "Грех. Но красивый. [i]Слушаю тайком.[/i]", _ago(days=1, hours=2)),
        ],
    )
    add_thread(
        "games", "Lena2007", "Во что играли в 2007?",
        "Ностальгирую: [b]Герои 3[/b], [b]CS 1.6[/b], [b]NFS Most Wanted[/b], [b]Sims 2[/b].\n"
        "А ещё был диск с 1000 играми, из которых работали три.\n\nКто во что залипал?",
        _ago(days=8),
        [
            ("DJ_Vint", "Lineage 2, годами. И GTA San Andreas с модами на машины.", _ago(days=7, hours=14)),
            ("KrivoyGraf", "Counter-Strike 1.6 на школьных компах по локалке. Лучшие времена.\n\n[quote]диск с 1000 играми[/quote]\nУ меня такой был, да.", _ago(days=6, hours=8)),
            ("admin", "Всё перечисленное плюс Warcraft III. И не говорите, что это было давно.", _ago(days=5, hours=3)),
        ],
    )
    add_thread(
        "creative", "KrivoyGraf", "Рисую мышкой — оцените мои граффити",
        "Выкладываю свои работы. Рисую в Paint мышкой, планшета нет и не будет.\n"
        "Первая — «Кот в 2007-м». Вторая — «Админ спит». [spoiler]Вторая не сохранилась.[/spoiler]\n\n"
        "Критикуйте, но не сильно.",
        _ago(days=7),
        [
            ("Lena2007", "Кот милый! Особенно хвост. >>1", _ago(days=6, hours=20)),
            ("DJ_Vint", "Для мышки — вполне. Сделай обложку к моему микстейпу, с меня трек.", _ago(days=6, hours=2)),
            ("admin", "Залил бы в граффити на стену — там холст 400x200 и палитра из 12 цветов. "
             "Как раз твой формат.", _ago(days=4, hours=9)),
        ],
    )
    add_thread(
        "bunker", "admin", "Инструкция для своих",
        "Если ты это читаешь — значит, Konami-код сработал. Добро пожаловать в Бункер.\n\n"
        "[b]Правила бункера:[/b]\n1. Не рассказывать про бункер.\n2. Флудить можно, но по-тихому.\n"
        "3. [color=#B026FF]Пиксели — это искусство.[/color]",
        _ago(days=30),
        [
            ("admin", "Проверка связи. Если видишь это — ты из своих.", _ago(days=29)),
        ],
    )

    conn.execute(
        "INSERT INTO messages (sender_id, recipient_id, subject, body, is_read, created_at) "
        "VALUES (?, ?, ?, ?, 0, ?)",
        (
            ids["Lena2007"],
            ids["admin"],
            "Привет с 2007-го",
            "Админ, привет! Тут так лампово, что я аж прослезилась.\n\n"
            "Скажи, а можно как-то поменять тему на ночную? А то глаза устают от белого.\n\n"
            "[i]Лена[/i]",
            _ago(hours=5),
        ),
    )


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Аккуратно добавляет новые колонки в старые базы."""
    additions = {
        "wall_posts": {
            "photo": "TEXT NOT NULL DEFAULT ''",
            "album": "TEXT NOT NULL DEFAULT ''",
            "edited_at": "TEXT NOT NULL DEFAULT ''",
        },
        "users": {
            "is_banned": "INTEGER NOT NULL DEFAULT 0",
            "ban_reason": "TEXT NOT NULL DEFAULT ''",
            "last_forum_seen": "TEXT NOT NULL DEFAULT ''",
            "last_wall_seen": "TEXT NOT NULL DEFAULT ''",
        },
        "forum_threads": {
            "is_closed": "INTEGER NOT NULL DEFAULT 0",
        },
        "forum_posts": {
            "edited_at": "TEXT NOT NULL DEFAULT ''",
            "photo": "TEXT NOT NULL DEFAULT ''",
        },
        "messages": {
            "deleted_by_sender": "INTEGER NOT NULL DEFAULT 0",
            "deleted_by_recipient": "INTEGER NOT NULL DEFAULT 0",
            "photo": "TEXT NOT NULL DEFAULT ''",
        },
    }
    for table, columns in additions.items():
        existing = {
            row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    # Новые таблицы для функционала (создаются, если ещё не exist).
    new_tables = [
        """CREATE TABLE IF NOT EXISTS admin_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            action TEXT NOT NULL,
            target_type TEXT NOT NULL DEFAULT '',
            target_id INTEGER NOT NULL DEFAULT 0,
            details TEXT NOT NULL DEFAULT '',
            ip TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS user_ignores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            ignored_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, ignored_id)
        )""",
        """CREATE TABLE IF NOT EXISTS forum_reactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            emoji TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(post_id, user_id, emoji)
        )""",
        """CREATE TABLE IF NOT EXISTS topic_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id INTEGER NOT NULL REFERENCES forum_threads(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            UNIQUE(thread_id, user_id)
        )""",
        """CREATE TABLE IF NOT EXISTS tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            slug TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS wall_post_tags (
            wall_post_id INTEGER NOT NULL REFERENCES wall_posts(id) ON DELETE CASCADE,
            tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
            PRIMARY KEY (wall_post_id, tag_id)
        )""",
        """CREATE TABLE IF NOT EXISTS forum_post_tags (
            forum_post_id INTEGER NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE,
            tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
            PRIMARY KEY (forum_post_id, tag_id)
        )""",
        """CREATE TABLE IF NOT EXISTS post_edit_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_type TEXT NOT NULL DEFAULT 'wall',
            post_id INTEGER NOT NULL,
            old_text TEXT NOT NULL DEFAULT '',
            new_text TEXT NOT NULL DEFAULT '',
            edited_by INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            edited_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS webhooks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL,
            events TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS scheduled_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            owner_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            text TEXT NOT NULL DEFAULT '',
            photo TEXT NOT NULL DEFAULT '',
            album TEXT NOT NULL DEFAULT '',
            publish_at TEXT NOT NULL,
            published INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""",
    ]
    for ddl in new_tables:
        conn.execute(ddl)

    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_admin ON admin_audit_log(admin_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ignores_user ON user_ignores(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reactions_post ON forum_reactions(post_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subscriptions_thread ON topic_subscriptions(thread_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subscriptions_user ON topic_subscriptions(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tags_slug ON tags(slug)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wall_post_tags_tag ON wall_post_tags(tag_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_forum_post_tags_tag ON forum_post_tags(tag_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_edit_history_post ON post_edit_history(post_type, post_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_webhooks_active ON webhooks(is_active)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_scheduled_publish ON scheduled_posts(publish_at, published)")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_admin ON admin_audit_log(admin_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ignores_user ON user_ignores(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reactions_post ON forum_reactions(post_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subscriptions_thread ON topic_subscriptions(thread_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subscriptions_user ON topic_subscriptions(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tags_slug ON tags(slug)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wall_post_tags_tag ON wall_post_tags(tag_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_forum_post_tags_tag ON forum_post_tags(tag_id)")


def notify(conn: sqlite3.Connection, user_id: int, actor_id: int | None, kind: str, text: str, url: str = "") -> None:
    """Создаёт уведомление, не уведомляя пользователя о своих же действиях."""
    if not user_id or (actor_id and int(actor_id) == int(user_id)):
        return
    conn.execute(
        """INSERT INTO notifications (user_id, actor_id, kind, text, url, is_read, created_at)
           VALUES (?, ?, ?, ?, ?, 0, ?)""",
        (user_id, actor_id, kind, text, url, now_str()),
    )


def extract_hashtags(text: str) -> list[str]:
    """Извлекает хэштеги #слово из текста. Возвращает список уникальных имён без #."""
    import re
    tags = re.findall(r'#([A-Za-zА-Яа-яЁё0-9_]{2,30})', text)
    # Уникальные, сохраняя порядок
    seen = set()
    result = []
    for t in tags:
        key = t.lower()
        if key not in seen:
            seen.add(key)
            result.append(t)
    return result


def _get_or_create_tag(conn: sqlite3.Connection, name: str) -> int:
    """Возвращает id тега, создавая его при необходимости."""
    slug = name.lower()
    row = conn.execute("SELECT id FROM tags WHERE slug = ?", (slug,)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO tags (name, slug, created_at) VALUES (?, ?, ?)",
        (name, slug, now_str()),
    )
    return cur.lastrowid


def save_tags_for_entity(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: int,
    text: str,
) -> None:
    """Извлекает хэштеги из текста и привязывает их к сущности (стена или форум)."""
    tag_names = extract_hashtags(text)
    if not tag_names:
        return

    # Удаляем старые привязки
    if entity_type == "wall":
        conn.execute("DELETE FROM wall_post_tags WHERE wall_post_id = ?", (entity_id,))
        for name in tag_names:
            tag_id = _get_or_create_tag(conn, name)
            conn.execute(
                "INSERT OR IGNORE INTO wall_post_tags (wall_post_id, tag_id) VALUES (?, ?)",
                (entity_id, tag_id),
            )
    elif entity_type == "forum":
        conn.execute("DELETE FROM forum_post_tags WHERE forum_post_id = ?", (entity_id,))
        for name in tag_names:
            tag_id = _get_or_create_tag(conn, name)
            conn.execute(
                "INSERT OR IGNORE INTO forum_post_tags (forum_post_id, tag_id) VALUES (?, ?)",
                (entity_id, tag_id),
            )


def get_tags_for_wall_post(conn: sqlite3.Connection, post_id: int) -> list[dict]:
    """Возвращает теги для записи на стене."""
    rows = conn.execute(
        """SELECT t.id, t.name, t.slug
           FROM tags t
           JOIN wall_post_tags wpt ON wpt.tag_id = t.id
           WHERE wpt.wall_post_id = ?
           ORDER BY t.name""",
        (post_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_tags_for_forum_post(conn: sqlite3.Connection, post_id: int) -> list[dict]:
    """Возвращает теги для поста форума."""
    rows = conn.execute(
        """SELECT t.id, t.name, t.slug
           FROM tags t
           JOIN forum_post_tags fpt ON fpt.tag_id = t.id
           WHERE fpt.forum_post_id = ?
           ORDER BY t.name""",
        (post_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_tag_wall_posts(conn: sqlite3.Connection, slug: str, limit: int = 50) -> list[dict]:
    """Возвращает записи на стене по тегу."""
    rows = conn.execute(
        """SELECT w.id, w.text, w.created_at, w.photo, w.album, u.username, u.avatar
           FROM wall_posts w
           JOIN users u ON u.id = w.author_id
           JOIN wall_post_tags wpt ON wpt.wall_post_id = w.id
           JOIN tags t ON t.id = wpt.tag_id
           WHERE t.slug = ? AND (w.owner_id IS NULL OR w.owner_id = w.author_id)
           ORDER BY w.id DESC LIMIT ?""",
        (slug, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def get_tag_forum_posts(conn: sqlite3.Connection, slug: str, limit: int = 50) -> list[dict]:
    """Возвращает посты форума по тегу."""
    rows = conn.execute(
        """SELECT p.id, p.text, p.created_at, p.thread_id, t.title AS thread_title, u.username, u.avatar
           FROM forum_posts p
           JOIN users u ON u.id = p.author_id
           JOIN forum_post_tags fpt ON fpt.forum_post_id = p.id
           JOIN tags t ON t.id = fpt.tag_id
           JOIN forum_threads th ON th.id = p.thread_id
           WHERE t.slug = ?
           ORDER BY p.id DESC LIMIT ?""",
        (slug, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def get_all_tags(conn: sqlite3.Connection) -> list[dict]:
    """Возвращает все теги с количеством записей."""
    rows = conn.execute(
        """SELECT t.id, t.name, t.slug, t.created_at,
                  (SELECT COUNT(*) FROM wall_post_tags wpt WHERE wpt.tag_id = t.id)
                  + (SELECT COUNT(*) FROM forum_post_tags fpt WHERE fpt.tag_id = t.id) AS total
           FROM tags t
           ORDER BY total DESC, t.name""",
    ).fetchall()
    return [dict(r) for r in rows]


def get_active_webhooks(conn: sqlite3.Connection, event: str) -> list[dict]:
    """Возвращает активные вебхуки, подписанные на событие."""
    pattern = "%,{},%".format(event)
    rows = conn.execute(
        """SELECT id, url, events, description FROM webhooks
           WHERE is_active = 1 AND (',' || events || ',') LIKE ?""",
        (pattern,),
    ).fetchall()
    return [dict(r) for r in rows]


import urllib.request
import json as _json


def send_webhook(url: str, payload: dict) -> None:
    """Отправляет вебхук (не блокирует основной поток критично)."""
    try:
        data = _json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json", "User-Agent": "FludilkaWebhook/1.0"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5)
    except Exception:
        pass


def publish_due_scheduled_posts(conn: sqlite3.Connection) -> int:
    """Опубликовывает запланированные посты, время которых наступило. Возвращает количество опубликованных."""
    now = now_str()
    due = conn.execute(
        """SELECT id, author_id, owner_id, text, photo, album
           FROM scheduled_posts
           WHERE published = 0 AND publish_at <= ?
           ORDER BY id ASC""",
        (now,),
    ).fetchall()
    count = 0
    for row in due:
        conn.execute(
            """INSERT INTO wall_posts
               (author_id, owner_id, text, photo, album, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (row["author_id"], row["owner_id"], row["text"], row["photo"], row["album"], row["publish_at"]),
        )
        conn.execute(
            "UPDATE scheduled_posts SET published = 1 WHERE id = ?", (row["id"],)
        )
        count += 1
    return count


def _setup_fts(conn: sqlite3.Connection) -> None:
    """Создаёт FTS5-виртуальные таблицы и триггеры для поиска."""
    try:
        conn.executescript("""
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_wall_posts USING fts5(
            text, content='wall_posts', content_rowid='id'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_forum_posts USING fts5(
            text, content='forum_posts', content_rowid='id'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_users USING fts5(
            username, status, content='users', content_rowid='id'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_audio_tracks USING fts5(
            artist, title, content='audio_tracks', content_rowid='id'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_polls USING fts5(
            question, content='polls', content_rowid='id'
        );
        """)
    except sqlite3.OperationalError:
        # FTS5 не доступен в этой сборке SQLite — поиск останется на LIKE.
        return

    # Триггеры для синхронизации FTS с исходными таблицами.
    triggers = [
        """CREATE TRIGGER IF NOT EXISTS fts_wall_ai AFTER INSERT ON wall_posts BEGIN
            INSERT INTO fts_wall_posts(rowid, text) VALUES (new.id, new.text);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_wall_ad AFTER DELETE ON wall_posts BEGIN
            INSERT INTO fts_wall_posts(fts_wall_posts, rowid, text) VALUES('delete', old.id, old.text);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_wall_au AFTER UPDATE ON wall_posts BEGIN
            INSERT INTO fts_wall_posts(fts_wall_posts, rowid, text) VALUES('delete', old.id, old.text);
            INSERT INTO fts_wall_posts(rowid, text) VALUES (new.id, new.text);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_forum_ai AFTER INSERT ON forum_posts BEGIN
            INSERT INTO fts_forum_posts(rowid, text) VALUES (new.id, new.text);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_forum_ad AFTER DELETE ON forum_posts BEGIN
            INSERT INTO fts_forum_posts(fts_forum_posts, rowid, text) VALUES('delete', old.id, old.text);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_forum_au AFTER UPDATE ON forum_posts BEGIN
            INSERT INTO fts_forum_posts(fts_forum_posts, rowid, text) VALUES('delete', old.id, old.text);
            INSERT INTO fts_forum_posts(rowid, text) VALUES (new.id, new.text);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_users_ai AFTER INSERT ON users BEGIN
            INSERT INTO fts_users(rowid, username, status) VALUES (new.id, new.username, new.status);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_users_ad AFTER DELETE ON users BEGIN
            INSERT INTO fts_users(fts_users, rowid, username, status) VALUES('delete', old.id, old.username, old.status);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_users_au AFTER UPDATE ON users BEGIN
            INSERT INTO fts_users(fts_users, rowid, username, status) VALUES('delete', old.id, old.username, old.status);
            INSERT INTO fts_users(rowid, username, status) VALUES (new.id, new.username, new.status);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_audio_ai AFTER INSERT ON audio_tracks BEGIN
            INSERT INTO fts_audio_tracks(rowid, artist, title) VALUES (new.id, new.artist, new.title);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_audio_ad AFTER DELETE ON audio_tracks BEGIN
            INSERT INTO fts_audio_tracks(fts_audio_tracks, rowid, artist, title) VALUES('delete', old.id, old.artist, old.title);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_audio_au AFTER UPDATE ON audio_tracks BEGIN
            INSERT INTO fts_audio_tracks(fts_audio_tracks, rowid, artist, title) VALUES('delete', old.id, old.artist, old.title);
            INSERT INTO fts_audio_tracks(rowid, artist, title) VALUES (new.id, new.artist, new.title);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_polls_ai AFTER INSERT ON polls BEGIN
            INSERT INTO fts_polls(rowid, question) VALUES (new.id, new.question);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_polls_ad AFTER DELETE ON polls BEGIN
            INSERT INTO fts_polls(fts_polls, rowid, question) VALUES('delete', old.id, old.question);
        END""",
        """CREATE TRIGGER IF NOT EXISTS fts_polls_au AFTER UPDATE ON polls BEGIN
            INSERT INTO fts_polls(fts_polls, rowid, question) VALUES('delete', old.id, old.question);
            INSERT INTO fts_polls(rowid, question) VALUES (new.id, new.question);
        END""",
    ]
    for ddl in triggers:
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass

    # Заполняем FTS существующими данными (если таблицы только что созданы).
    try:
        conn.execute("INSERT INTO fts_wall_posts(fts_wall_posts) VALUES('rebuild')")
        conn.execute("INSERT INTO fts_forum_posts(fts_forum_posts) VALUES('rebuild')")
        conn.execute("INSERT INTO fts_users(fts_users) VALUES('rebuild')")
        conn.execute("INSERT INTO fts_audio_tracks(fts_audio_tracks) VALUES('rebuild')")
        conn.execute("INSERT INTO fts_polls(fts_polls) VALUES('rebuild')")
    except sqlite3.OperationalError:
        pass


def audit_log(
    conn: sqlite3.Connection,
    admin_id: int,
    action: str,
    target_type: str = "",
    target_id: int = 0,
    details: str = "",
    ip: str = "",
) -> None:
    """Записывает действие администратора в аудит-лог."""
    conn.execute(
        """INSERT INTO admin_audit_log
           (admin_id, action, target_type, target_id, details, ip, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (admin_id, action, target_type, target_id, details, ip, now_str()),
    )


def init_db() -> None:
    """Создаёт таблицы, разделы форума и демо-данные (однократно)."""
    ensure_dirs()
    with db() as conn:
        conn.executescript(SCHEMA)
        _migrate_schema(conn)
        _setup_fts(conn)
        _seed_sections(conn)
        _seed_demo(conn)
