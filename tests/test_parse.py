from app.services.pipeline import parse_event


def ev(message=None, **extra):
    e = {"sender": {"id": "USER1"}, "recipient": {"id": "PAGE1"}, "timestamp": 1}
    if message is not None:
        e["message"] = message
    e.update(extra)
    return e


def test_text():
    inc = parse_event(ev({"mid": "m1", "text": "MV002 er price koto?"}))
    assert (inc.msg_type, inc.text, inc.page_id, inc.psid, inc.mid) == ("text", "MV002 er price koto?", "PAGE1", "USER1", "m1")


def test_image():
    inc = parse_event(ev({"mid": "m2", "attachments": [{"type": "image", "payload": {"url": "https://x/img.jpg"}}]}))
    assert inc.msg_type == "image" and inc.attachment_url == "https://x/img.jpg"


def test_audio():
    inc = parse_event(ev({"mid": "m3", "attachments": [{"type": "audio", "payload": {"url": "https://x/a.mp4"}}]}))
    assert inc.msg_type == "audio"


def test_like_sticker():
    inc = parse_event(ev({"mid": "m4", "sticker_id": 369239263222822,
                          "attachments": [{"type": "image", "payload": {"url": "u", "sticker_id": 369239263222822}}]}))
    assert inc.msg_type == "sticker" and inc.sticker_id == "369239263222822"


def test_echo_and_read_ignored():
    assert parse_event(ev({"mid": "m5", "text": "hi", "is_echo": True})) is None
    assert parse_event(ev(read={"watermark": 1})) is None


def test_postback():
    inc = parse_event(ev(postback={"title": "Order now", "payload": "ORDER", "mid": "m6"}))
    assert inc.msg_type == "text" and inc.text == "Order now"
