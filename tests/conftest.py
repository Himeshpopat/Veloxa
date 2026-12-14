import os
import tempfile
import pytest

# Isolate test database before importing app so instance/database.db is never touched
_test_db_fd, _test_db_path = tempfile.mkstemp(suffix=".db")
os.close(_test_db_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_test_db_path}"
os.environ["SECRET_KEY"] = "test-audit-secret-key-not-for-prod"
os.environ["MAIL_USERNAME"] = "noreply@veloxa.test"
os.environ["ORDER_EMAIL_RECEIVER"] = "orders@veloxa.test"
os.environ["BREVO_API_KEY"] = "test-brevo-key"

from app import app as flask_app  # noqa: E402
from models import db, ensure_indexes_and_constraints, Customer, Admin, Product, Cart, Order, OrderItem, PasswordResetToken  # noqa: E402
from routes.extensions import limiter  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def cleanup_temp_db():
    yield
    with flask_app.app_context():
        db.session.remove()
        db.engine.dispose()
    if os.path.exists(_test_db_path):
        try:
            os.remove(_test_db_path)
        except OSError:
            pass


@pytest.fixture()
def app():
    flask_app.config.update(
        TESTING=True,
        WTF_CSRF_ENABLED=True,
    )
    with flask_app.app_context():
        db.drop_all()
        db.create_all()
        ensure_indexes_and_constraints()
        # Reset in-memory rate limiter between tests
        try:
            limiter._storage.reset()
        except Exception:
            pass
    yield flask_app


@pytest.fixture()
def client(app):
    return app.test_client()


def extract_csrf(html_bytes: bytes) -> str:
    """Extract first csrf_token hidden input value from HTML."""
    import re
    m = re.search(rb'name="csrf_token"\s+value="([^"]+)"', html_bytes)
    assert m, "CSRF token not found in response HTML"
    return m.group(1).decode("utf-8")


@pytest.fixture()
def seed_users(app):
    with app.app_context():
        cust1 = Customer(
            name="Alice Shop",
            shop_name="Alice Wholesale",
            mobile="9876543210",
            city="Mumbai",
            address="123 Market St",
            email="alice@example.com",
            password=generate_password_hash("Password123!"),
        )
        cust2 = Customer(
            name="Bob Shop",
            shop_name="Bob Traders",
            mobile="9123456780",
            city="Delhi",
            address="456 Bazaar Rd",
            email="bob@example.com",
            password=generate_password_hash("Password123!"),
        )
        admin = Admin(
            username="admin",
            password=generate_password_hash("AdminPass123!"),
        )
        db.session.add_all([cust1, cust2, admin])
        db.session.commit()
        return {"cust1_id": cust1.id, "cust2_id": cust2.id, "admin_id": admin.id}
