"""Shop settings: business info used by the AI, delivery charges, bot switch."""
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import DEFAULT_ORDER_FORM, Shop
from app.security import current_shop, verify_csrf
from app.templating import flash, render

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("")
def settings_page(request: Request, shop: Shop = Depends(current_shop)):
    s = get_settings()
    return render(request, "settings/index.html", shop=shop, pages=shop.pages, active="settings",
                  webhook_url=f"{s.base_url.rstrip('/')}/webhook/messenger",
                  fb_configured=bool(s.fb_app_id and s.fb_app_secret), default_form=DEFAULT_ORDER_FORM)


@router.post("", dependencies=[Depends(verify_csrf)])
async def save_settings(request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    form = await request.form()
    try:
        inside = Decimal(str(form.get("delivery_inside_dhaka", "0")))
        outside = Decimal(str(form.get("delivery_outside_dhaka", "0")))
    except InvalidOperation:
        flash(request, "Delivery charges must be numbers", "error")
        return RedirectResponse("/settings", 303)
    shop.name = str(form.get("name", shop.name)).strip() or shop.name
    shop.business_info = str(form.get("business_info", "")).strip()
    shop.delivery_inside_dhaka, shop.delivery_outside_dhaka = inside, outside
    shop.currency = str(form.get("currency", "৳")).strip()[:10] or "৳"
    shop.order_form_template = str(form.get("order_form_template", "")).strip() or DEFAULT_ORDER_FORM
    shop.bot_enabled = form.get("bot_enabled") == "on"
    db.commit()
    flash(request, "Settings saved")
    return RedirectResponse("/settings", 303)
