#!/usr/bin/env python
"""Панель управления Флудилкой.su для Windows-консоли.

Запускается из Start_Fludilka.bat, но умеет и команды:
    python app/dashboard.py start|background|stop|status|backup|restore|
                           reset-db|users|create-user|reset-password|
                           install|logs|open|folder|menu
"""

import getpass
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from app import database, utils  # noqa: E402

BASE_URL = "http://127.0.0.1:8000"
HOST = "127.0.0.1"
PORT = 8000
DB_PATH = Path(database.DB_PATH)
UPLOAD_DIR = Path(utils.UPLOAD_DIR)
BACKUP_DIR = PROJECT_DIR / "backups"
LOG_DIR = PROJECT_DIR / "logs"
LOG_FILE = LOG_DIR / "server.log"
PID_FILE = PROJECT_DIR / ".server.pid"
LOGO_FILE = PROJECT_DIR / "logo.txt"

BACKUP_NAME = "fludilka_backup_*.zip"


# ---------------------------------------------------------------------------
# Вспомогательное
# ---------------------------------------------------------------------------


def print_logo():
    try:
        print(LOGO_FILE.read_text(encoding="utf-8"))
    except OSError:
        print("Флудилка.su — ламповый уголок рунета образца 2007 года")


def line(char="-", width=72):
    print(char * width)


def is_server_up(timeout=1.0):
    try:
        with urllib.request.urlopen(BASE_URL + "/healthz", timeout=timeout) as response:
            if response.status != 200:
                return False
            data = json.loads(response.read().decode("utf-8"))
            return data.get("status") == "ok"
    except Exception:
        return False


def open_site():
    try:
        webbrowser.open(BASE_URL)
        print(f"Браузер: {BASE_URL}")
    except Exception as exc:
        print(f"Не удалось открыть браузер: {exc}. Открой {BASE_URL} вручную.")


def open_when_ready():
    for _ in range(60):
        if is_server_up(0.7):
            break
        time.sleep(0.5)
    open_site()


def port_pids():
    if os.name != "nt":
        return set()
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue).OwningProcess",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return {int(value) for value in result.stdout.split() if value.strip().isdigit()}
    except Exception:
        return set()


def server_command(reload=False):
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        HOST,
        "--port",
        str(PORT),
    ]
    if reload:
        command.insert(4, "--reload")
    return command


def directory_size(path: Path):
    total = 0
    count = 0
    if not path.exists():
        return 0, 0
    for item in path.rglob("*"):
        if item.is_file():
            total += item.stat().st_size
            count += 1
    return total, count


def human_size(size):
    if size < 1024:
        return f"{size} Б"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} КБ"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} МБ"
    return f"{size / (1024 * 1024 * 1024):.2f} ГБ"


def timed_input(prompt, timeout, default):
    """Ввод с таймаутом (Windows), чтобы автозапуск сработал без нажатий."""
    sys.stdout.write(prompt)
    sys.stdout.flush()
    if os.name != "nt":
        try:
            value = input()
        except EOFError:
            return default
        return value.strip() or default

    import msvcrt

    buffer = ""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if msvcrt.kbhit():
            char = msvcrt.getwch()
            if char in ("\r", "\n"):
                sys.stdout.write("\n")
                return buffer.strip() or default
            if char == "\x1b":
                sys.stdout.write("\n")
                return "0"
            if char in ("\b", "\x7f"):
                if buffer:
                    buffer = buffer[:-1]
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if char.isprintable():
                buffer += char
                sys.stdout.write(char)
                sys.stdout.flush()
        time.sleep(0.05)
    sys.stdout.write("\n")
    return buffer.strip() or default


# ---------------------------------------------------------------------------
# Запуск и остановка
# ---------------------------------------------------------------------------


