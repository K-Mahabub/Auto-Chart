"""Tools the AI agent can call. All are scoped to one shop; prices/totals are computed server-side."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import Conversation, Customer, Order, OrderItem, Product, Shop

DUPLICATE_WINDOW = timedelta(minutes=30)


@dataclass
class ToolContext:
    db: Session
    shop: Shop
    customer: Customer | None = None
    conversation: Conversation | None = None


def _money(v: Decimal) -> str:
    return f"{Decimal(v):.2f}".rstrip("0").rstrip(".")


def product_to_dict(p: Product, shop: Shop) -> dict:
    d = {
        "sku": p.sku,
        "name": p.name,
        "price": _money(p.price),
        "currency": shop.currency,
        "in_stock": p.stock > 0,
        "stock": p.stock,
    }
    if p.description:
        d["description"] = p.description
    if p.sizes:
        d["sizes"] = p.sizes
    if p.colors:
        d["colors"] = p.colors
    if p.variations:
        d["variations"] = p.variations
    if p.discount_note:
        d["discount"] = p.discount_note
    return d


def _active_products(ctx: ToolContext):
    return select(Product).where(Product.shop_id == ctx.shop.id, Product.is_active.is_(True))


def search_products(ctx: ToolContext, query: str = "", limit: int = 10) -> dict:
    query = (query or "").strip()
    stmt = _active_products(ctx)
    if query:
        terms = [t for t in re.split(r"[\s,]+", query) if t][:6]
        conds = []
        for t in terms:
            like = f"%{t}%"
            conds += [Product.sku.ilike(like), Product.name.ilike(like), Product.description.ilike(like)]
        stmt = stmt.where(or_(*conds))
    rows = ctx.db.scalars(stmt.order_by(Product.name).limit(max(1, min(limit, 25)))).all()
    if not rows and query:
        # exact SKU fallback with normalisation (e.g. "mv 002" -> "MV002")
        sku = re.sub(r"[\s\-_]", "", query).upper()
        rows = ctx.db.scalars(_active_products(ctx).where(
            func.upper(func.replace(Product.sku, "-", "")) == sku)).all()
    return {"products": [product_to_dict(p, ctx.shop) for p in rows], "count": len(rows)}


def get_product(ctx: ToolContext, sku: str) -> dict:
    p = _find_sku(ctx, sku)
    if p is None:
        return {"found": False}
    return {"found": True, "product": product_to_dict(p, ctx.shop)}


def _find_sku(ctx: ToolContext, sku: str) -> Product | None:
    sku = (sku or "").strip()
    p = ctx.db.scalar(_active_products(ctx).where(Product.sku == sku))
    if p is None:
        norm = re.sub(r"[\s\-_]", "", sku).upper()
        p = ctx.db.scalar(_active_products(ctx).where(
            func.upper(func.replace(Product.sku, "-", "")) == norm))
    return p


def compute_totals(shop: Shop, lines: list[tuple[Decimal, int]], inside_dhaka: bool) -> tuple[Decimal, Decimal, Decimal]:
    subtotal = sum((Decimal(price) * qty for price, qty in lines), Decimal("0"))
    delivery = Decimal(shop.delivery_inside_dhaka if inside_dhaka else shop.delivery_outside_dhaka)
    return subtotal, delivery, subtotal + delivery


def create_order(ctx: ToolContext, customer_name: str, phone: str, address: str, items: list[dict],
                 inside_dhaka: bool, area: str = "", payment_method: str = "Cash on Delivery",
                 notes: str = "") -> dict:
    missing = [k for k, v in {"customer_name": customer_name, "phone": phone, "address": address}.items()
               if not str(v or "").strip()]
    if missing:
        return {"ok": False, "error": f"missing fields: {', '.join(missing)}"}
    if not items:
        return {"ok": False, "error": "no items"}

    resolved = []
    for it in items:
        p = _find_sku(ctx, str(it.get("sku", "")))
        if p is None:
            return {"ok": False, "error": f"unknown product code {it.get('sku')!r}"}
        try:
            qty = int(it.get("quantity") or 1)
        except (TypeError, ValueError):
            qty = 1
        if qty < 1:
            return {"ok": False, "error": "quantity must be at least 1"}
        if p.stock < qty:
            return {"ok": False, "error": f"{p.sku} has only {p.stock} in stock"}
        resolved.append((p, qty, str(it.get("variation") or "")[:255]))

    phone_clean = re.sub(r"[^\d+]", "", phone)

    # Duplicate guard: identical recent order from the same customer -> return it instead.
    if ctx.customer is not None:
        recent = ctx.db.scalars(select(Order).where(
            Order.shop_id == ctx.shop.id, Order.customer_id == ctx.customer.id, Order.status == "New",
            Order.created_at >= datetime.now() - DUPLICATE_WINDOW)).all()
        wanted = sorted((p.sku, q, v) for p, q, v in resolved)
        for o in recent:
            if sorted((i.sku, i.quantity, i.variation) for i in o.items) == wanted:
                return {"ok": True, "duplicate": True, "order_id": o.id, "total": _money(o.total),
                        "currency": ctx.shop.currency}

    subtotal, delivery, total = compute_totals(ctx.shop, [(p.price, q) for p, q, _ in resolved], inside_dhaka)
    order = Order(
        shop_id=ctx.shop.id,
        customer_id=ctx.customer.id if ctx.customer else None,
        conversation_id=ctx.conversation.id if ctx.conversation else None,
        customer_name=customer_name.strip()[:255], phone=phone_clean[:32], address=address.strip(),
        area=(area or "").strip()[:255], is_inside_dhaka=bool(inside_dhaka),
        subtotal=subtotal, delivery_charge=delivery, total=total,
        payment_method=(payment_method or "Cash on Delivery")[:64], notes=notes or "",
        status="New", payment_status="Pending",
    )
    for p, q, v in resolved:
        order.items.append(OrderItem(product_id=p.id, sku=p.sku, product_name=p.name,
                                     quantity=q, unit_price=p.price, variation=v))
        p.stock -= q
    ctx.db.add(order)
    ctx.db.flush()
    return {"ok": True, "order_id": order.id, "subtotal": _money(subtotal), "delivery_charge": _money(delivery),
            "total": _money(total), "currency": ctx.shop.currency}


# ---------- OpenAI tool schemas ----------
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "search_products",
        "description": "Search the shop's product catalogue by product code (SKU), name or keywords. "
                       "Use an empty query to list available products. Returns price, stock, sizes, colors.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Product code like MV002, or keywords"}},
            "required": ["query"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_product",
        "description": "Get full details of one product by its exact product code (SKU).",
        "parameters": {"type": "object", "properties": {"sku": {"type": "string"}},
                       "required": ["sku"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "create_order",
        "description": "Create a confirmed order. Call ONLY after the customer clearly confirmed the order "
                       "summary. Prices and totals are calculated by the system.",
        "parameters": {"type": "object", "properties": {
            "customer_name": {"type": "string"},
            "phone": {"type": "string"},
            "address": {"type": "string", "description": "Full delivery address"},
            "area": {"type": "string", "description": "Area / district"},
            "inside_dhaka": {"type": "boolean", "description": "true if the delivery address is inside Dhaka city"},
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "sku": {"type": "string"},
                "quantity": {"type": "integer"},
                "variation": {"type": "string", "description": "size/color/variation, empty if none"}},
                "required": ["sku", "quantity", "variation"], "additionalProperties": False}},
            "payment_method": {"type": "string", "description": "e.g. Cash on Delivery, bKash"},
            "notes": {"type": "string", "description": "Only something the customer explicitly asked to note"}},
            "required": ["customer_name", "phone", "address", "area", "inside_dhaka", "items",
                         "payment_method", "notes"], "additionalProperties": False}}},
]

TOOL_FUNCS = {"search_products": search_products, "get_product": get_product, "create_order": create_order}


def run_tool(ctx: ToolContext, name: str, arguments: str) -> str:
    fn = TOOL_FUNCS.get(name)
    if fn is None:
        return json.dumps({"error": f"unknown tool {name}"})
    try:
        args = json.loads(arguments or "{}")
        result = fn(ctx, **args)
    except Exception as e:  # report to the model instead of crashing the conversation
        result = {"error": f"{type(e).__name__}: {e}"}
    return json.dumps(result, ensure_ascii=False, default=str)
