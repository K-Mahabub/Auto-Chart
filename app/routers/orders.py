"""Orders panel: list, filter, detail, status updates, CSV export."""
import csv
import io
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.db import get_db
from app.models import ORDER_STATUSES, PAYMENT_STATUSES, Order, Product, Shop
from app.security import current_shop, verify_csrf
from app.templating import flash, render

router = APIRouter(prefix="/orders", tags=["orders"])


def _filtered(shop: Shop, status: str, q: str, date_from: str, date_to: str):
    stmt = select(Order).where(Order.shop_id == shop.id).options(selectinload(Order.items))
    if status in ORDER_STATUSES:
        stmt = stmt.where(Order.status == status)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Order.customer_name.ilike(like), Order.phone.ilike(like),
                              Order.address.ilike(like)))
    try:
        if date_from:
            stmt = stmt.where(Order.created_at >= datetime.combine(date.fromisoformat(date_from), datetime.min.time()))
        if date_to:
            stmt = stmt.where(Order.created_at < datetime.combine(date.fromisoformat(date_to) + timedelta(days=1),
                                                                  datetime.min.time()))
    except ValueError:
        pass
    return stmt.order_by(Order.id.desc())


@router.get("")
def list_orders(request: Request, status: str = "", q: str = "", date_from: str = "", date_to: str = "",
                page: int = 1, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    per = 50
    page = max(page, 1)
    orders = db.scalars(_filtered(shop, status, q, date_from, date_to).offset((page - 1) * per).limit(per + 1)).all()
    return render(request, "orders/list.html", shop=shop, orders=orders[:per], has_next=len(orders) > per,
                  page=page, status=status, q=q, date_from=date_from, date_to=date_to,
                  statuses=ORDER_STATUSES, active="orders")


@router.get("/export.csv")
def export_csv(status: str = "", q: str = "", date_from: str = "", date_to: str = "",
               shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    buf = io.StringIO()
    buf.write("﻿")  # Excel-friendly UTF-8 (Bangla)
    w = csv.writer(buf)
    w.writerow(["Order ID", "Date", "Customer", "Phone", "Address", "Area", "Items", "Subtotal",
                "Delivery", "Total", "Payment Method", "Payment Status", "Status", "Notes"])
    for o in db.scalars(_filtered(shop, status, q, date_from, date_to)).all():
        items = "; ".join(f"{i.sku} {i.product_name} x{i.quantity}" + (f" ({i.variation})" if i.variation else "")
                          for i in o.items)
        w.writerow([o.id, o.created_at.strftime("%Y-%m-%d %H:%M"), o.customer_name, o.phone, o.address, o.area,
                    items, o.subtotal, o.delivery_charge, o.total, o.payment_method, o.payment_status,
                    o.status, o.notes])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=orders.csv"})


def _get(db: Session, shop: Shop, oid: int) -> Order:
    o = db.get(Order, oid)
    if o is None or o.shop_id != shop.id:
        raise HTTPException(404, "Order not found")
    return o


@router.get("/{oid}")
def order_detail(oid: int, request: Request, shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    return render(request, "orders/detail.html", shop=shop, order=_get(db, shop, oid), statuses=ORDER_STATUSES,
                  payment_statuses=PAYMENT_STATUSES, active="orders")


@router.post("/{oid}/status", dependencies=[Depends(verify_csrf)])
def update_status(oid: int, request: Request, status: str = Form(...), payment_status: str = Form(...),
                  notes: str = Form(""), shop: Shop = Depends(current_shop), db: Session = Depends(get_db)):
    o = _get(db, shop, oid)
    if status not in ORDER_STATUSES or payment_status not in PAYMENT_STATUSES:
        raise HTTPException(400, "Invalid status")
    if status == "Cancelled" and o.status != "Cancelled":  # return stock
        for i in o.items:
            p = db.get(Product, i.product_id) if i.product_id else None
            if p:
                p.stock += i.quantity
    elif o.status == "Cancelled" and status != "Cancelled":
        for i in o.items:
            p = db.get(Product, i.product_id) if i.product_id else None
            if p:
                p.stock = max(0, p.stock - i.quantity)
    o.status, o.payment_status, o.notes = status, payment_status, notes
    db.commit()
    flash(request, f"Order #{o.id} updated")
    return RedirectResponse(f"/orders/{o.id}", 303)