def start_foreground():
    print_logo()
    print()
    if is_server_up():
        print("Сервер уже запущен. Открываю сайт...")
        open_site()
        return

    print("Запускаю сервер Флудилки...")
    print(f"Адрес: {BASE_URL}")
    print("Браузер откроется автоматически, как только сервер ответит.")
    print("Остановить сервер: Ctrl+C.")
    line()

    opener = threading.Timer(2.0, open_when_ready)
    opener.daemon = True
    opener.start()

    try:
        code = subprocess.call(server_command(reload=True), cwd=str(PROJECT_DIR))
    except KeyboardInterrupt:
        code = 0
    print()
    line()
    print(f"Сервер остановлен (код {code}).")


def start_background():
    if is_server_up():
        print("Сервер уже запущен в фоне. Открываю сайт...")
        open_site()
        return

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP

    with open(LOG_FILE, "ab") as log:
        process = subprocess.Popen(
            server_command(reload=False),
            cwd=str(PROJECT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )

    PID_FILE.write_text(str(process.pid), encoding="utf-8")
    print(f"Запускаю в фоне (PID {process.pid}), жду ответа сервера...")

    for _ in range(40):
        if is_server_up(0.7):
            break
        if process.poll() is not None:
            break
        time.sleep(0.5)

    if is_server_up():
        print("Сервер работает в фоне.")
        open_site()
        print(f"Логи: {LOG_FILE}")
    else:
        print("Сервер не поднялся. Последние строки лога:")
        line()
        show_logs(25)


def stop_server():
    pids = set(port_pids())
    if PID_FILE.exists():
        try:
            pids.add(int(PID_FILE.read_text(encoding="utf-8").strip()))
        except (ValueError, OSError):
            pass
    pids.discard(os.getpid())

    if not pids:
        print("Сервер не запущен (или не удалось найти процесс на порту 8000).")
        PID_FILE.unlink(missing_ok=True)
        return

    for pid in sorted(pids):
        print(f"Останавливаю процесс {pid}...")
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
        )
    PID_FILE.unlink(missing_ok=True)
    time.sleep(0.7)
    if is_server_up(0.5):
        print("Порт всё ещё отвечает. Возможно, сервер запущен из другого окна.")
    else:
        print("Сервер остановлен.")


# ---------------------------------------------------------------------------
# Статус
# ---------------------------------------------------------------------------


def show_status():
    print("=== Статус Флудилки ===")
    print(f"Проект: {PROJECT_DIR}")
    print(f"Сайт:   {BASE_URL} — {'РАБОТАЕТ' if is_server_up() else 'не отвечает'}")
    print(f"Python: {sys.version.split()[0]} ({sys.executable})")

    if PID_FILE.exists():
        print(f"PID-файл: {PID_FILE.read_text(encoding='utf-8').strip()}")
    else:
        print("PID-файл: нет (сервер запускался не из панели или уже остановлен)")

    if DB_PATH.exists():
        print(f"База:   {DB_PATH} ({human_size(DB_PATH.stat().st_size)})")
        try:
            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            tables = {
                "users": "пользователей",
                "wall_posts": "записей на стене",
                "forum_threads": "тем",
                "forum_posts": "сообщений форума",
                "audio_tracks": "треков",
                "messages": "писем",
            }
            for table, label in tables.items():
                try:
                    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    print(f"  {label}: {count}")
                except sqlite3.Error:
                    print(f"  {label}: таблица ещё не создана")
            conn.close()
        except sqlite3.Error as exc:
            print(f"  Не удалось прочитать базу: {exc}")
    else:
        print("База:   ещё не создана (создастся при первом запуске)")

    total, count = directory_size(UPLOAD_DIR)
    print(f"Файлы:  {UPLOAD_DIR} — {count} шт., {human_size(total)}")
    backups = list(BACKUP_DIR.glob(BACKUP_NAME)) if BACKUP_DIR.exists() else []
    print(f"Бэкапы: {len(backups)} шт.")
    print(f"Venv:   {'есть' if (PROJECT_DIR / 'venv' / 'Scripts' / 'python.exe').exists() else 'НЕТ'}")
    line()


# ---------------------------------------------------------------------------
# Резервные копии
# ---------------------------------------------------------------------------


