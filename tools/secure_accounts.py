#!/usr/bin/env python
"""Меняет пароли admin и демо-аккаунтов на случайные.

Пароли не печатаются в консоль: они сохраняются в .credentials.txt рядом
с проектом. Перед изменением создаётся резервная копия базы.

Использование:
    venv\\Scripts\\python.exe tools\\secure_accounts.py
"""

import os
import secrets
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from app import database  # noqa: E402

TARGETS = ["admin", "KrivoyGraf", "DJ_Vint", "Lena2007"]
BACKUP_DIR = Path(os.environ.get("FLUDILKA_BACKUP_DIR", PROJECT_DIR / "backups"))


def backup_database() -> Path | None:
    source_path = Path(database.DB_PATH)
    if not source_path.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = BACKUP_DIR / f"accounts_before_secure_{stamp}.db"
    source = sqlite3.connect(source_path)
    destination = sqlite3.connect(target)
    try:
        source.backup(destination)
    finally:
        source.close()
        destination.close()
    return target


def main() -> int:
    backup = backup_database()
    if backup is not None:
        print(f"Резервная копия базы: {backup}")

    credentials = []
    with database.db() as conn:
        for username in TARGETS:
            row = conn.execute(
                "SELECT id, username, is_admin FROM users WHERE username_lower = ?",
                (username.casefold(),),
            ).fetchone()
            if row is None:
                continue
            password = secrets.token_urlsafe(14)
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (database.hash_password(password), row["id"]),
            )
            if username == "admin":
                conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (row["id"],))
            credentials.append((row["username"], password))

    if not credentials:
        print("Подходящих аккаунтов не найдено. База не изменена.")
        return 1

    lines = [
        "# Флудилка.su — локальные пароли. Не коммить и не публиковать.",
        f"# Обновлено: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
    ]
    lines.extend(f"{username}: {password}" for username, password in credentials)
    path = Path(database.CREDENTIALS_PATH)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

    print("Пароли обновлены для: " + ", ".join(username for username, _ in credentials))
    print(f"Новые пароли сохранены в: {path}")
    print("Не публикуй этот файл и не коммить его в git.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
