"""Утилиты: безопасный BB-код, даты, загрузка файлов, валидация."""

import html
import os
import random
import re
import uuid
from datetime import datetime, timedelta
from io import BytesIO

from PIL import Image, ImageOps

from .storage import UPLOAD_DIR

# Не даём распаковать «бомбу» из пикселей: 40 Мп достаточно для фото.
Image.MAX_IMAGE_PIXELS = 40_000_000

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SLOGANS = [
    "Верни мне мой 2007-й",
    "Без регистрации и СМС (почти)",
    "Осторожно: злой админ и кривые граффити",
    "Твой ламповый андеграунд",
]

MONTHS_GEN = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]

USERNAME_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9_\-]{3,20}$")
_URL_RE = re.compile(r"https?://[^\s<]+")

_ALLOWED_COLORS = {
    "black", "white", "red", "green", "blue", "yellow", "orange", "purple",
    "gray", "grey", "pink", "brown", "cyan", "magenta", "lime", "navy",
    "teal", "maroon", "olive", "silver", "gold", "darkred", "darkblue",
    "darkgreen", "violet", "indigo", "crimson", "tomato", "coral", "salmon",
}


def random_slogan() -> str:
    return random.choice(SLOGANS)


def clean_text(value: str, max_length: int = 5000) -> str:
    """Нормализует пользовательский текст, не трогая BB-коды."""
    if value is None:
        return ""
    value = str(value).replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    value = value.strip()
    if len(value) > max_length:
        value = value[:max_length]
    return value


def valid_username(username: str) -> bool:
    return bool(USERNAME_RE.fullmatch(username or ""))


def bbcode(text: str) -> str:
    """BB-код -> безопасный HTML.

    Сначала экранируется ВЕСЬ ввод, затем вставляются только разрешённые теги.
    Никакой пользовательский HTML в результат не попадает.
    """
    if not text:
        return ""

    s = html.escape(str(text), quote=True)
    s = s.replace("\r\n", "\n").replace("\r", "\n")

    # Ссылки на посты форума: >>15 -> якорь #post-15
    s = re.sub(
        r"&gt;&gt;(\d{1,9})",
        r'<a class="post-ref" href="#post-\1" data-post-ref="\1">&gt;&gt;\1</a>',
        s,
    )

    # Автоматические ссылки (уже экранированные, кавычки безопасны).
    def _link(match: re.Match) -> str:
        url = match.group(0)
        trail = ""
        while url and url[-1] in ".,;:!?)":
            trail = url[-1] + trail
            url = url[:-1]
        if not url:
            return match.group(0)
        return (
            f'<a class="bb-link" href="{url}" target="_blank" '
            f'rel="nofollow noopener noreferrer">{url}</a>{trail}'
        )

    s = _URL_RE.sub(_link, s)

    # [color=...] — только hex или белый список имён.
    def _color_open(match: re.Match) -> str:
        value = match.group(1).strip().lower()
        if re.fullmatch(r"#[0-9a-f]{3}", value) or re.fullmatch(r"#[0-9a-f]{6}", value) or value in _ALLOWED_COLORS:
            return f'<span style="color:{value}">'
        return match.group(0)

    s = re.sub(r"\[color=([A-Za-z0-9#]+)\]", _color_open, s, flags=re.IGNORECASE)
    s = re.sub(r"\[/color\]", "</span>", s, flags=re.IGNORECASE)

    simple_tags = [
        (r"\[b\]", "<strong>"), (r"\[/b\]", "</strong>"),
        (r"\[i\]", "<em>"), (r"\[/i\]", "</em>"),
        (r"\[u\]", '<span class="bb-underline">'), (r"\[/u\]", "</span>"),
        (r"\[s\]", "<s>"), (r"\[/s\]", "</s>"),
    ]
    for pattern, replacement in simple_tags:
        s = re.sub(pattern, replacement, s, flags=re.IGNORECASE)

    s = re.sub(r"\[quote\]", '<blockquote class="bb-quote">', s, flags=re.IGNORECASE)
    s = re.sub(r"\[/quote\]", "</blockquote>", s, flags=re.IGNORECASE)
    s = re.sub(
        r"\[spoiler\]",
        '<details class="bb-spoiler"><summary>Показать спойлер</summary><div class="bb-spoiler-body">',
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"\[/spoiler\]", "</div></details>", s, flags=re.IGNORECASE)

    s = s.replace("\n", "<br>")
    return s


def parse_dt(value):
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def fmt_dt(value) -> str:
    dt = parse_dt(value)
    return dt.strftime("%d.%m.%Y %H:%M") if dt else "—"


def fmt_date(value) -> str:
    dt = parse_dt(value)
    if not dt:
        return "—"
    return f"{dt.day} {MONTHS_GEN[dt.month - 1]} {dt.year}"


