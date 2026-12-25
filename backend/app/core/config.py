from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# One .env at the repo root, shared with the frontend (startup-daily-studio/.env).
REPO_ROOT = Path(__file__).resolve().parents[3]


def _secret(value: SecretStr | None) -> str | None:
    if value is None:
        return None
    return value.get_secret_value().strip() or None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    # Shared secret between the Next.js proxy and this API. Every /studio route
    # requires it, so nothing else on the machine can start renders or post.
    studio_access_key: SecretStr | None = Field(default=None)

    gemini_api_key: SecretStr | None = Field(default=None)
    postiz_url: str = "https://postiz.crowscap.xyz"
    postiz_api_key: SecretStr | None = Field(default=None)
    postiz_youtube_integration_id: str | None = None

    # Autopilot: daily research -> render -> email for approval -> Postiz.
    youtube_data_api_key: SecretStr | None = Field(default=None)
    resend_api_key: SecretStr | None = Field(default=None)
    approval_email: str | None = None                      # where review emails go
    email_from: str = "Startup Daily Studio <studio@crowscap.xyz>"
    public_url: str = "http://127.0.0.1:3000"              # base of the links in the email
    autopilot_enabled: bool = True
    autopilot_run_at: str = "07:00"                        # local time (WAT) of the daily run
    autopilot_per_day: int = 3                             # Shorts made per run
    post_slots: str = "12:00,18:00"                        # WAT times approved Shorts go out
    utc_offset_hours: int = 1                              # WAT = UTC+1, no daylight saving
    own_channel_id: str = "UC1OOsyVIRC_-TJmd6o_4twg"       # @startupsdaily, for the results in the email

    # Where this copy runs:
    #   "all"   one machine does everything (the default).
    #   "hub"   an always-on server: the review page, approvals and Postiz. It never makes videos;
    #           change requests and "Run now" wait there until the maker picks them up.
    #   "maker" the laptop: researches, renders and handles change requests whenever it is on,
    #           and sends every finished Short to the hub, so approving never needs the laptop.
    studio_role: str = "all"
    hub_url: str | None = None                             # maker only: the hub's base URL (PUBLIC_URL there)

    @property
    def youtube_data_api_key_value(self) -> str | None:
        return _secret(self.youtube_data_api_key)

    @property
    def resend_api_key_value(self) -> str | None:
        return _secret(self.resend_api_key)

    @property
    def studio_access_key_value(self) -> str | None:
        return _secret(self.studio_access_key)

    @property
    def gemini_api_key_value(self) -> str | None:
        return _secret(self.gemini_api_key)

    @property
    def postiz_api_key_value(self) -> str | None:
        return _secret(self.postiz_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
