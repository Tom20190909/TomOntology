from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./ontology.db"
    app_env: str = "local"
    opensearch_url: str = ""
    redis_url: str = ""
    csv_landing_root: str = ""
    rest_allowed_hosts: str = ""


settings = Settings()
