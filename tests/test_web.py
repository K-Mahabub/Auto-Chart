import re

from fastapi.testclient import TestClient

from app.main import app
from app.models import Order, OrderItem, Product, Shop


def csrf(client, url):
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get(url).text).group(1)


def register(client, email="a@example.com"):
    tok = csrf(client, "/register")
    r = client.post("/register", data={"csrf_token": tok, "name": "Owner", "shop_name": "Marvelle",
                                       "email": email, "password": "password123"}, follow_redirects=False)
    assert r.status_code == 303
    return client


def test_requires_login():
    c = TestClient(app)
    r = c.get("/orders", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_register_login_and_pages(db):
    c = register(TestClient(app))
    for url in ["/", "/products", "/products/new", "/orders", "/inbox", "/settings"]:
        assert c.get(url).status_code == 200, url
    # logout + login
    c.post("/logout", data={"csrf_token": csrf(c, "/")})
    tok = csrf(c, "/login")
    assert c.post("/login", data={"csrf_token": tok, "email": "a@example.com", "password": "wrong"}).status_code == 400
    r = c.post("/login", data={"csrf_token": tok, "email": "a@example.com", "password": "password123"},
               follow_redirects=False)
    assert r.status_code == 303


def test_csrf_enforced():
    c = register(TestClient(app))
    assert c.post("/settings", data={"csrf_token": "nope"}).status_code == 403


def test_product_crud_with_image(db):
    import io
    from PIL import Image
    c = register(TestClient(app))
    buf = io.BytesIO(); Image.new("RGB", (20, 20), "red").save(buf, "PNG")
    tok = csrf(c, "/products/new")
    r = c.post("/products/new", data={"csrf_token": tok, "sku": "MV001", "name": "Tote", "price": "1200",
                                      "stock": "3", "colors": "Black, Brown", "is_active": "on"},
               files={"images": ("a.png", buf.getvalue(), "image/png")}, follow_redirects=False)
    assert r.status_code == 303
    p = db.query(Product).one()
    assert p.colors == ["Black", "Brown"] and len(p.images) == 1
    page = c.get(f"/products/{p.id}").text
    assert "MV001" in page and 'value="1200' in page
    # duplicate SKU rejected
    r = c.post("/products/new", data={"csrf_token": tok, "sku": "MV001", "name": "X", "price": "1"})
    assert r.status_code == 400 and "already uses" in r.text


def test_orders_isolated_between_shops(db):
    a = register(TestClient(app), "a@example.com")
    b = register(TestClient(app), "b@example.com")
    shop_a = db.query(Shop).filter_by(name="Marvelle").order_by(Shop.id).first()
    o = Order(shop_id=shop_a.id, customer_name="Rahim", phone="017", address="Mirpur", subtotal=100,
              delivery_charge=80, total=180)
    o.items.append(OrderItem(sku="MV1", product_name="Tote", quantity=1, unit_price=100))
    db.add(o); db.commit()
    assert "Rahim" in a.get("/orders").text and a.get(f"/orders/{o.id}").status_code == 200
    assert "Rahim" not in b.get("/orders").text and b.get(f"/orders/{o.id}").status_code == 404
    assert "Rahim" in a.get("/orders/export.csv").text


def test_deleting_owner_deletes_shop(db, shop):  # noqa: F811
    from app.models import User
    db.delete(db.get(User, shop.owner_user_id))
    db.commit()
    assert db.query(Shop).count() == 0 and db.query(Product).count() == 0


def test_oauth_url_scope_or_config_id(monkeypatch):
    from app.config import get_settings
    from app.services.messenger import oauth_dialog_url
    s = get_settings()
    assert "scope=pages_show_list" in oauth_dialog_url("https://x/cb", "st")
    monkeypatch.setattr(s, "fb_login_config_id", "999")
    url = oauth_dialog_url("https://x/cb", "st")
    assert "config_id=999" in url and "scope=" not in url and "client_id=123" in url
