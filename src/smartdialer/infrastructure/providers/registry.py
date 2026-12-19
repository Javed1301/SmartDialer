"""Telecom Provider Registry for dynamic provider lookup and campaign binding."""
from typing import Dict, Optional, Any
from smartdialer.domain.exceptions import SmartDialerError
from smartdialer.infrastructure.providers.base import ITelecomProvider


class UnknownProviderError(SmartDialerError):
    """Raised when an unrecognized provider name is requested."""
    pass


class TelecomProviderRegistry:
    """
    Registry responsible for managing telecom provider instances and resolving
    the appropriate provider for a given campaign or provider name.
    """

    def __init__(self, default_provider_name: Optional[str] = None):
        self._providers: Dict[str, ITelecomProvider] = {}
        self._campaign_bindings: Dict[int, str] = {}
        self.default_provider_name = default_provider_name

    def register(self, provider: ITelecomProvider, set_as_default: bool = False) -> None:
        """Register a provider instance by its unique name."""
        if not provider.name:
            raise ValueError("Provider must have a non-empty name property.")
        self._providers[provider.name] = provider
        if set_as_default or self.default_provider_name is None:
            self.default_provider_name = provider.name

    def get(self, name: Optional[str] = None) -> ITelecomProvider:
        """
        Resolve a provider by name.
        If name is None, returns the default provider if configured.
        """
        target_name = name or self.default_provider_name
        if not target_name:
            raise UnknownProviderError("No provider name specified and no default provider configured.")

        provider = self._providers.get(target_name)
        if not provider:
            registered = list(self._providers.keys())
            raise UnknownProviderError(
                f"Unknown telecom provider '{target_name}'. Registered providers: {registered}"
            )
        return provider

    def bind_campaign(self, campaign_id: int, provider_name: str) -> None:
        """Explicitly configure a provider for a campaign."""
        if provider_name not in self._providers:
            raise UnknownProviderError(
                f"Cannot bind campaign {campaign_id} to unregistered provider '{provider_name}'."
            )
        self._campaign_bindings[campaign_id] = provider_name

    def get_for_campaign(self, campaign_id: int, fallback_name: Optional[str] = None) -> ITelecomProvider:
        """Resolve provider for a campaign based on binding, fallback, or default."""
        bound_name = self._campaign_bindings.get(campaign_id)
        if bound_name:
            return self.get(bound_name)
        if fallback_name and fallback_name in self._providers:
            return self.get(fallback_name)
        return self.get()

    def unregister(self, name: str) -> None:
        """Remove a provider from the registry (primarily for test teardown)."""
        self._providers.pop(name, None)
        if self.default_provider_name == name:
            self.default_provider_name = next(iter(self._providers.keys()), None)

    def list_providers(self) -> Dict[str, ITelecomProvider]:
        """Return a copy of registered providers."""
        return dict(self._providers)
