"""Webhook event pipeline – the Python version of the n8n "Messenger Automation V2" flow.

event → route to shop by page id → dedupe → store message → normalise (sticker/image/voice/text)
      → AI agent (tools: products, orders) → send reply → store reply
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_scope
from app.models import Conversation, Customer, FacebookPage, Message, Shop
from app.security import decrypt
from app.services import image_match, media, messenger
from app.services.agent import run_agent
from app.services.tools import ToolContext

log = logging.getLogger(__name__)

# Facebook "like" (thumbs-up) sticker ids: small / medium / large
LIKE_STICKERS = {"369239263222822", "369239343222814", "369239383222810"}

# Sent when the AI fails or returns nothing, so every customer message gets an answer.
FALLBACK_REPLY = ("আপনার মেসেজের জন্য ধন্যবাদ! 😊 কোন প্রোডাক্ট সম্পর্কে জানতে চান? "
                  "প্রোডাক্টের ছবি বা কোড পাঠালে আমরা সাহায্য করতে পারবো।")

_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_locks_guard = threading.Lock()


def _conv_lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks[key]


@dataclass
class Incoming:
    page_id: str
    psid: str
    mid: str | None
    msg_type: str          # text / image / audio / sticker / other
    text: str              # text typed by the customer (may be empty)
    attachment_url: str = ""
    sticker_id: str = ""
    raw: dict | None = None


def parse_event(event: dict, entry_id: str = "") -> Incoming | None:
    """Turn one `entry[].messaging[]` item into an Incoming, or None if it should be ignored."""
    sender = (event.get("sender") or {}).get("id")
    page_id = (event.get("recipient") or {}).get("id") or entry_id
    if not sender or not page_id:
        return None

    if "postback" in event:  # button taps
        pb = event["postback"]
        return Incoming(page_id, sender, pb.get("mid"), "text", pb.get("title") or pb.get("payload") or "", raw=event)

    msg = event.get("message")
    if not msg or msg.get("is_echo"):
        return None
    mid = msg.get("mid")
    text = (msg.get("text") or "").strip()
    if msg.get("quick_reply") and not text:
        text = msg["quick_reply"].get("payload", "")
    attachments = msg.get("attachments") or []

    sticker_id = str(msg.get("sticker_id") or "")
    for a in attachments:
        sid = (a.get("payload") or {}).get("sticker_id")
        if sid:
            sticker_id = str(sid)
    if sticker_id:
        return Incoming(page_id, sender, mid, "sticker", text, sticker_id=sticker_id, raw=event)

    for kind in ("image", "audio"):
        for a in attachments:
            if a.get("type") == kind and (a.get("payload") or {}).get("url"):
                return Incoming(page_id, sender, mid, kind, text, attachment_url=a["payload"]["url"], raw=event)

    if text:
        return Incoming(page_id, sender, mid, "text", text, raw=event)
    if attachments:
        return Incoming(page_id, sender, mid, "other", "", raw=event)
    return None


def process_payload(payload: dict) -> None:
    """Entry point for the webhook background task."""
    if payload.get("object") != "page":
        return
    for entry in payload.get("entry", []):
        for event in entry.get("messaging", []):
            inc = parse_event(event, str(entry.get("id", "")))
            if inc is None:
                continue
            try:
                with _conv_lock(f"{inc.page_id}:{inc.psid}"):
                    handle_incoming(inc)
            except Exception:
                log.exception("failed to handle message %s", inc.mid)


# ---------- helpers ----------
def _get_or_create_customer(db: Session, page: FacebookPage, psid: str, token: str) -> Customer:
    cust = db.scalar(select(Customer).where(Customer.page_id == page.page_id, Customer.psid == psid))
    if cust:
        return cust
    prof = messenger.get_user_profile(token, psid)
    name = " ".join(x for x in (prof.get("first_name"), prof.get("last_name")) if x)
    cust = Customer(shop_id=page.shop_id, page_id=page.page_id, psid=psid, name=name,
                    profile_pic=prof.get("profile_pic", "")[:1000])
    db.add(cust)
    db.flush()
    return cust


def _get_or_create_conversation(db: Session, cust: Customer) -> Conversation:
    conv = db.scalar(select(Conversation).where(Conversation.customer_id == cust.id))
    if conv is None:
        conv = Conversation(shop_id=cust.shop_id, customer_id=cust.id, page_id=cust.page_id)
        db.add(conv)
        db.flush()
    return conv


def build_history(db: Session, conv: Conversation, before_id: int, limit: int) -> list[dict]:
    rows = db.scalars(select(Message).where(Message.conversation_id == conv.id, Message.id < before_id)
                      .order_by(Message.id.desc()).limit(limit)).all()
    history = []
    for m in reversed(rows):
        content = m.normalized_text or m.text
        if not content:
            continue
        history.append({"role": "user" if m.direction == "in" else "assistant", "content": content})
    return history


def normalize(db: Session, shop: Shop, inc: Incoming) -> str | None:
    """Port of the n8n 'Type of Message' switch. Returns the text the AI should see, or None to skip."""
    if inc.msg_type == "sticker":
        return "Ok" if inc.sticker_id in LIKE_STICKERS else "[customer sent a sticker]"
    if inc.msg_type == "text":
        return inc.text
    if inc.msg_type == "audio":
        data, ctype = messenger.download(inc.attachment_url)
        transcript = media.transcribe_audio(data, ctype)
        return " ".join(x for x in (inc.text, transcript) if x) or "[customer sent a voice message that could not be understood]"
    if inc.msg_type == "image":
        # Match the photo against the shop's product images. The code is never read from the photo.
        data, _ctype = messenger.download(inc.attachment_url)
        code = None
        try:
            hit = image_match.match_product(db, shop.id, data)
            if hit:
                code = hit["sku"]
                log.info("image matched %s (sim=%.3f, inliers=%s)", code, hit["similarity"], hit["inliers"])
        except Exception:
            log.exception("image matcher failed")
        derived = (f"Product Code: {code}" if code else
                   "[customer sent a product photo that does not match any of our products]")
        return " ".join(x for x in (inc.text, derived) if x)
    return inc.text or "[customer sent an attachment]"


def handle_incoming(inc: Incoming) -> None:
    with session_scope() as db:
        page = db.scalar(select(FacebookPage).where(FacebookPage.page_id == inc.page_id,
                                                    FacebookPage.is_active.is_(True)))
        if page is None:
            log.warning("message for unknown page %s", inc.page_id)
            return
        if inc.mid and db.scalar(select(Message.id).where(Message.fb_mid == inc.mid)):
            return  # Facebook retried a delivery we already handled
        shop = db.get(Shop, page.shop_id)
        token = decrypt(page.access_token_enc)

        cust = _get_or_create_customer(db, page, inc.psid, token)
        conv = _get_or_create_conversation(db, cust)
        msg_in = Message(conversation_id=conv.id, direction="in", msg_type=inc.msg_type, text=inc.text,
                         attachment_url=inc.attachment_url, fb_mid=inc.mid, sent_by="customer", raw=inc.raw)
        db.add(msg_in)
        conv.last_message_at = datetime.now()
        try:
            db.commit()
        except IntegrityError:  # concurrent duplicate delivery
            db.rollback()
            return

        if not shop.bot_enabled or conv.ai_paused:
            log.info("no AI reply to %s: bot_enabled=%s ai_paused=%s", inc.mid, shop.bot_enabled, conv.ai_paused)
            return

        messenger.send_action(token, inc.psid, "mark_seen")
        try:
            user_text = normalize(db, shop, inc)
        except Exception:
            log.exception("could not read message %s", inc.mid)
            user_text = None
        user_text = user_text or "[customer sent a message that could not be read]"
        log.info("incoming %s type=%s text=%r", inc.mid, inc.msg_type, user_text[:200])
        msg_in.normalized_text = user_text
        db.commit()

        messenger.send_action(token, inc.psid, "typing_on")
        history = build_history(db, conv, msg_in.id, get_settings().history_messages)
        ctx = ToolContext(db=db, shop=shop, customer=cust, conversation=conv)
        try:
            reply_text = run_agent(ctx, history, user_text).text
            db.commit()  # persist any order created by the agent before replying
        except Exception:
            log.exception("AI failed for message %s; sending the fallback reply", inc.mid)
            db.rollback()
            reply_text = ""
        reply_text = reply_text or FALLBACK_REPLY

        mids = messenger.send_text(token, inc.psid, reply_text)
        db.add(Message(conversation_id=conv.id, direction="out", msg_type="text", text=reply_text,
                       fb_mid=(mids[0] or None) if mids else None, sent_by="ai"))
        conv.last_message_at = datetime.now()
