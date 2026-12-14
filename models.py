from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

db = SQLAlchemy()


def utcnow_naive():
    """Return current UTC time as a naive datetime (compatible with SQLite and PostgreSQL)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Customer(db.Model):

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(100), nullable=False)

    shop_name = db.Column(db.String(150))

    mobile = db.Column(db.String(20))

    address = db.Column(db.Text)

    city = db.Column(db.String(100))

    email = db.Column(db.String(100), unique=True, nullable=False)
    
    password = db.Column(db.String(200), nullable=False)

class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(100), nullable=False)

    description = db.Column(db.String(500))

    image = db.Column(db.String(200))

    mrp = db.Column(db.Float, nullable=False)

    price = db.Column(db.Float, nullable=False)

    stock = db.Column(db.Integer, nullable=False)

    is_active = db.Column(db.Boolean, default=True, index=True)

class Cart(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    customer_id = db.Column(db.Integer, index=True)

    product_id = db.Column(db.Integer, index=True)

    quantity = db.Column(db.Integer)

class Order(db.Model):

    id = db.Column(db.Integer, primary_key=True)

    customer_id = db.Column(db.Integer, index=True)

    status = db.Column(db.String(50), index=True)

    created_at = db.Column(
    db.DateTime,
    default=lambda: datetime.now(
        ZoneInfo("Asia/Kolkata")
        )
    )

class OrderItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    order_id = db.Column(db.Integer, index=True)

    product_id = db.Column(db.Integer, index=True)

    quantity = db.Column(db.Integer)

class Admin(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    username = db.Column(db.String(100), unique=True)

    password = db.Column(db.String(255), nullable=False)


class PasswordResetToken(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    customer_id = db.Column(db.Integer, nullable=False, index=True)

    token_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)

    expires_at = db.Column(db.DateTime, nullable=False)

    used_at = db.Column(db.DateTime, nullable=True)

    created_at = db.Column(db.DateTime, default=utcnow_naive, nullable=False)


def ensure_indexes_and_constraints():
    """Idempotently create performance indexes and case-insensitive email unique index on existing DBs."""
    statements = [
        "CREATE INDEX IF NOT EXISTS ix_product_is_active ON product (is_active)",
        "CREATE INDEX IF NOT EXISTS ix_cart_customer_id ON cart (customer_id)",
        "CREATE INDEX IF NOT EXISTS ix_cart_product_id ON cart (product_id)",
        'CREATE INDEX IF NOT EXISTS ix_order_customer_id ON "order" (customer_id)',
        'CREATE INDEX IF NOT EXISTS ix_order_status ON "order" (status)',
        "CREATE INDEX IF NOT EXISTS ix_order_item_order_id ON order_item (order_id)",
        "CREATE INDEX IF NOT EXISTS ix_order_item_product_id ON order_item (product_id)",
        "CREATE INDEX IF NOT EXISTS ix_password_reset_token_customer_id ON password_reset_token (customer_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_password_reset_token_token_hash ON password_reset_token (token_hash)",
    ]
    for stmt in statements:
        db.session.execute(text(stmt))

    # Only add functional unique index if no duplicate case-insensitive emails exist
    dup = db.session.execute(
        text("SELECT 1 FROM customer GROUP BY LOWER(email) HAVING COUNT(*) > 1 LIMIT 1")
    ).first()
    if not dup:
        db.session.execute(
            text("CREATE UNIQUE INDEX IF NOT EXISTS ix_customer_email_lower ON customer (LOWER(email))")
        )

    dup_cart = db.session.execute(
        text("SELECT 1 FROM cart GROUP BY customer_id, product_id HAVING COUNT(*) > 1 LIMIT 1")
    ).first()
    if not dup_cart:
        db.session.execute(
            text("CREATE UNIQUE INDEX IF NOT EXISTS ix_cart_customer_product ON cart (customer_id, product_id)")
        )
    db.session.commit()