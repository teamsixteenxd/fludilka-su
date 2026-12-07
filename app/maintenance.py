"""Фоновые резервные копии и здоровье диска.

По умолчанию раз в 24 часа рядом с проектом создаётся zip с базой и uploads.
Отключить: FLUDILKA_DISABLE_BACKUP=1. Интервал: FLUDILKA_BACKUP_HOURS.
"""

import asyncio
import logging
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from . import database, utils

log = logging.getLogger("fludilka.backup")

PROJECT_DIR = Path(database.BASE_DIR)
BACKUP_DIR = Path(os.environ.get("FLUDILKA_BACKUP_DIR", PROJECT_DIR / "backups"))
DB_PATH = Path(database.DB_PATH)
UPLOAD_DIR = Path(utils.UPLOAD_DIR)
KEEP = int(os.environ.get("FLUDILKA_BACKUP_KEEP", "14"))
INTERVAL_HOURS = max(1, int(os.environ.get("FLUDILKA_BACKUP_HOURS", "24")))
DISABLED = os.environ.get("FLUDILKA_DISABLE_BACKUP", "").lower() in ("1", "true", "yes")
MIRROR_DIR = Path(os.environ.get("FLUDILKA_BACKUP_MIRROR_DIR", "")) if os.environ.get("FLUDILKA_BACKUP_MIRROR_DIR") else None
MIRROR_KEEP = int(os.environ.get("FLUDILKA_BACKUP_MIRROR_KEEP", "7"))

_lock = asyncio.Lock()


def _latest_backup() -> Path | None:
    if not BACKUP_DIR.exists():
        return None
    files = sorted(BACKUP_DIR.glob("fludilka_backup_*.zip"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def _make_backup_sync() -> Path | None:
    if DISABLED or not DB_PATH.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = BACKUP_DIR / f"fludilka_backup_{stamp}.zip"

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_db = Path(temp_dir) / "fludilka.db"
        source = sqlite3.connect(DB_PATH)
        destination = sqlite3.connect(temp_db)
        try:
            source.backup(destination)
        finally:
            source.close()
            destination.close()

        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(temp_db, "fludilka.db")
            if UPLOAD_DIR.exists():
                for path in UPLOAD_DIR.rglob("*"):
                    if path.is_file():
                        archive.write(path, path.relative_to(UPLOAD_DIR.parent))

    backups = sorted(BACKUP_DIR.glob("fludilka_backup_*.zip"), key=lambda p: p.stat().st_mtime)
    for old in backups[:-KEEP]:
        try:
            old.unlink()
        except OSError:
            pass

    # Зеркалируем последнюю копию во внешнюю папку, если настроена.
    if MIRROR_DIR is not None:
        latest = _latest_backup()
        if latest is not None:
            try:
                MIRROR_DIR.mkdir(parents=True, exist_ok=True)
                mirror_target = MIRROR_DIR / latest.name
                if not mirror_target.exists():
                    shutil.copy2(latest, mirror_target)
                # Очищаем старые копии в зеркале.
                mirror_files = sorted(MIRROR_DIR.glob("fludilka_backup_*.zip"), key=lambda p: p.stat().st_mtime)
                for old in mirror_files[:-MIRROR_KEEP]:
                    try:
                        old.unlink()
                    except OSError:
                        pass
            except OSError:
                log.exception("Не удалось зеркалировать резервную копию")

    log.info("Создана резервная копия %s", target.name)
    return target


async def make_backup() -> Path | None:
    if DISABLED:
        return None
    async with _lock:
        return await asyncio.to_thread(_make_backup_sync)


async def auto_backup_loop() -> None:
    if DISABLED:
        return
    last = _latest_backup()
    due = last is None or datetime.now() - datetime.fromtimestamp(last.stat().st_mtime) > timedelta(hours=INTERVAL_HOURS)
    if due:
        try:
            await make_backup()
        except Exception:
            log.exception("Не удалось создать автоматическую резервную копию")
    while True:
        await asyncio.sleep(INTERVAL_HOURS * 3600)
        try:
            await make_backup()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Не удалось создать автоматическую резервную копию")


def disk_health() -> dict:
    usage = shutil.disk_usage(str(DB_PATH.parent if DB_PATH.parent.exists() else PROJECT_DIR))
    latest = _latest_backup()
    return {
        "disk_total": usage.total,
        "disk_free": usage.free,
        "backup_dir": str(BACKUP_DIR),
        "mirror_dir": str(MIRROR_DIR) if MIRROR_DIR else "",
        "last_backup": latest.name if latest else "",
        "auto_backup": not DISABLED,
        "interval_hours": INTERVAL_HOURS,
    }