def time_ago(value) -> str:
    dt = parse_dt(value)
    if not dt:
        return ""
    now = datetime.now()
    seconds = int((now - dt).total_seconds())
    if seconds < 0:
        return "только что"
    if seconds < 60:
        return "только что"
    if seconds < 3600:
        return f"{seconds // 60} мин. назад"
    if seconds < 86400:
        return f"{seconds // 3600} ч. назад"
    if dt.date() == (now.date() - timedelta(days=1)):
        return "вчера в " + dt.strftime("%H:%M")
    if dt.year == now.year:
        return f"{dt.day} {MONTHS_GEN[dt.month - 1]} в {dt.strftime('%H:%M')}"
    return dt.strftime("%d.%m.%Y")


def format_size(size: int) -> str:
    try:
        size = int(size)
    except (TypeError, ValueError):
        return "0 КБ"
    if size < 1024:
        return f"{size} Б"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} КБ"
    return f"{size / (1024 * 1024):.1f} МБ"


def save_upload(data: bytes, subdir: str, allowed_ext, original_name: str, max_bytes: int = 8 * 1024 * 1024) -> str:
    """Сохраняет файл с безопасным именем и возвращает публичный URL."""
    if not data:
        raise ValueError("Файл пустой.")
    if len(data) > max_bytes:
        raise ValueError(f"Файл слишком большой (максимум {max_bytes // (1024 * 1024)} МБ).")

    ext = os.path.splitext(original_name or "")[1].lower().lstrip(".")
    if not ext:
        ext = "png" if subdir == "graffiti" else "bin"
    if ext not in allowed_ext:
        raise ValueError("Недопустимый формат файла.")

    folder = os.path.join(UPLOAD_DIR, subdir)
    os.makedirs(folder, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{ext}"
    with open(os.path.join(folder, filename), "wb") as fh:
        fh.write(data)
    return f"/uploads/{subdir}/{filename}"


def save_image_upload(
    data: bytes,
    subdir: str,
    original_name: str,
    max_bytes: int = 12 * 1024 * 1024,
    max_size=(1600, 1600),
    quality: int = 82,
    square: bool = False,
) -> str:
    """Сжимает картинку в WebP, убирает метаданные и сохраняет на диск.

    Аватарки обрезаются в квадрат, фотографии и граффити масштабируются
    до max_size с сохранением пропорций. Это заметно экономит место
    на флешке и ускоряет загрузку страниц.
    """
    if not data:
        raise ValueError("Файл пустой.")
    if len(data) > max_bytes:
        raise ValueError(f"Картинка слишком большая (максимум {max_bytes // (1024 * 1024)} МБ).")

    try:
        image = Image.open(BytesIO(data))
        if image.width * image.height > Image.MAX_IMAGE_PIXELS:
            raise ValueError("Слишком большая картинка по пикселям. Уменьши её и попробуй снова.")
        image.load()
    except ValueError:
        raise
    except Exception:
        raise ValueError("Это не картинка или формат не поддерживается. Нужен PNG, JPG, GIF или WEBP.")

    image = ImageOps.exif_transpose(image)
    has_alpha = image.mode in ("RGBA", "LA") or (
        image.mode == "P" and "transparency" in image.info
    )
    image = image.convert("RGBA" if has_alpha else "RGB")

    width = max(1, int(max_size[0]))
    height = max(1, int(max_size[1]))
    resample = getattr(Image, "Resampling", Image).LANCZOS
    if square:
        side = min(width, height)
        image = ImageOps.fit(image, (side, side), method=resample)
    else:
        image.thumbnail((width, height), resample)

    folder = os.path.join(UPLOAD_DIR, subdir)
    os.makedirs(folder, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.webp"

    payload = b""
    for attempt in (quality, max(55, quality - 10), max(45, quality - 20)):
        buffer = BytesIO()
        image.save(buffer, format="WEBP", quality=attempt, method=6)
        payload = buffer.getvalue()
        if len(payload) <= 700 * 1024:
            break

    with open(os.path.join(folder, filename), "wb") as handle:
        handle.write(payload)
    return f"/uploads/{subdir}/{filename}"


def valid_upload_path(path: str, subdir: str, allowed_ext) -> str:
    """Проверяет, что путь указывает на наш загруженный файл нужного типа."""
    if not path:
        return ""
    ext_group = "|".join(sorted(re.escape(ext) for ext in allowed_ext))
    pattern = rf"^/uploads/{re.escape(subdir)}/[a-f0-9]{{32}}\.({ext_group})$"
    return path if re.fullmatch(pattern, path) else ""


def remove_upload(path: str) -> None:
    """Удаляет файл из uploads, если путь безопасен."""
    if not path or not path.startswith("/uploads/"):
        return
    relative = path[len("/uploads/"):]
    target = os.path.abspath(os.path.join(UPLOAD_DIR, relative))
    root = os.path.abspath(UPLOAD_DIR)
    if not target.startswith(root + os.sep):
        return
    try:
        os.remove(target)
    except OSError:
        pass
