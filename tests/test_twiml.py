"""The TwiML document must be well-formed XML.

Twilio parses this with a real XML parser and answers anything malformed with
"an application error has occurred" — a message that names nothing and points
nowhere. A bare "&" between query parameters is enough to trigger it, so these
tests parse rather than pattern-match.
"""

from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from aiphone import server
from aiphone.config import Settings


@pytest.fixture
def client(monkeypatch):
    settings = Settings(
        twilio_account_sid="AC" + "0" * 32,
        twilio_auth_token="0" * 32,
        twilio_caller_id="+33100000000",
        target_number="+33100000000",
        openai_api_key="sk-test",
        public_base_url="https://example.trycloudflare.com",
        stream_token="tok_with-safe_chars",
        validate_twilio_signature=False,
    )
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    # Don't reach for a real OpenAI socket while rendering TwiML.
    monkeypatch.setattr(server, "_start_prewarm", lambda call_id, s: None)
    return TestClient(server.app)


def test_twiml_is_well_formed_xml(client):
    body = client.post("/twiml", data={"CallSid": "CAtest"}).text
    ElementTree.fromstring(body)  # raises ParseError if malformed


def test_stream_url_carries_both_query_parameters(client):
    body = client.post("/twiml", data={"CallSid": "CAtest"}).text
    stream = ElementTree.fromstring(body).find("./Connect/Stream")

    # The parser resolves &amp; back to &, which is how Twilio will see it.
    url = stream.get("url")
    assert url.startswith("wss://example.trycloudflare.com/media-stream?")
    assert "token=tok_with-safe_chars" in url
    assert "&callId=" in url


def test_ampersand_is_escaped_in_the_raw_document(client):
    body = client.post("/twiml", data={"CallSid": "CAtest"}).text
    url_attr = body.split('<Stream url="')[1].split('"')[0]
    assert "&amp;" in url_attr
    assert "&callId" not in url_attr, "unescaped & makes the document unparseable"


def test_token_is_available_via_parameter_too(client):
    """Twilio has been seen stripping query strings from Stream URLs."""
    body = client.post("/twiml", data={"CallSid": "CAtest"}).text
    params = {
        p.get("name"): p.get("value")
        for p in ElementTree.fromstring(body).findall("./Connect/Stream/Parameter")
    }
    assert params["token"] == "tok_with-safe_chars"
    assert params["callId"]


def test_disclosure_is_spoken_before_the_stream(client):
    root = ElementTree.fromstring(client.post("/twiml", data={"CallSid": "X"}).text)
    assert [child.tag for child in root][:2] == ["Say", "Connect"]
    assert root.find("Say").text.strip()