def make_backup(quiet=False):
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = BACKUP_DIR / f"fludilka_backup_{stamp}.zip"

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_db = Path(temp_dir) / "fludilka.db"
        if DB_PATH.exists():
            source = sqlite3.connect(DB_PATH)
            destination = sqlite3.connect(temp_db)
            try:
                source.backup(destination)
            finally:
                source.close()
                destination.close()

        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            if temp_db.exists():
                archive.write(temp_db, "fludilka.db")
            if UPLOAD_DIR.exists():
                for path in UPLOAD_DIR.rglob("*"):
                    if path.is_file():
                        relative = path.relative_to(UPLOAD_DIR).as_posix()
                        archive.write(path, "uploads/" + relative)
            secret = PROJECT_DIR / ".session_secret"
            if secret.exists():
                archive.write(secret, ".session_secret")

    if not quiet:
        print(f"Резервная копия создана: {target}")
        print(f"Размер: {human_size(target.stat().st_size)}")
    return target


def restore_backup():
    backups = sorted(BACKUP_DIR.glob(BACKUP_NAME), reverse=True) if BACKUP_DIR.exists() else []
    if not backups:
        print("Резервных копий нет. Сначала сделай бэкап (пункт 6).")
        return

    print("Доступные копии (свежие сверху):")
    for index, path in enumerate(backups[:12], start=1):
        modified = datetime.fromtimestamp(path.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
        print(f"  {index}. {path.name}  {modified}  {human_size(path.stat().st_size)}")
    raw = input("Номер копии (Enter = 1, 0 = отмена): ").strip() or "1"
    if raw == "0":
        return
    try:
        selected = backups[int(raw) - 1]
    except (ValueError, IndexError):
        print("Нет такой копии.")
        return

    confirm = input(
        f"Восстановить {selected.name}? Текущие данные будут сохранены в бэкап. [y/N]: "
    ).strip().lower()
    if confirm not in ("y", "yes", "д", "да"):
        return

    if is_server_up():
        print("Сервер сейчас работает. Его лучше остановить перед восстановлением.")
        answer = input("Остановить сервер? [Y/n]: ").strip().lower()
        if answer not in ("n", "no", "н", "нет"):
            stop_server()

    auto = make_backup(quiet=True)
    print(f"Текущие данные сохранены: {auto.name}")

    for suffix in ("", "-wal", "-shm"):
        path = Path(str(DB_PATH) + suffix)
        if path.exists():
            path.unlink()

    restored = 0
    with tempfile.TemporaryDirectory() as temp_dir:
        temp_root = Path(temp_dir)
        with zipfile.ZipFile(selected) as archive:
            for info in archive.infolist():
                normalized = os.path.normpath(info.filename).replace("\\", "/")
                if (
                    normalized in ("", ".", "..")
                    or normalized.startswith("../")
                    or normalized.startswith("/")
                ):
                    continue
                allowed = (
                    normalized == "fludilka.db"
                    or normalized == ".session_secret"
                    or normalized == "uploads"
                    or normalized.startswith("uploads/")
                )
                if not allowed:
                    continue
                archive.extract(info, temp_root)
                restored += 1

        restored_db = temp_root / "fludilka.db"
        if restored_db.exists():
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(restored_db, DB_PATH)

        restored_uploads = temp_root / "uploads"
        if restored_uploads.exists():
            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            for path in restored_uploads.rglob("*"):
                if path.is_file():
                    target = UPLOAD_DIR / path.relative_to(restored_uploads)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)

        restored_secret = temp_root / ".session_secret"
        if restored_secret.exists():
            shutil.copy2(restored_secret, PROJECT_DIR / ".session_secret")

    print(f"Восстановлено файлов: {restored}.")
    print("Запусти сервер заново: пункт 1 или Start_Fludilka.bat.")


# ---------------------------------------------------------------------------
# Пользователи и база
# ---------------------------------------------------------------------------


