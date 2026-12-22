import hmac

from fastapi import Header, HTTPException

from app.core.config import get_settings


def require_studio_key(x_studio_key: str | None = Header(default=None)) -> None:
    """Only the Next.js proxy, which holds STUDIO_ACCESS_KEY, may call the studio API.

    A wrong or missing key gets 404, so the API doesn't advertise itself.
    """
    expected = get_settings().studio_access_key_value
    if not expected:
        raise HTTPException(status_code=503, detail="STUDIO_ACCESS_KEY is not set. Run setup.bat.")
    if not x_studio_key or not hmac.compare_digest(x_studio_key, expected):
        raise HTTPException(status_code=404, detail="Not found.")
