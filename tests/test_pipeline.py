import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import Conversation, Message
from app.services import pipeline
from app.services.agent import AgentReply


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(pipeline.messenger, "send_text", lambda tok, psid, text, **k: out.append((tok, psid, text)) or ["mid.out"])
    monkeypatch.setattr(pipeline.messenger, "send_action", lambda *a, **k: None)
    monkeypatch.setattr(pipeline.messenger, "get_user_profile", lambda *a: {"first_name": "Rahim"})
    return out


def payload(mid="m1", text="MV002 price?", page="PAGE1"):
    return {"object": "page", "entry": [{"id": page, "messaging": [
        {"sender": {"id": "USER1"}, "recipient": {"id": page}, "message": {"mid": mid, "text": text}}]}]}


def test_text_message_end_to_end(db, shop, sent, monkeypatch):
    seen = {}

    def fake_agent(ctx, history, text):
        seen.update(history=history, text=text, shop=ctx.shop.id)
        return AgentReply("দাম ১২৫০ টাকা", "replay")
    monkeypatch.setattr(pipeline, "run_agent", fake_agent)

    pipeline.process_payload(payload())
    assert sent == [("PAGE_TOKEN", "USER1", "দাম ১২৫০ টাকা")]
    assert seen["text"] == "MV002 price?" and seen["shop"] == shop.id
    msgs = db.query(Message).order_by(Message.id).all()
    assert [(m.direction, m.sent_by) for m in msgs] == [("in", "customer"), ("out", "ai")]

    # Facebook retries the same delivery -> ignored
    pipeline.process_payload(payload())
    assert len(sent) == 1

    # next message gets history
    pipeline.process_payload(payload(mid="m2", text="Black ta dien"))
    assert seen["history"] == [{"role": "user", "content": "MV002 price?"},
                               {"role": "assistant", "content": "দাম ১২৫০ টাকা"}]


def test_paused_conversation_and_unknown_page(db, shop, sent, monkeypatch):
    monkeypatch.setattr(pipeline, "run_agent", lambda *a: AgentReply("hi", "replay"))
    pipeline.process_payload(payload(page="UNKNOWN"))
    assert sent == [] and db.query(Message).count() == 0

    pipeline.process_payload(payload())
    conv = db.query(Conversation).one()
    conv.ai_paused = True
    db.commit()
    pipeline.process_payload(payload(mid="m2"))
    assert len(sent) == 1 and db.query(Message).count() == 3  # stored, not answered


def test_like_sticker_becomes_ok(db, shop, sent, monkeypatch):
    got = []
    monkeypatch.setattr(pipeline, "run_agent", lambda ctx, h, text: got.append(text) or AgentReply("", "noreplay"))
    p = payload()
    p["entry"][0]["messaging"][0]["message"] = {"mid": "s1", "sticker_id": 369239263222822,
                                                "attachments": [{"type": "image", "payload": {"url": "u", "sticker_id": 369239263222822}}]}
    pipeline.process_payload(p)
    # the AI returned nothing, so the customer still gets the fallback reply
    assert got == ["Ok"] and [t for _, _, t in sent] == [pipeline.FALLBACK_REPLY]


def test_ai_error_still_replies(db, shop, sent, monkeypatch):
    def boom(*a):
        raise RuntimeError("openai down")
    monkeypatch.setattr(pipeline, "run_agent", boom)
    pipeline.process_payload(payload(text="Hi"))
    assert [t for _, _, t in sent] == [pipeline.FALLBACK_REPLY]


def _image_payload():
    p = payload()
    p["entry"][0]["messaging"][0]["message"] = {"mid": "i1", "attachments": [{"type": "image", "payload": {"url": "https://x/i.jpg"}}]}
    return p


def test_image_uses_photo_match_not_code_reading(db, shop, sent, monkeypatch):
    got = []
    monkeypatch.setattr(pipeline.messenger, "download", lambda url: (b"img", "image/jpeg"))
    monkeypatch.setattr(pipeline.image_match, "match_product",
                        lambda db, sid, data: {"sku": "MV002", "similarity": 0.9, "inliers": 30})
    monkeypatch.setattr(pipeline.media, "read_code_from_image", lambda *a: pytest.fail("must not read code"))
    monkeypatch.setattr(pipeline, "run_agent", lambda ctx, h, text: got.append(text) or AgentReply("ok", "replay"))
    pipeline.process_payload(_image_payload())
    assert got == ["Product Code: MV002"]


def test_unmatched_image_is_described_to_ai(db, shop, sent, monkeypatch):
    got = []
    monkeypatch.setattr(pipeline.messenger, "download", lambda url: (b"img", "image/jpeg"))
    monkeypatch.setattr(pipeline.image_match, "match_product", lambda *a: None)
    monkeypatch.setattr(pipeline.media, "read_code_from_image", lambda *a: pytest.fail("must not read code"))
    monkeypatch.setattr(pipeline, "run_agent", lambda ctx, h, text: got.append(text) or AgentReply("ok", "replay"))
    pipeline.process_payload(_image_payload())
    assert got == ["[customer sent a product photo that does not match any of our products]"] and len(sent) == 1


# ---------- HTTP webhook ----------
client = TestClient(app)


def test_webhook_verify():
    r = client.get("/webhook/messenger", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                                 "hub.challenge": "42"})
    assert r.status_code == 200 and r.text == "42"
    assert client.get("/webhook/messenger", params={"hub.mode": "subscribe", "hub.verify_token": "bad"}).status_code == 403


def test_webhook_signature(monkeypatch):
    got = []
    monkeypatch.setattr("app.routers.webhook.process_payload", got.append)
    body = json.dumps(payload()).encode()
    assert client.post("/webhook/messenger", content=body, headers={"X-Hub-Signature-256": "sha256=bad"}).status_code == 403
    sig = "sha256=" + hmac.new(b"appsecret", body, hashlib.sha256).hexdigest()
    r = client.post("/webhook/messenger", content=body, headers={"X-Hub-Signature-256": sig,
                                                                 "Content-Type": "application/json"})
    assert r.status_code == 200 and got and got[0]["object"] == "page"