def list_users():
    if not DB_PATH.exists():
        print("База ещё не создана. Запусти сервер хотя бы раз.")
        return
    with database.db() as conn:
        rows = conn.execute(
            """SELECT id, username, rating, is_admin, konami_used, theme, created_at, last_seen
               FROM users ORDER BY id"""
        ).fetchall()
    if not rows:
        print("Пользователей нет.")
        return
    print(f"{'ID':>4}  {'Логин':<18} {'Рейтинг':>8}  {'Админ':<5} {'Бункер':<7} {'Тема':<8} Создан")
    line()
    for row in rows:
        print(
            f"{row['id']:>4}  {row['username']:<18} {row['rating']:>7.0f}%  "
            f"{'да' if row['is_admin'] else 'нет':<5} "
            f"{'да' if row['konami_used'] else 'нет':<7} "
            f"{row['theme']:<8} {row['created_at'][:10]}"
        )
    line()


def create_user():
    username = input("Логин (3–20 символов): ").strip()
    if not utils.valid_username(username):
        print("Недопустимый логин. Разрешены буквы, цифры, дефис и подчёркивание.")
        return
    with database.db() as conn:
        exists = conn.execute(
            "SELECT id FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if exists:
            print("Такой логин уже занят.")
            return
        password = getpass.getpass("Пароль (4–64 символа): ")
        if len(password) < 4 or len(password) > 64:
            print("Пароль должен быть от 4 до 64 символов.")
            return
        password2 = getpass.getpass("Пароль ещё раз: ")
        if password != password2:
            print("Пароли не совпадают.")
            return
        now = database.now_str()
        conn.execute(
            """INSERT INTO users
               (username, username_lower, password_hash, avatar, status, rating, theme,
                is_admin, konami_used, created_at, last_seen)
               VALUES (?, ?, ?, '', '', 100, 'classic', 0, 0, ?, ?)""",
            (username, username.casefold(), database.hash_password(password), now, now),
        )
    print(f"Пользователь {username} создан.")


def reset_password():
    username = input("Логин пользователя: ").strip()
    with database.db() as conn:
        row = conn.execute(
            "SELECT id, username FROM users WHERE username_lower = ?", (username.casefold(),)
        ).fetchone()
        if row is None:
            print("Пользователь не найден.")
            return
        password = getpass.getpass("Новый пароль (4–64): ")
        if len(password) < 4 or len(password) > 64:
            print("Пароль должен быть от 4 до 64 символов.")
            return
        password2 = getpass.getpass("Новый пароль ещё раз: ")
        if password != password2:
            print("Пароли не совпадают.")
            return
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (database.hash_password(password), row["id"]),
        )
    print(f"Пароль пользователя {row['username']} изменён.")


def reset_database():
    print("ВНИМАНИЕ: база будет удалена и создана заново с демо-данными.")
    print("Загруженные файлы (аватарки, граффити, аудио) останутся на месте.")
    confirm = input("Напиши RESET для подтверждения: ").strip()
    if confirm != "RESET":
        print("Отменено.")
        return
    if is_server_up():
        print("Останавливаю работающий сервер...")
        stop_server()
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(DB_PATH) + suffix)
        if path.exists():
            path.unlink()
    database.init_db()
    print("База пересоздана.")
    print(f"Пароли записаны в {database.CREDENTIALS_PATH}")


# ---------------------------------------------------------------------------
# Прочее
# ---------------------------------------------------------------------------


