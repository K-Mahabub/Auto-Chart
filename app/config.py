"""Application settings, loaded from environment variables / .env."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    # Core
    app_name: str = "AutoChat"
    base_url: str = "http://localhost:8000"  # public URL (ngrok/domain) – used for OAuth redirect
    secret_key: str = "change-me"            # session cookie signing
    fernet_key: str = ""                     # encrypts page access tokens (Fernet.generate_key())
    database_url: str = "mysql+pymysql://autochat:autochat@127.0.0.1:3306/autochat?charset=utf8mb4"
    media_dir: Path = BASE_DIR / "media"

    # Facebook / Meta app
    fb_app_id: str = ""
    fb_app_secret: str = ""
    fb_verify_token: str = "change-me-verify"
    fb_login_config_id: str = ""             # "Facebook Login for Business" configuration ID (optional)
    graph_version: str = "v23.0"
    verify_signature: bool = True            # verify X-Hub-Signature-256 on webhook POSTs

    # OpenAI
    openai_api_key: str = ""
    openai_chat_model: str = "gpt-5-mini"
    openai_vision_model: str = "gpt-4o"
    openai_transcribe_model: str = "whisper-1"
    history_messages: int = 10

    # Image matching (DINOv2) – used only if torch/transformers are installed
    image_match_enabled: bool = True
    image_match_min_similarity: float = 0.80
    image_match_min_inliers: int = 15


@lru_cache
def get_settings() -> Settings:
    return Settings()
