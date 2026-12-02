from .deepseek_model import DeepSeekModel
from .gemini_model import GeminiModel
from .zhipu_model import ZhipuModel
from .base import BaseLLMModel

__all__ = [
    "DeepSeekModel",
    "GeminiModel",
    "ZhipuModel",
    "BaseLLMModel"
]

_model_cache = {}
_default_provider = "glm"
SUPPORTED_PROVIDERS = frozenset({"deepseek", "gemini", "glm"})

def set_default_provider(provider: str):
    """接收来自 main.py 启动参数的 provider"""
    global _default_provider
    _default_provider = provider

def validate_provider(provider: str) -> str:
    """Normalize and validate a provider without creating a client."""
    normalized = provider.lower()
    if normalized not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported model provider: {normalized}")
    return normalized

def get_model(provider: str | None = None, tools: list = None, **kwargs):
    """
    Factory function to get the appropriate model instance based on model_type.

    Args:
        provider (str | None): Explicit provider, or None for the process default.
        **kwargs: Additional keyword arguments to pass to the model constructor.

    Returns:
        An instance of the requested model.
    """
    provider = validate_provider(_default_provider if provider is None else provider)

    # Create a unique cache key based on provider, tools, and kwargs
    tool_names = tuple(getattr(t, "name", str(t)) for t in tools) if tools else ()
    kwarg_items = tuple(sorted(kwargs.items()))
    cache_key = (provider, tool_names, kwarg_items)
    
    if cache_key not in _model_cache:
        if provider == "deepseek":
            _model_cache[cache_key] = DeepSeekModel(tools=tools, **kwargs)
        elif provider == "gemini":
            _model_cache[cache_key] = GeminiModel(tools=tools, **kwargs)
        elif provider == "glm":
            _model_cache[cache_key] = ZhipuModel(tools=tools, **kwargs)
        else:
            raise ValueError(f"Unsupported model provider: {provider}")
            
    return _model_cache[cache_key]
