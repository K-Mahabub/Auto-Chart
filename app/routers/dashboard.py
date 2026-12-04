"""Dashboard home: quick stats."""
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Conversation, Order, Product, Shop
from app.security import current_shop
from app.templating import render

router = APIRouter(tags=["dashboard"])


@router.get("/")
def home(request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=6)

    def orders_since(since):
        q = select(func.count(Order.id), func.coalesce(func.sum(Order.total), 0)).where(
            Order.shop_id == shop.id, Order.created_at >= since, Order.status != "Cancelled")
        return db.execute(q).one()

    stats = {
        "orders_today": orders_since(today),
        "orders_week": orders_since(week),
        "new_orders": db.scalar(select(func.count(Order.id)).where(Order.shop_id == shop.id, Order.status == "New")),
        "chats_today": db.scalar(select(func.count(Conversation.id)).where(
            Conversation.shop_id == shop.id, Conversation.last_message_at >= today)),
        "products": db.scalar(select(func.count(Product.id)).where(Product.shop_id == shop.id)),
    }
    latest = db.scalars(select(Order).where(Order.shop_id == shop.id).order_by(Order.id.desc()).limit(8)).all()
    return render(request, "dashboard.html", shop=shop, stats=stats, latest=latest,
                  page_connected=any(p.is_active for p in shop.pages), active="home")
