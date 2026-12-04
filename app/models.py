"""ORM models. Every business row is scoped to a Shop (multi-tenant)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON, Boolean, DateTime, ForeignKey, Integer, LargeBinary, Numeric, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import MYSQL_TABLE_OPTS, Base

ORDER_STATUSES = ["New", "Confirmed", "Shipped", "Delivered", "Cancelled"]
PAYMENT_STATUSES = ["Pending", "Paid", "Refunded"]

DEFAULT_ORDER_FORM = (
    "🛍️ Order Now, {shop_name}\n"
    "আপনার পছন্দের প্রোডাক্ট অর্ডার করতে নিচের তথ্যগুলো পূরণ করুন 👇\n"
    "👤 নাম:\n"
    "📞 ফোন নাম্বার:\n"
    "📍 সম্পূর্ণ ঠিকানা (এলাকা/জেলা):\n"
    "🔢 পরিমাণ:"
)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, server_default=func.now(), nullable=False)


class User(TimestampMixin, Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(255), default="")

    shop: Mapped["Shop"] = relationship(back_populates="owner", uselist=False, cascade="all, delete-orphan")


class Shop(TimestampMixin, Base):
    __tablename__ = "shops"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    business_info: Mapped[str] = mapped_column(Text, default="")
    delivery_inside_dhaka: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("80"))
    delivery_outside_dhaka: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("130"))
    currency: Mapped[str] = mapped_column(String(10), default="৳")
    bot_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    order_form_template: Mapped[str] = mapped_column(Text, default=DEFAULT_ORDER_FORM)

    owner: Mapped[User] = relationship(back_populates="shop")
    pages: Mapped[list["FacebookPage"]] = relationship(back_populates="shop", cascade="all, delete-orphan")


class FacebookPage(Base):
    __tablename__ = "facebook_pages"
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str] = mapped_column(String(64), unique=True)
    page_name: Mapped[str] = mapped_column(String(255), default="")
    access_token_enc: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    connected_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    shop: Mapped[Shop] = relationship(back_populates="pages")


class Product(TimestampMixin, Base):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("shop_id", "sku", name="uq_product_shop_sku"), MYSQL_TABLE_OPTS)
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id", ondelete="CASCADE"), index=True)
    sku: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="")
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    stock: Mapped[int] = mapped_column(Integer, default=0)
    sizes: Mapped[list] = mapped_column(JSON, default=list)
    colors: Mapped[list] = mapped_column(JSON, default=list)
    variations: Mapped[list] = mapped_column(JSON, default=list)
    discount_note: Mapped[str] = mapped_column(String(500), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    images: Mapped[list["ProductImage"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="ProductImage.id"
    )


class ProductImage(TimestampMixin, Base):
    __tablename__ = "product_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String(500))  # relative to media dir
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)

    product: Mapped[Product] = relationship(back_populates="images")


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (UniqueConstraint("page_id", "psid", name="uq_customer_page_psid"), MYSQL_TABLE_OPTS)
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str] = mapped_column(String(64))
    psid: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255), default="")
    profile_pic: Mapped[str] = mapped_column(String(1000), default="")
    first_seen: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id", ondelete="CASCADE"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), unique=True)
    page_id: Mapped[str] = mapped_column(String(64))
    ai_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    last_message_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, server_default=func.now(), index=True)

    customer: Mapped[Customer] = relationship()
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="Message.id"
    )


class Message(TimestampMixin, Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    direction: Mapped[str] = mapped_column(String(3))  # "in" / "out"
    msg_type: Mapped[str] = mapped_column(String(16), default="text")  # text/image/audio/sticker/other
    text: Mapped[str] = mapped_column(Text, default="")
    normalized_text: Mapped[str] = mapped_column(Text, default="")  # what the AI saw
    attachment_url: Mapped[str] = mapped_column(Text, default="")
    fb_mid: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    sent_by: Mapped[str] = mapped_column(String(16), default="customer")  # customer/ai/owner
    raw: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shops.id", ondelete="CASCADE"), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True)
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    customer_name: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str] = mapped_column(String(32), index=True)
    address: Mapped[str] = mapped_column(Text)
    area: Mapped[str] = mapped_column(String(255), default="")
    is_inside_dhaka: Mapped[bool] = mapped_column(Boolean, default=True)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    delivery_charge: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    payment_method: Mapped[str] = mapped_column(String(64), default="Cash on Delivery")
    payment_status: Mapped[str] = mapped_column(String(16), default="Pending")
    status: Mapped[str] = mapped_column(String(16), default="New", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")

    items: Mapped[list["OrderItem"]] = relationship(back_populates="order", cascade="all, delete-orphan")
    customer: Mapped[Customer | None] = relationship()


class OrderItem(Base):
    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), nullable=True)
    sku: Mapped[str] = mapped_column(String(64))
    product_name: Mapped[str] = mapped_column(String(255))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    variation: Mapped[str] = mapped_column(String(255), default="")

    order: Mapped[Order] = relationship(back_populates="items")
