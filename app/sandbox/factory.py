from app.config import settings
from app.sandbox.base import SandboxProvider
from app.sandbox.mock import MockSandboxProvider
from app.sandbox.sandcovery import SandcoveryProvider


def get_sandbox_provider() -> SandboxProvider:
    """Return the configured sandbox provider.

    Uses mock provider when demo_mode is enabled or no Sandcovery key is configured.
    This keeps the rest of the app provider-agnostic.
    """
    provider = (settings.sandbox_provider or "sandcovery").lower()
    if provider == "mock" or settings.demo_mode or not settings.sandcovery_api_key:
        return MockSandboxProvider()
    if provider == "sandcovery":
        return SandcoveryProvider()
    raise ValueError(f"Unsupported sandbox provider: {settings.sandbox_provider}")