def install_dependencies():
    print("Обновляю pip и ставлю зависимости из requirements.txt...")
    subprocess.call([sys.executable, "-m", "pip", "install", "--upgrade", "pip"])
    code = subprocess.call(
        [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
        cwd=str(PROJECT_DIR),
    )
    print("Готово." if code == 0 else f"pip завершился с кодом {code}.")


def show_logs(count=60):
    if not LOG_FILE.exists():
        print("Файла логов нет: сервер ещё не запускался в фоновом режиме.")
        return
    lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    print(f"=== Последние {min(count, len(lines))} строк {LOG_FILE.name} ===")
    for text in lines[-count:]:
        print(text)


def open_folder():
    try:
        os.startfile(str(PROJECT_DIR))  # type: ignore[attr-defined]
        print(f"Открыта папка: {PROJECT_DIR}")
    except Exception as exc:
        print(f"Не удалось открыть папку: {exc}")


def show_help():
    print("Команды панели:")
    print("  start            запустить сервер с браузером (Ctrl+C — стоп)")
    print("  background       запустить сервер в фоне")
    print("  stop             остановить сервер")
    print("  status           статус и статистика")
    print("  backup           резервная копия базы и uploads")
    print("  restore          восстановить из резервной копии")
    print("  reset-db         пересоздать базу (опасно)")
    print("  users            список пользователей")
    print("  create-user      создать пользователя")
    print("  reset-password   сменить пароль пользователя")
    print("  install          установить/обновить зависимости")
    print("  logs             последние строки лога")
    print("  open             открыть сайт в браузере")
    print("  folder           открыть папку проекта")
    print("  menu             интерактивное меню (по умолчанию)")


def print_menu():
    print("╔══════════════════════════════════════════════════════════════════╗")
    print("║            ПАНЕЛЬ УПРАВЛЕНИЯ FLUDILKA.SU [2007]                  ║")
    print("╠══════════════════════════════════════════════════════════════════╣")
    print("║  1. Запустить сервер (браузер откроется сам)                      ║")
    print("║  2. Запустить сервер в фоне                                       ║")
    print("║  3. Остановить сервер                                             ║")
    print("║  4. Статус и статистика                                           ║")
    print("║  5. Открыть сайт в браузере                                       ║")
    print("║  6. Резервная копия (база + uploads)                              ║")
    print("║  7. Восстановить из резервной копии                               ║")
    print("║  8. Список пользователей                                          ║")
    print("║  9. Создать пользователя                                          ║")
    print("║ 10. Сбросить пароль пользователя                                  ║")
    print("║ 11. Пересоздать базу (осторожно!)                                 ║")
    print("║ 12. Установить/обновить зависимости                               ║")
    print("║ 13. Логи сервера                                                  ║")
    print("║ 14. Открыть папку проекта                                         ║")
    print("║  0. Выход                                                         ║")
    print("╚══════════════════════════════════════════════════════════════════╝")


def menu():
    first_run = True
    while True:
        print_menu()
        if first_run:
            print("Через 8 секунд автоматически запустится сервер (Enter — запустить сейчас).")
            choice = timed_input("Команда: ", 8, "1")
            first_run = False
        else:
            try:
                choice = input("Команда: ").strip() or "0"
            except (EOFError, KeyboardInterrupt):
                print()
                return

        print()
        if choice == "1":
            start_foreground()
        elif choice == "2":
            start_background()
        elif choice == "3":
            stop_server()
        elif choice == "4":
            show_status()
        elif choice == "5":
            open_site()
        elif choice == "6":
            make_backup()
        elif choice == "7":
            restore_backup()
        elif choice == "8":
            list_users()
        elif choice == "9":
            create_user()
        elif choice == "10":
            reset_password()
        elif choice == "11":
            reset_database()
        elif choice == "12":
            install_dependencies()
        elif choice == "13":
            show_logs()
        elif choice == "14":
            open_folder()
        elif choice == "0":
            print("Пока. Верни мне мой 2007-й!")
            return
        else:
            print("Нет такой команды. Введи число от 0 до 14.")

        print()
        line("=")
        print()


COMMANDS = {
    "start": start_foreground,
    "background": start_background,
    "stop": stop_server,
    "status": show_status,
    "backup": make_backup,
    "restore": restore_backup,
    "reset-db": reset_database,
    "users": list_users,
    "create-user": create_user,
    "reset-password": reset_password,
    "install": install_dependencies,
    "logs": show_logs,
    "open": open_site,
    "folder": open_folder,
    "help": show_help,
}


def main():
    args = sys.argv[1:]
    if not args or args[0].lower() in ("menu", "dashboard"):
        print_logo()
        print()
        print_menu()
        menu()
        return

    command = args[0].lower()
    action = COMMANDS.get(command)
    if action is None:
        print(f"Неизвестная команда: {command}")
        print()
        show_help()
        return
    action()


if __name__ == "__main__":
    main()
