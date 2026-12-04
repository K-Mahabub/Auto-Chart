import os
import tempfile

from cryptography.fernet import Fernet

_tmp = tempfile.mkdtemp()
os.environ.update({
    "DATABASE_URL": os.environ.get("TEST_DATABASE_URL", f"sqlite:///{_tmp}/test.db"),
    "FERNET_KEY": Fernet.generate_key().decode(),
    "SECRET_KEY": "test-secret",
    "BASE_URL": "http://testserver",
    "FB_APP_SECRET": "appsecret",
    "FB_APP_ID": "123",
    "FB_VERIFY_TOKEN": "verify-me",
    "OPENAI_API_KEY": "sk-test",
    "IMAGE_MATCH_ENABLED": "false",
    "MEDIA_DIR": f"{_tmp}/media",
})

import pytest  # noqa: E402
from decimal import Decimal  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import FacebookPage, Product, Shop, User  # noqa: E402
from app.security import encrypt  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture
def db():
    s = SessionLocal()
    yield s
    s.close()


def make_shop(db, name="Marvelle", email="owner@example.com", page_id="PAGE1"):
    user = User(email=email, name="Owner", password_hash="x")
    user.shop = Shop(name=name, delivery_inside_dhaka=Decimal("80"), delivery_outside_dhaka=Decimal("130"))
    db.add(user)
    db.flush()
    db.add(FacebookPage(shop_id=user.shop.id, page_id=page_id, page_name=name, access_token_enc=encrypt("PAGE_TOKEN")))
    db.add(Product(shop_id=user.shop.id, sku="MV002", name="Classic Tote Bag", price=Decimal("1250"), stock=5,
                   colors=["Black", "Brown"]))
    db.commit()
    return user.shop


@pytest.fixture
def shop(db):
    return make_shop(db)
