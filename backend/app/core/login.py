"""Sign-in links for the online review page.

Email links carry a short-lived token; opening one sets a longer session cookie. Both are an
expiry plus an HMAC of it under STUDIO_ACCESS_KEY, checked by the Next.js proxy
(frontend/lib/session.ts uses the same format), so there is no password to remember.
"""
import hashlib
import hmac
import time

from app.core.config import get_settings

LOGIN_DAYS = 14


def sign(purpose: str, days: int) -> str:
    key = get_settings().studio_access_key_value or ""
    exp = int(time.time()) + days * 86400
    sig = hmac.new(key.encode(), f"{purpose}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{exp}.{sig}"


def login_token() -> str:
    return sign("login", LOGIN_DAYS)


def is_online(url: str) -> bool:
    return not any(h in url for h in ("127.0.0.1", "localhost"))
