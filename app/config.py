from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), extra="ignore")

    app_name: str = "SHATOU FLOW"
    app_name_fa: str = "شاتوفلو"
    app_env: str = "development"
    secret_key: str = "shatouflow-dev-secret-change-in-production"
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'shatouflow.db').as_posix()}"
    uploads_dir: Path = BACKEND_DIR / "data" / "uploads"
    reports_dir: Path = BACKEND_DIR / "data" / "reports"
    default_password: str = "ShatouFlow@1405"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_stt_model: str = "gpt-4o-mini-transcribe"  # OpenAI gpt-4o-mini-transcribe
    openai_proxy_url: str = ""  # e.g. http://egress:8888 ; empty = direct. Used for api.openai.com only.
    xai_api_key: str = ""
    xai_model: str = "grok-4-fast"
    grok_bot_token: str = ""
    grok_bot_email: str = ""
    seed_demo: bool = True
    allow_public_register: bool = True
    cookie_secure: bool = False
    session_days: int = 14
    login_rate_limit: int = 40
    scheduler_token: str = ""
    melipayamak_username: str = "09386308609"
    melipayamak_password: str = "1e66b1e8-46d9-41ee-84b5-4391f57a80ec"
    melipayamak_from: str = "50004001263034"
    melipayamak_otp_body_id: str = "553213"

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"production", "prod"}

    @property
    def is_staging(self) -> bool:
        return self.app_env.lower() == "staging"

    @property
    def should_seed(self) -> bool:
        if self.is_production:
            return False
        return self.seed_demo


settings = Settings()
settings.uploads_dir.mkdir(parents=True, exist_ok=True)
settings.reports_dir.mkdir(parents=True, exist_ok=True)
(BACKEND_DIR / "data").mkdir(parents=True, exist_ok=True)
