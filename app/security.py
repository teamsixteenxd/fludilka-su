"""Небольшие защитные механизмы: IP, Origin-проверка и rate limit."""

import threading
import time
from urllib.parse import urlsplit

from fastapi import Request

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def client_ip(request: Request) -> str:
    """Возвращает IP с учётом Cloudflare/прокси."""
    for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
        value = request.headers.get(header)
        if value:
            return value.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def is_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https" or request.url.scheme == "https"


def origin_ok(request: Request) -> bool:
    """Проверяет Origin/Referer для небезопасных методов.

    Это дешёвая CSRF-защита без токенов: чужая страница не сможет
    отправить POST с нашего домена. Запросы без Origin/Referer (curl,
    тесты) не блокируются.
    """
    if request.method.upper() not in UNSAFE_METHODS:
        return True

    # Современные браузеры сами сообщают, свой это запрос или чужой.
    fetch_site = (request.headers.get("sec-fetch-site") or "").lower()
    if fetch_site == "cross-site":
        return False
    if fetch_site in ("same-origin", "same-site", "none"):
        return True

    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return True
    if source == "null":
        return False

    expected = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    )
    expected = expected.split(",")[0].strip().casefold()
    actual = urlsplit(source).netloc.split(",")[0].strip().casefold()
    return bool(expected and actual == expected)


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._last_cleanup = time.monotonic()

    def allow(self, key: str, limit: int, window: int) -> bool:
        now = time.monotonic()
        with self._lock:
            if now - self._last_cleanup > 300:
                cutoff = now - 3600
                self._hits = {
                    bucket: [stamp for stamp in stamps if stamp >= cutoff]
                    for bucket, stamps in self._hits.items()
                }
                self._hits = {bucket: stamps for bucket, stamps in self._hits.items() if stamps}
                self._last_cleanup = now

            stamps = [stamp for stamp in self._hits.get(key, []) if now - stamp < window]
            if len(stamps) >= limit:
                self._hits[key] = stamps
                return False
            stamps.append(now)
            self._hits[key] = stamps
            return True


limiter = RateLimiter()


def check_rate(request: Request, bucket: str, limit: int, window: int) -> bool:
    return limiter.allow(f"{bucket}:{client_ip(request)}", limit, window)
