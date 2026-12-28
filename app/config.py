from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    whatsapp_verify_token: str
    whatsapp_app_secret: str
    whatsapp_access_token: str
    whatsapp_phone_number_id: str
    graph_api_version: str = "v23.0"

    bot_mode: Literal["echo", "claude"] = "echo"
    # Staff phones that get handoff alerts: comma-separated, with country code.
    # Must differ from the bot's own number, which can't message itself.
    staff_whatsapp_numbers: str = ""
    # Approved utility template with two body variables: {{1}} details, {{2}} customer.
    # Without it alerts are plain text, which Meta only delivers to staff who messaged
    # the bot in the last 24 hours.
    staff_alert_template: str = ""
    staff_alert_template_lang: str = "en"

    # Shared Google Calendar for visit requests, and the service account key file that may
    # edit it. Leave empty to send visit requests to staff as alerts only.
    google_calendar_id: str = ""
    google_service_account_file: str = ""

    # Where chats are stored. Empty = a local SQLite file, which Render wipes on restart.
    database_url: str = ""
    # Who may open the staff page: "name:password,name:password". Empty = page switched off.
    staff_logins: str = ""
    # Public address of this service, for links in staff alerts. Render sets it itself.
    render_external_url: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
