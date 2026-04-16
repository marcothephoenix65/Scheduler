from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://app:app@localhost:5432/scheduler"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()