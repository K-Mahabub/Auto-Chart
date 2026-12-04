"""Convert all tables to utf8mb4 (emoji / Bangla) when the database default was older.

Revision ID: a1c2e3f4b5d6
Revises: 0de5385345b2
"""
from alembic import op

revision = "a1c2e3f4b5d6"
down_revision = "0de5385345b2"
branch_labels = None
depends_on = None

TABLES = ["users", "shops", "facebook_pages", "products", "product_images", "customers",
          "conversations", "messages", "orders", "order_items"]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name not in ("mysql", "mariadb"):
        return
    db = bind.exec_driver_sql("SELECT DATABASE()").scalar()
    bind.exec_driver_sql(f"ALTER DATABASE `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    bind.exec_driver_sql("SET FOREIGN_KEY_CHECKS=0")
    try:
        for t in TABLES:
            bind.exec_driver_sql(f"ALTER TABLE `{t}` CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    finally:
        bind.exec_driver_sql("SET FOREIGN_KEY_CHECKS=1")


def downgrade() -> None:
    pass
