"""The settings probe must test what the agent loop uses, with an image models can actually read."""
import base64
import io
from copy import deepcopy
from types import SimpleNamespace as NS

from PIL import Image

from backend.services.shared import model_provider_probe as probes
from backend.services.shared.tool_call_protocol import uses_json_transport


class FakeClient:
    def __init__(self, replies, **attributes):
        self.replies, self.requests = iter(replies), []
        self.chat = NS(completions=NS(create=self.create))
        for name, value in attributes.items():
            setattr(self, name, value)

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return NS(choices=[NS(message=next(self.replies))])

    def close(self):
        pass


def text(value="PROBE_OK"):
    return NS(content=value, tool_calls=None)


def native_call():
    return NS(content="", tool_calls=[NS(id="probe-1", function=NS(name="probe_echo", arguments='{"value":"PROBE_OK"}'))])


def test_probe_image_is_large_enough_to_be_read():
    header, data = probes._red_square().split(",", 1)
    assert header == "data:image/png;base64"
    image = Image.open(io.BytesIO(base64.b64decode(data)))
    assert image.size == (256, 256) and image.mode == "RGB"
    assert image.getpixel((0, 0)) == (255, 0, 0) and image.getpixel((255, 255)) == (255, 0, 0)


def test_login_provider_with_native_tools_is_probed_natively(monkeypatch):
    # The real Codex client declares native tools, and the agent loop then uses the native transport.
    client = FakeClient([text(), native_call(), text()], supports_native_tools=True)
    assert uses_json_transport("openai_codex_oauth", client) is False
    monkeypatch.setattr(probes, "_client", lambda *a: client)
    result = probes.probe_model_provider({"provider_type": "openai_codex_oauth"}, "fixture", "model")
    assert result["ok"] and result["tool_protocol"] == "native"
    assert client.requests[1]["tools"][0]["function"]["name"] == "probe_echo"
    assert client.requests[2]["messages"][-1]["role"] == "tool"


def test_login_provider_without_native_tools_keeps_the_json_probe(monkeypatch):
    client = FakeClient([text(), text('{"tool":"probe_echo","args":{"value":"PROBE_OK"}}'), text('{"final":"PROBE_OK"}')])
    assert uses_json_transport("claude_code", client) is True
    monkeypatch.setattr(probes, "_client", lambda *a: client)
    result = probes.probe_model_provider({"provider_type": "claude_code"}, "fixture", "model")
    assert result["ok"] and result["tool_protocol"] == "json"
    assert all("tools" not in request for request in client.requests)
