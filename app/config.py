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

    # GitHub (clone/push/PR/issues). Needs contents:write and pull_requests:write.
    github_token: str = ""

    # Repository preloaded in the dashboard and used by POST /api/runs when
    # repo_url is omitted. The bundled token is scoped to this demo repo.
    default_repo_url: str = "https://github.com/rawbytedev/SandBoxed-CI-Test.git"

    # App
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    demo_mode: bool = False  # when true, simulate sandbox actions (no API calls)

    # Persistence and run lifecycle
    state_db_path: str = "data/runs.db"
    run_timeout_seconds: int = 900

    # Optional API protection. When set, /api endpoints require X-API-Token
    # (or Authorization: Bearer ...). Leave empty for local development.
    api_token: str = ""
    rate_limit_per_minute: int = 5


settings = Settings()
