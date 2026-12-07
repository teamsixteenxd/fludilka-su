"""Пути хранения данных Флудилки.

По умолчанию база и uploads лежат рядом с проектом. Если рядом есть
storage.json, можно вынести данные на другой диск (например, на флешку).

Порядок выбора:
1. Переменные окружения FLUDILKA_DB_PATH и FLUDILKA_UPLOADS_DIR.
2. Файл storage.json в корне проекта.
3. Папка проекта (fludilka.db и uploads/).

Пример storage.json:

    {
      "db_path": "F:\\\\ФлудилкаСу\\\\fludilka.db",
      "uploads_path": "F:\\\\ФлудилкаСу\\\\uploads"
    }

Относительные пути считаются от корня проекта.
"""

import json
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "storage.json")


def _absolute(path: str) -> str:
    path = os.path.expanduser(str(path).strip())
    if not os.path.isabs(path):
        path = os.path.join(BASE_DIR, path)
    return os.path.abspath(path)


def _load_config() -> dict:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _resolve_paths():
    config = _load_config()
    db_path = os.environ.get("FLUDILKA_DB_PATH") or config.get("db_path")
    uploads_path = (
        os.environ.get("FLUDILKA_UPLOADS_DIR")
        or config.get("uploads_path")
        or config.get("uploads_dir")
    )

    if not db_path:
        db_path = os.path.join(BASE_DIR, "fludilka.db")
    if not uploads_path:
        uploads_path = os.path.join(BASE_DIR, "uploads")

    return _absolute(db_path), _absolute(uploads_path)


DB_PATH, UPLOAD_DIR = _resolve_paths()


def ensure_dirs() -> None:
    """Создаёт папки для базы и загрузок (в том числе на флешке)."""
    db_folder = os.path.dirname(DB_PATH)
    if db_folder:
        os.makedirs(db_folder, exist_ok=True)
    os.makedirs(UPLOAD_DIR, exist_ok=True)
