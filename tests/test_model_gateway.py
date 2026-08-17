import json
import http.client
import unittest
import urllib.error
from unittest.mock import patch

from smartcare_agent.model_gateway import OpenAICompatibleModel


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class FakeStreamingResponse:
    def __init__(self, events):
        self.events = events

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self.events)


class ModelGatewayTests(unittest.TestCase):
    @patch("smartcare_agent.model_gateway.urllib.request.urlopen")
    def test_conversation_model_can_disable_thinking_mode(self, urlopen):
        urlopen.return_value = FakeResponse({"choices": [{"message": {"content": "简短回答"}}]})
        model = OpenAICompatibleModel(
            "https://example.com/v1",
            "secret",
            "conversation-model",
            thinking_mode="disabled",
        )
        self.assertEqual(model.complete("system", "user"), "简短回答")
        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("response_format", payload)

    @patch("smartcare_agent.model_gateway.urllib.request.urlopen")
    def test_deepseek_skill_model_uses_json_and_thinking_mode(self, urlopen):
        urlopen.return_value = FakeStreamingResponse([
            b'data: {"choices":[{"delta":{"reasoning_content":"checking"},"finish_reason":null}]}\n',
            b'data: {"choices":[{"delta":{"content":"{\\\"ok\\\":"},"finish_reason":null}]}\n',
            b'data: {"choices":[{"delta":{"content":"true}"},"finish_reason":"stop"}]}\n',
            b'data: [DONE]\n',
        ])
        model = OpenAICompatibleModel(
            "https://api.deepseek.com",
            "secret",
            "deepseek-v4-flash",
            json_mode=True,
            thinking_mode="enabled",
            stream_response=True,
        )
        self.assertEqual(model.complete("system", "user"), '{"ok":true}')
        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(request.full_url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(payload["model"], "deepseek-v4-flash")
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertTrue(payload["stream"])
        self.assertEqual(request.headers["Accept"], "text/event-stream")

    @patch("smartcare_agent.model_gateway.urllib.request.urlopen")
    def test_stream_waits_for_explicit_done_marker(self, urlopen):
        urlopen.return_value = FakeStreamingResponse([
            b'data: {"choices":[{"delta":{"content":"first"},"finish_reason":null}]}\n',
            b'data: {"choices":[{"delta":{"content":" second"},"finish_reason":null}]}\n',
            b'data: [DONE]\n',
        ])
        model = OpenAICompatibleModel(
            "https://example.com/v1", "secret", "skill-model", stream_response=True
        )
        self.assertEqual(model.complete("system", "user"), "first second")

    @patch("smartcare_agent.model_gateway.urllib.request.urlopen")
    def test_incomplete_stream_fails_closed(self, urlopen):
        urlopen.return_value = FakeStreamingResponse([
            b'data: {"choices":[{"delta":{"content":"partial"},"finish_reason":null}]}\n',
        ])
        model = OpenAICompatibleModel(
            "https://example.com/v1", "secret", "skill-model", stream_response=True
        )
        self.assertIsNone(model.complete("system", "user"))

    @patch("smartcare_agent.model_gateway.time.sleep")
    @patch("smartcare_agent.model_gateway.urllib.request.urlopen")
    def test_retries_transient_network_error(self, urlopen, sleep):
        urlopen.side_effect = [
            urllib.error.URLError("temporary"),
            FakeResponse({"choices": [{"message": {"content": "成功"}}]}),
        ]
        model = OpenAICompatibleModel("https://example.com/v1", "secret", "model")
        self.assertEqual(model.complete("system", "user"), "成功")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once()

    @patch("smartcare_agent.model_gateway.urllib.request.urlopen")
    def test_does_not_retry_authentication_error(self, urlopen):
        urlopen.side_effect = urllib.error.HTTPError(
            "https://example.com", 401, "unauthorized", {}, None
        )
        model = OpenAICompatibleModel("https://example.com/v1", "bad", "model")
        self.assertIsNone(model.complete("system", "user"))
        self.assertEqual(urlopen.call_count, 1)

    @patch("smartcare_agent.model_gateway.time.sleep")
    @patch("smartcare_agent.model_gateway.urllib.request.urlopen")
    def test_retries_remote_disconnect(self, urlopen, sleep):
        urlopen.side_effect = [
            http.client.RemoteDisconnected("remote closed"),
            FakeResponse({"choices": [{"message": {"content": "恢复成功"}}]}),
        ]
        model = OpenAICompatibleModel("https://example.com/v1", "secret", "model")
        self.assertEqual(model.complete("system", "user"), "恢复成功")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once()


if __name__ == "__main__":
    unittest.main()
