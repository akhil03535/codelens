from unittest.mock import Mock

import pytest
import requests

from app.config.settings import settings
from app.rag import llm


class FakeGroqResponse:
    def __init__(self, status_code, body, headers=None):
        self.status_code = status_code
        self.body = body
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self.body


def _success_response(content="grounded answer"):
    return FakeGroqResponse(
        200,
        {"choices": [{"message": {"content": content}}]},
    )


def test_groq_uses_configured_supported_default_and_returns_content(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(settings, "GROQ_MODEL", "openai/gpt-oss-20b")
    post = Mock(return_value=_success_response("  grounded answer  "))
    monkeypatch.setattr(llm.requests, "post", post)

    result = llm._call_groq([{"role": "user", "content": "question"}])

    assert result == "grounded answer"
    assert post.call_args.kwargs["json"]["model"] == "openai/gpt-oss-20b"


@pytest.mark.parametrize(
    ("status_code", "message_fragment"),
    (
        (400, "model/request configuration error"),
        (404, "model/request configuration error"),
        (401, "authentication or model access failed"),
        (403, "authentication or model access failed"),
    ),
)
def test_permanent_groq_http_errors_are_not_retried(
    monkeypatch,
    status_code,
    message_fragment,
):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-key")
    post = Mock(
        return_value=FakeGroqResponse(
            status_code,
            {"error": {"message": "model is unavailable"}},
        )
    )
    sleep = Mock()
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm.time, "sleep", sleep)

    with pytest.raises(requests.RequestException, match=message_fragment):
        llm._call_groq([], max_retries=4)

    post.assert_called_once()
    sleep.assert_not_called()


def test_groq_rate_limit_honors_retry_after_and_retries(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-key")
    post = Mock(
        side_effect=[
            FakeGroqResponse(
                429,
                {"error": {"message": "rate limited"}},
                headers={"Retry-After": "0"},
            ),
            _success_response(),
        ]
    )
    sleep = Mock()
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm.time, "sleep", sleep)

    assert llm._call_groq([], max_retries=2) == "grounded answer"
    assert post.call_count == 2
    sleep.assert_called_once_with(0.0)


def test_groq_temporary_server_failure_retries(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-key")
    post = Mock(
        side_effect=[
            FakeGroqResponse(503, {"error": {"message": "temporarily unavailable"}}),
            _success_response(),
        ]
    )
    sleep = Mock()
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm.time, "sleep", sleep)

    assert llm._call_groq([], max_retries=2) == "grounded answer"
    assert post.call_count == 2
    sleep.assert_called_once_with(1.0)
