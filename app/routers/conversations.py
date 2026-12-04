"""Inbox: conversation history, AI pause (human takeover), manual replies."""
from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db import get_db
from app.models import Conversation, Customer, FacebookPage, Message, Order, Shop
from app.security import current_shop, decrypt, verify_csrf
from app.services import messenger
from app.templating import flash, render

router = APIRouter(prefix="/inbox", tags=["inbox"])


def _conversations(db: Session, shop: Shop, q: str = ""):
    stmt = (select(Conversation).where(Conversation.shop_id == shop.id)
            .options(selectinload(Conversation.customer)).order_by(Conversation.last_message_at.desc()).limit(100))
    if q:
        stmt = stmt.join(Customer).where(Customer.name.ilike(f"%{q}%"))
    convs = db.scalars(stmt).all()
    last = {}
    for c in convs:
        last[c.id] = db.scalar(select(Message).where(Message.conversation_id == c.id).order_by(Message.id.desc()).limit(1))
    return convs, last


def _get(db: Session, shop: Shop, cid: int) -> Conversation:
    c = db.get(Conversation, cid)
    if c is None or c.shop_id != shop.id:
        raise HTTPException(404, "Conversation not found")
    return c


@router.get("")
def inbox(request: Request, q: str = "", shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    convs, last = _conversations(db, shop, q)
    return render(request, "inbox/index.html", shop=shop, convs=convs, last=last, current=None, q=q, active="inbox")


@router.get("/{cid}")
def conversation(cid: int, request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    current = _get(db, shop, cid)
    convs, last = _conversations(db, shop)
    messages = db.scalars(select(Message).where(Message.conversation_id == cid).order_by(Message.id.desc())
                          .limit(200)).all()[::-1]
    orders = db.scalars(select(Order).where(Order.conversation_id == cid).order_by(Order.id.desc())).all()
    return render(request, "inbox/index.html", shop=shop, convs=convs, last=last, current=current,
                  messages=messages, orders=orders, q="", active="inbox")


@router.get("/{cid}/messages")
def messages_partial(cid: int, request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    """HTMX polling endpoint – returns only the message list."""
    _get(db, shop, cid)
    messages = db.scalars(select(Message).where(Message.conversation_id == cid).order_by(Message.id.desc())
                          .limit(200)).all()[::-1]
    return render(request, "inbox/_messages.html", messages=messages)


@router.post("/{cid}/toggle-ai", dependencies=[Depends(verify_csrf)])
def toggle_ai(cid: int, request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    c = _get(db, shop, cid)
    c.ai_paused = not c.ai_paused
    db.commit()
    flash(request, "AI paused for this chat – you reply manually" if c.ai_paused else "AI replies resumed")
    return RedirectResponse(f"/inbox/{cid}", 303)


@router.post("/{cid}/reply", dependencies=[Depends(verify_csrf)])
def manual_reply(cid: int, request: Request, text: str = Form(...), shop: Shop = Depends(current_shop),
                 db: Session = Depends(get_db)):
    c = _get(db, shop, cid)
    text = text.strip()
    if not text:
        return RedirectResponse(f"/inbox/{cid}", 303)
    page = db.scalar(select(FacebookPage).where(FacebookPage.page_id == c.page_id, FacebookPage.shop_id == shop.id))
    if page is None:
        flash(request, "This chat's Facebook Page is no longer connected", "error")
        return RedirectResponse(f"/inbox/{cid}", 303)
    try:
        mids = messenger.send_text(decrypt(page.access_token_enc), c.customer.psid, text)
    except messenger.GraphError as e:
        flash(request, f"Facebook refused the message (the 24-hour reply window may have closed): {e}", "error")
        return RedirectResponse(f"/inbox/{cid}", 303)
    db.add(Message(conversation_id=c.id, direction="out", msg_type="text", text=text, sent_by="owner",
                   fb_mid=(mids[0] or None) if mids else None))
    c.last_message_at = datetime.now()
    db.commit()
    return RedirectResponse(f"/inbox/{cid}", 303)
