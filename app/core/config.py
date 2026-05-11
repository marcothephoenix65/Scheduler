from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import BaseModel


class RetryPolicyConfig(BaseModel):
    initial_backoff_seconds: int
    backoff_multiplier: int
    max_backoff_seconds: int


class Settings(BaseSettings):
    database_url: str
    lease_duration_seconds: int = 60
    # Optional API keys for simple deployment-level protection. If unset, auth is disabled
    api_key: str | None = None
    admin_api_key: str | None = None
    # Retry/backoff defaults (seconds)
    initial_backoff_seconds: int = 5
    backoff_multiplier: int = 3
    max_backoff_seconds: int = 600
    backoff_jitter_min_factor: float = 0.8
    backoff_jitter_max_factor: float = 1.2
    retry_overrides_by_queue: dict[str, RetryPolicyConfig] = {}
    retry_overrides_by_job_type: dict[str, RetryPolicyConfig] = {}
    # Reserved for future queue-name allowlisting.
    # Current protection relies on queue-name validation and bounded label shape.
    allowed_queue_names: list[str] = []

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
