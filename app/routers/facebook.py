"""Facebook Login (OAuth) to connect an owner's Page to the shop."""
import secrets

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import FacebookPage, Shop
from app.security import current_shop, decrypt, encrypt, verify_csrf
from app.services import messenger
from app.templating import flash, render

router = APIRouter(prefix="/facebook", tags=["facebook"])


def _redirect_uri() -> str:
    return f"{get_settings().base_url.rstrip('/')}/facebook/callback"


@router.get("/connect")
def connect(request: Request, shop: Shop = Depends(current_shop)):
    s = get_settings()
    if not (s.fb_app_id and s.fb_app_secret):
        flash(request, "FB_APP_ID / FB_APP_SECRET are not configured on the server", "error")
        return RedirectResponse("/settings", 303)
    state = secrets.token_urlsafe(24)
    request.session["fb_state"] = state
    return RedirectResponse(messenger.oauth_dialog_url(_redirect_uri(), state), 303)


@router.get("/callback")
def callback(request: Request, code: str = "", state: str = "", error_description: str = "",
             shop: Shop = Depends(current_shop)):
    expected = request.session.pop("fb_state", None)
    if error_description or not code:
        flash(request, f"Facebook connection cancelled. {error_description}", "error")
        return RedirectResponse("/settings", 303)
    if not expected or not secrets.compare_digest(state, expected):
        raise HTTPException(400, "Invalid OAuth state – please try connecting again")
    try:
        user_token = messenger.exchange_code(code, _redirect_uri())
        pages = messenger.list_pages(user_token)
    except messenger.GraphError as e:
        flash(request, f"Could not read your Facebook Pages: {e}", "error")
        return RedirectResponse("/settings", 303)
    pages = [p for p in pages if p.get("access_token")]
    if not pages:
        flash(request, "No Facebook Pages found. Make sure you selected a Page and are its admin.", "error")
        return RedirectResponse("/settings", 303)
    # Only the (encrypted) user token goes in the session cookie; page tokens are re-fetched on selection.
    request.session["fb_user_token"] = encrypt(user_token)
    return render(request, "settings/pick_page.html", shop=shop, pages=pages, active="settings")


@router.post("/select", dependencies=[Depends(verify_csrf)])
def select_page(request: Request, page_id: str = Form(...), shop: Shop = Depends(current_shop),
                db: Session = Depends(get_db)):
    enc_user_token = request.session.pop("fb_user_token", None)
    if not enc_user_token:
        raise HTTPException(400, "Page selection expired – please connect again")
    try:
        pages = messenger.list_pages(decrypt(enc_user_token))
    except messenger.GraphError as e:
        flash(request, f"Could not read your Facebook Pages: {e}", "error")
        return RedirectResponse("/settings", 303)
    choice = next((p for p in pages if p.get("id") == page_id and p.get("access_token")), None)
    if choice is None:
        raise HTTPException(400, "That Page is not available on your Facebook account")
    existing = db.scalar(select(FacebookPage).where(FacebookPage.page_id == page_id))
    if existing and existing.shop_id != shop.id:
        flash(request, "This Page is already connected to another shop account", "error")
        return RedirectResponse("/settings", 303)
    token = choice["access_token"]
    enc_token = encrypt(token)
    name = choice.get("name", "")
    try:
        messenger.subscribe_page(page_id, token)
    except messenger.GraphError as e:
        flash(request, f"Could not subscribe the Page to messages: {e}", "error")
        return RedirectResponse("/settings", 303)
    if existing:
        existing.access_token_enc, existing.page_name, existing.is_active = enc_token, name, True
    else:
        db.add(FacebookPage(shop_id=shop.id, page_id=page_id, page_name=name, access_token_enc=enc_token))
    db.commit()
    flash(request, f"Connected Facebook Page “{name}”. The bot is now answering its messages.")
    return RedirectResponse("/settings", 303)


@router.post("/{pid}/disconnect", dependencies=[Depends(verify_csrf)])
def disconnect(pid: int, request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    page = db.get(FacebookPage, pid)
    if page is None or page.shop_id != shop.id:
        raise HTTPException(404)
    try:
        messenger.unsubscribe_page(page.page_id, decrypt(page.access_token_enc))
    except Exception:
        pass  # token may already be revoked
    db.delete(page)
    db.commit()
    flash(request, "Facebook Page disconnected")
    return RedirectResponse("/settings", 303)
