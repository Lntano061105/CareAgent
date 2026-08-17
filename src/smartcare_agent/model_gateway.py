from __future__ import annotations

import json
import http.client
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol


logger = logging.getLogger(__name__)


class TextModel(Protocol):
    def complete(self, system: str, user: str) -> str | None: ...


@dataclass(slots=True)
class OpenAICompatibleModel:
    """Small optional gateway for an OpenAI-compatible chat-completions API.

    The core health workflows do not depend on this gateway. It is used after
    deterministic safety screening for unstructured conversation and for an
    optional, validated surface-realization pass over grounded tool responses.
    """

    api_base: str
    api_key: str
    model: str
    timeout_seconds: float = 20.0
    max_retries: int = 2
    json_mode: bool = False
    thinking_mode: str | None = None
    stream_response: bool = False

    def complete(self, system: str, user: str) -> str | None:
        if not (self.api_base and self.api_key and self.model):
            return None
        endpoint = self.api_base.rstrip("/") + "/chat/completions"
        request_body = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "temperature": 0.2,
            }
        if self.json_mode:
            request_body["response_format"] = {"type": "json_object"}
        if self.thinking_mode:
            request_body["thinking"] = {"type": self.thinking_mode}
        if self.stream_response:
            request_body["stream"] = True
        payload = json.dumps(request_body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.stream_response:
            headers["Accept"] = "text/event-stream"
        request = urllib.request.Request(
            endpoint,
            data=payload,
            headers=headers,
            method="POST",
        )
        for attempt in range(self.max_retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    if self.stream_response:
                        return self._read_stream(response)
                    body = json.loads(response.read().decode("utf-8"))
                    return str(body["choices"][0]["message"]["content"]).strip() or None
            except urllib.error.HTTPError as exc:
                retryable = exc.code == 429 or 500 <= exc.code < 600
                if retryable and attempt < self.max_retries:
                    self._backoff(attempt)
                    continue
                logger.warning("Text model HTTP request failed; using fallback: status=%s", exc.code)
                return None
            except (urllib.error.URLError, TimeoutError, http.client.RemoteDisconnected, ConnectionError) as exc:
                if attempt < self.max_retries:
                    self._backoff(attempt)
                    continue
                logger.warning(
                    "Text model network request failed after retries; using fallback: %s: %s",
                    type(exc).__name__, exc,
                )
                return None
            except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
                logger.warning("Text model response was invalid; using fallback: %s", type(exc).__name__)
                return None
        return None

    @staticmethod
    def _read_stream(response: Any) -> str | None:
        """Read SSE chunks until the provider explicitly reports completion.

        The socket timeout remains an inactivity guard for a stalled connection;
        it is not a total generation deadline. A reasoning model may therefore
        run for any duration while it continues to emit progress chunks.
        """

        content_parts: list[str] = []
        completed = False
        for raw_line in response:
            line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else str(raw_line)
            line = line.strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                completed = True
                break
            event = json.loads(data)
            if not isinstance(event, dict):
                raise ValueError("stream event is not a JSON object")
            if event.get("error"):
                raise ValueError("model stream reported an error")
            choices = event.get("choices")
            if not isinstance(choices, list) or not choices:
                continue
            choice = choices[0]
            if not isinstance(choice, dict):
                raise ValueError("stream choice is invalid")
            delta = choice.get("delta")
            message = choice.get("message")
            content = None
            if isinstance(delta, dict):
                content = delta.get("content")
            elif isinstance(message, dict):
                content = message.get("content")
            if isinstance(content, str):
                content_parts.append(content)
            if choice.get("finish_reason") is not None:
                completed = True
                break
        if not completed:
            raise ValueError("model stream ended without a completion signal")
        return "".join(content_parts).strip() or None

    @staticmethod
    def _backoff(attempt: int) -> None:
        time.sleep(0.5 * (2**attempt))


class NullTextModel:
    def complete(self, system: str, user: str) -> str | None:
        return None
