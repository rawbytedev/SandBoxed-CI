from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Sandbox provider
    sandbox_provider: str = "sandcovery"
    sandcovery_api_key: str = ""
    sandcovery_base_url: str = "https://www.sandcovery.com/api/v1"
    sandcovery_slug: str = "sandcovery/2x4:cheapest"
    sandcovery_ttl_seconds: int = 600

    # LLM. Provider-agnostic names on purpose: the concrete model default lives
    # in the model client (app/agent/llm.py), not in the environment.
    api_key: str = ""
    model: str = ""

    # GitHub
    github_token: str = ""

    # App
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    demo_mode: bool = False  # when true, simulate sandbox actions (no API calls)


settings = Settings()
