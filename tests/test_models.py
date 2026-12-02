from unittest.mock import MagicMock

import pytest
from unittest.mock import patch
from src.models import get_model, _model_cache, set_default_provider
from src.models.deepseek_model import DeepSeekModel
from src.models.zhipu_model import ZhipuModel

@pytest.fixture(autouse=True)
def clear_cache():
    _model_cache.clear()
    set_default_provider("glm")
    yield
    _model_cache.clear()
    set_default_provider("glm")

def test_get_model_unsupported_provider():
    with pytest.raises(ValueError, match="Unsupported model provider: unknown"):
        get_model("unknown")

@patch("src.models.DeepSeekModel")
@patch("src.models.GeminiModel")
@patch("src.models.ZhipuModel")
def test_get_model_supported_providers(mock_zhipu, mock_gemini, mock_deepseek):
    # Test deepseek
    get_model("deepseek")
    mock_deepseek.assert_called_once()

    # Test gemini
    get_model("gemini")
    mock_gemini.assert_called_once()

    # Test glm (which uses ZhipuModel)
    get_model("glm")
    mock_zhipu.assert_called_once()

@patch("src.models.DeepSeekModel")
def test_get_model_caching(mock_deepseek):
    # First call
    model1 = get_model("deepseek")
    # Second call with same arguments
    model2 = get_model("deepseek")

    assert model1 is model2
    assert mock_deepseek.call_count == 1

@patch("src.models.DeepSeekModel")
def test_get_model_with_tools_and_kwargs(mock_deepseek):
    tools = [MagicMock(name="tool1")]
    tools[0].name = "tool1"

    get_model("deepseek", tools=tools, temperature=0.5)

    mock_deepseek.assert_called_once_with(tools=tools, temperature=0.5)


@patch("src.models.zhipu_model.ChatOpenAI")
def test_zhipu_client_has_one_bounded_retry_owner(mock_chat_openai, monkeypatch):
    monkeypatch.setenv("ZHIPUAI_API_KEY", "test-key")
    ZhipuModel().get_chat_model()
    kwargs = mock_chat_openai.call_args.kwargs
    assert kwargs["timeout"] == 480
    assert kwargs["max_retries"] == 0
    # GLM thinking models spend minutes generating before the first byte in
    # non-streaming mode, and the provider gateway drops idle non-streaming
    # connections long before that — measured as a zero-byte stall until the
    # 480s hard timeout (2026-08-29 incident at angle_strategist).  Streaming
    # keeps bytes flowing during thinking; do not flip this back to False.
    assert kwargs["streaming"] is True


@patch("src.models.deepseek_model.ChatDeepSeek")
def test_deepseek_client_has_one_bounded_retry_owner(mock_chat_deepseek, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    DeepSeekModel().get_chat_model()
    kwargs = mock_chat_deepseek.call_args.kwargs
    assert kwargs["timeout"] == 480
    assert kwargs["max_retries"] == 0


@patch("src.models.deepseek_model.ChatDeepSeek")
def test_deepseek_forwards_arguments_binds_tools_and_caches(mock_chat, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    tools = [MagicMock()]
    model = DeepSeekModel(model_name="custom-model", temperature=0.4, tools=tools, top_p=0.8)

    first = model.get_chat_model()
    assert first is mock_chat.return_value.bind_tools.return_value
    assert model.get_chat_model() is first
    mock_chat.assert_called_once_with(
        model="custom-model", api_key="test-key", temperature=0.4,
        top_p=0.8, timeout=480, max_retries=0,
    )
    mock_chat.return_value.bind_tools.assert_called_once_with(tools)


@patch("src.models.GeminiModel")
@patch("src.models.ZhipuModel")
def test_explicit_glm_is_respected_when_default_is_gemini(mock_zhipu, mock_gemini):
    set_default_provider("gemini")
    assert get_model("glm") is mock_zhipu.return_value
    assert get_model() is mock_gemini.return_value
    assert get_model(None) is mock_gemini.return_value
    mock_zhipu.assert_called_once()
    mock_gemini.assert_called_once()
