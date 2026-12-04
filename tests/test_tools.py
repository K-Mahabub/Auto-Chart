from decimal import Decimal

from app.models import Order, Product
from app.services.tools import ToolContext, create_order, get_product, search_products
from tests.conftest import make_shop


def items(qty=2, sku="MV002", variation="Black"):
    return [{"sku": sku, "quantity": qty, "variation": variation}]


def test_totals_computed_server_side(db, shop):
    ctx = ToolContext(db=db, shop=shop)
    r = create_order(ctx, "Rahim", "01711-000000", "House 1, Mirpur", items(2), inside_dhaka=True, area="Dhaka")
    assert r["ok"] and r["subtotal"] == "2500" and r["delivery_charge"] == "80" and r["total"] == "2580"
    o = db.get(Order, r["order_id"])
    assert o.phone == "01711000000" and o.items[0].unit_price == Decimal("1250")
    assert db.get(Product, o.items[0].product_id).stock == 3


def test_outside_dhaka(db, shop):
    r = create_order(ToolContext(db=db, shop=shop), "Karim", "017", "Sylhet", items(1), inside_dhaka=False)
    assert r["total"] == "1380"


def test_stock_and_unknown_sku(db, shop):
    ctx = ToolContext(db=db, shop=shop)
    assert not create_order(ctx, "A", "1", "addr", items(99), True)["ok"]
    assert not create_order(ctx, "A", "1", "addr", items(1, sku="NOPE"), True)["ok"]
    assert not create_order(ctx, "", "1", "addr", items(1), True)["ok"]


def test_duplicate_guard(db, shop):
    from app.models import Customer
    cust = Customer(shop_id=shop.id, page_id="PAGE1", psid="U1", name="Rahim")
    db.add(cust); db.flush()
    ctx = ToolContext(db=db, shop=shop, customer=cust)
    a = create_order(ctx, "Rahim", "017", "addr", items(1), True)
    b = create_order(ctx, "Rahim", "017", "addr", items(1), True)
    assert b["duplicate"] and a["order_id"] == b["order_id"]
    assert db.query(Order).count() == 1


def test_sku_normalisation_and_search(db, shop):
    ctx = ToolContext(db=db, shop=shop)
    assert get_product(ctx, "mv002")["found"]
    assert search_products(ctx, "tote")["count"] == 1
    assert search_products(ctx, "")["count"] == 1


def test_tenant_isolation(db, shop):
    other = make_shop(db, name="Other", email="o@example.com", page_id="PAGE2")
    db.add(Product(shop_id=other.id, sku="ZZ1", name="Secret", price=Decimal("5"), stock=1)); db.commit()
    ctx = ToolContext(db=db, shop=shop)
    assert not get_product(ctx, "ZZ1")["found"]
    assert all(p["sku"] != "ZZ1" for p in search_products(ctx, "")["products"])
    assert not create_order(ctx, "A", "1", "addr", items(1, sku="ZZ1"), True)["ok"]
