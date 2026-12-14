import io
import json
import base64
from unittest.mock import patch
import pytest
from models import db, Customer, Product, Cart, Order, OrderItem
from tests.conftest import extract_csrf


def decode_flask_session_cookie(client):
    """Decode the client-side Flask session cookie payload (without verifying signature)."""
    cookie = client.get_cookie("session")
    if not cookie:
        return {}
    val = cookie.value
    if val.startswith("."):
        import zlib
        payload_b64 = val.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        return json.loads(zlib.decompress(base64.urlsafe_b64decode(padded)))
    payload_b64 = val.split(".")[0]
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


class TestAuthAndRegistrationAudit:
    def test_otp_not_exposed_in_session_cookie(self, client):
        """CRITICAL: OTP must not be readable in plaintext from the Flask session cookie."""
        r = client.get("/register")
        csrf = extract_csrf(r.data)

        with patch("routes.auth.send_email") as mock_send:
            r = client.post(
                "/register",
                data={
                    "csrf_token": csrf,
                    "name": "Eve",
                    "shop_name": "Eve Store",
                    "mobile": "9876543210",
                    "city": "Pune",
                    "address": "10 Main Rd",
                    "email": "victim@company.com",
                    "password": "StrongPassword123",
                },
            )
            assert r.status_code == 200
            assert mock_send.called

        cookie_data = decode_flask_session_cookie(client)
        assert "otp" not in cookie_data, f"Plaintext OTP leaked in session cookie: {cookie_data}"

    def test_case_insensitive_email_login_and_duplicate_prevention(self, client, app):
        """Email casing should not allow duplicate accounts or break login."""
        r = client.get("/register")
        csrf = extract_csrf(r.data)

        sent_otps = []
        def fake_send(to_email, subject, body):
            import re
            m = re.search(r"\b(\d{6})\b", body)
            if m:
                sent_otps.append(m.group(1))

        with patch("routes.auth.send_email", side_effect=fake_send):
            r = client.post(
                "/register",
                data={
                    "csrf_token": csrf,
                    "name": "Mixed Case",
                    "shop_name": "MC Shop",
                    "mobile": "9876543210",
                    "city": "Pune",
                    "address": "10 Main Rd",
                    "email": "MixedUser@Example.COM",
                    "password": "StrongPassword123",
                },
            )
            assert r.status_code == 200
            assert len(sent_otps) == 1

            csrf2 = extract_csrf(r.data)
            r = client.post(
                "/verify_otp",
                data={"csrf_token": csrf2, "otp": sent_otps[0]},
                follow_redirects=True,
            )
            assert b"Registration Successful" in r.data

        # 1) Login with lowercase version of the same email must succeed
        r = client.get("/login")
        csrf_login = extract_csrf(r.data)
        r = client.post(
            "/login",
            data={
                "csrf_token": csrf_login,
                "email": "mixeduser@example.com",
                "password": "StrongPassword123",
            },
            follow_redirects=False,
        )
        assert r.status_code == 302 and "/dashboard" in r.location

        # 2) Registering with different casing of the same email must be rejected as duplicate
        client.post("/logout", data={"csrf_token": csrf_login})
        r = client.get("/register")
        csrf_reg = extract_csrf(r.data)
        with patch("routes.auth.send_email") as mock_send:
            r = client.post(
                "/register",
                data={
                    "csrf_token": csrf_reg,
                    "name": "Dup User",
                    "shop_name": "Dup Shop",
                    "mobile": "9876543211",
                    "city": "Pune",
                    "address": "11 Main Rd",
                    "email": "mixeduser@example.com",
                    "password": "StrongPassword123",
                },
                follow_redirects=True,
            )
            assert b"Email already registered" in r.data
            assert not mock_send.called

    def test_register_form_preserves_values_on_validation_error(self, client):
        """Failed registration submission must not wipe user-entered form fields."""
        r = client.get("/register")
        csrf = extract_csrf(r.data)
        r = client.post(
            "/register",
            data={
                "csrf_token": csrf,
                "name": "John Doe",
                "shop_name": "Doe Traders",
                "mobile": "abc-invalid",
                "city": "Jaipur",
                "address": "77 Pink City",
                "email": "john@example.com",
                "password": "StrongPassword123",
            },
            follow_redirects=True,
        )
        assert b"Invalid mobile number" in r.data
        assert b"John Doe" in r.data
        assert b"Doe Traders" in r.data
        assert b"Jaipur" in r.data
        assert b"77 Pink City" in r.data
        assert b"john@example.com" in r.data
        # Password must NOT be echoed back
        assert b"StrongPassword123" not in r.data

    def test_login_form_preserves_email_on_failure(self, client, seed_users):
        """Failed login submission should preserve entered email."""
        r = client.get("/login")
        csrf = extract_csrf(r.data)
        r = client.post(
            "/login",
            data={
                "csrf_token": csrf,
                "email": "alice@example.com",
                "password": "WrongPassword!",
            },
            follow_redirects=True,
        )
        assert b"Invalid Email or Password" in r.data
        assert b"alice@example.com" in r.data

    def test_otp_brute_force_attempt_limit(self, client):
        """OTP verification must invalidate OTP after too many failed attempts."""
        r = client.get("/register")
        csrf = extract_csrf(r.data)
        with patch("routes.auth.send_email"):
            r = client.post(
                "/register",
                data={
                    "csrf_token": csrf,
                    "name": "BF Test",
                    "shop_name": "BF Shop",
                    "mobile": "9876543210",
                    "city": "Pune",
                    "address": "10 Main Rd",
                    "email": "bf@example.com",
                    "password": "StrongPassword123",
                },
            )
        for i in range(5):
            csrf_otp = extract_csrf(r.data)
            r = client.post(
                "/verify_otp",
                data={"csrf_token": csrf_otp, "otp": f"00000{i}"},
                follow_redirects=True,
            )
        # After exceeding max attempts, OTP session should be cleared and user redirected to /register
        assert b"Too many invalid OTP attempts" in r.data
        with client.session_transaction() as sess:
            assert "otp_hash" not in sess
            assert "registration_data" not in sess

    def test_failed_send_email_does_not_leave_stale_otp_session(self, client):
        """If send_email fails during /register, OTP session data must not remain active."""
        r = client.get("/register")
        csrf = extract_csrf(r.data)
        with patch("routes.auth.send_email", side_effect=RuntimeError("SMTP down")):
            r = client.post(
                "/register",
                data={
                    "csrf_token": csrf,
                    "name": "Mail Fail",
                    "shop_name": "MF Shop",
                    "mobile": "9876543210",
                    "city": "Pune",
                    "address": "10 Main Rd",
                    "email": "mailfail@example.com",
                    "password": "StrongPassword123",
                },
                follow_redirects=True,
            )
            assert b"Unable to send OTP" in r.data

        cookie_data = decode_flask_session_cookie(client)
        assert "otp_hash" not in cookie_data
        assert "otp" not in cookie_data
        assert "registration_data" not in cookie_data


class TestSecurityAndAuthorizationAudit:
    def test_csrf_error_returns_proper_redirect_not_400_with_location(self, client):
        """CSRF failure should redirect cleanly (302) or render 400 page, never 400 with Location."""
        r = client.post("/login", data={"email": "a@b.com", "password": "123"})
        # Either 302 redirect (browser follows) or 400 HTML error page (no Location header)
        if r.status_code == 400:
            assert "Location" not in r.headers
        else:
            assert r.status_code == 302

    def test_csrf_error_rejects_external_referrer_open_redirect(self, client):
        """CSRF error handler must not redirect to an external Referer."""
        r = client.post(
            "/login",
            data={"email": "a@b.com", "password": "123"},
            headers={"Referer": "https://evil.example/phish"},
        )
        if "Location" in r.headers:
            assert "evil.example" not in r.headers["Location"]

    def test_nan_and_inf_rejected_in_product_prices(self, client, app, seed_users):
        """safe_positive_float must reject nan and inf."""
        r = client.get("/admin_login")
        csrf = extract_csrf(r.data)
        client.post(
            "/admin_login",
            data={"csrf_token": csrf, "username": "admin", "password": "AdminPass123!"},
        )
        r = client.get("/add_product")
        csrf = extract_csrf(r.data)
        for bad_val in ["nan", "inf", "-inf", "Infinity"]:
            r = client.post(
                "/add_product",
                data={
                    "csrf_token": csrf,
                    "name": "Bad Product",
                    "mrp": bad_val,
                    "price": "100",
                    "stock": "10",
                    "image": (io.BytesIO(b"fakeimg"), "test.png"),
                },
                content_type="multipart/form-data",
            )
            assert r.status_code == 400, f"Accepted {bad_val} as valid float!"

    def test_customer_cannot_download_invoice_for_pending_or_cancelled_order(self, client, app, seed_users):
        """Customer should only download invoices for Confirmed or Delivered orders."""
        with app.app_context():
            p = Product(name="Widget", mrp=100, price=80, stock=10, is_active=True, image="x.png")
            db.session.add(p)
            db.session.flush()
            o = Order(customer_id=seed_users["cust1_id"], status="Pending")
            db.session.add(o)
            db.session.flush()
            db.session.add(OrderItem(order_id=o.id, product_id=p.id, quantity=1))
            db.session.commit()
            order_id = o.id

        r = client.get("/login")
        csrf = extract_csrf(r.data)
        client.post(
            "/login",
            data={"csrf_token": csrf, "email": "alice@example.com", "password": "Password123!"},
        )
        r = client.get(f"/download_invoice/{order_id}")
        assert r.status_code in (302, 403), f"Allowed invoice download for Pending order: {r.status_code}"

    def test_idor_on_orders_and_invoices(self, client, app, seed_users):
        """Customer 2 must not view, edit, cancel, or download invoice for Customer 1's order."""
        with app.app_context():
            p = Product(name="Widget", mrp=100, price=80, stock=10, is_active=True, image="x.png")
            db.session.add(p)
            db.session.flush()
            o = Order(customer_id=seed_users["cust1_id"], status="Pending")
            db.session.add(o)
            db.session.flush()
            oi = OrderItem(order_id=o.id, product_id=p.id, quantity=2)
            db.session.add(oi)
            db.session.commit()
            order_id, item_id, prod_id = o.id, oi.id, p.id

        r = client.get("/login")
        csrf = extract_csrf(r.data)
        client.post(
            "/login",
            data={"csrf_token": csrf, "email": "bob@example.com", "password": "Password123!"},
        )

        assert client.get(f"/order_details/{order_id}").status_code == 403
        assert client.get(f"/edit_order/{order_id}").status_code == 403
        assert client.get(f"/download_invoice/{order_id}").status_code == 403

        r_prod = client.get("/products")
        csrf2 = extract_csrf(r_prod.data)
        assert client.post(f"/increase_order_quantity/{item_id}", data={"csrf_token": csrf2}).status_code == 403
        assert client.post(f"/decrease_order_quantity/{item_id}", data={"csrf_token": csrf2}).status_code == 403
        assert client.post(f"/remove_order_item/{item_id}", data={"csrf_token": csrf2}).status_code == 403
        assert client.post(f"/add_to_order/{order_id}/{prod_id}", data={"csrf_token": csrf2}).status_code == 403
        assert client.post(f"/customer_cancel_order/{order_id}", data={"csrf_token": csrf2}).status_code == 403


class TestFunctionalWorkflowsAndEdgeCases:
    def test_end_to_end_order_and_invoice_workflow(self, client, app, seed_users):
        """Full B2B flow: admin adds product -> customer adds to cart -> places order -> edits -> admin confirms -> invoice -> delivers."""
        # 1) Admin login & add product
        r = client.get("/admin_login")
        csrf = extract_csrf(r.data)
        r = client.post(
            "/admin_login",
            data={"csrf_token": csrf, "username": "admin", "password": "AdminPass123!"},
            follow_redirects=True,
        )
        assert b"Welcome Back, Admin" in r.data

        r = client.get("/add_product")
        csrf = extract_csrf(r.data)
        with patch("cloudinary.uploader.upload", return_value={"secure_url": "https://cdn.example/p1.png"}):
            r = client.post(
                "/add_product",
                data={
                    "csrf_token": csrf,
                    "name": "Bulk Sugar 50kg",
                    "mrp": "2500",
                    "price": "2200",
                    "stock": "5",
                    "image": (io.BytesIO(b"pngbytes"), "sugar.png"),
                },
                content_type="multipart/form-data",
                follow_redirects=True,
            )
            assert b"Bulk Sugar 50kg" in r.data

        client.post("/admin_logout", data={"csrf_token": extract_csrf(r.data)})

        # 2) Customer login & add to cart
        r = client.get("/login")
        csrf = extract_csrf(r.data)
        r = client.post(
            "/login",
            data={"csrf_token": csrf, "email": "alice@example.com", "password": "Password123!"},
            follow_redirects=True,
        )
        assert b"Welcome, Alice Shop" in r.data

        with app.app_context():
            prod = Product.query.filter_by(name="Bulk Sugar 50kg").first()
            prod_id = prod.id

        r = client.get("/products")
        csrf = extract_csrf(r.data)
        r = client.post(f"/add_to_cart/{prod_id}", data={"csrf_token": csrf}, follow_redirects=True)
        assert b"Product added to cart." in r.data

        # 3) Place order
        r = client.get("/cart")
        csrf = extract_csrf(r.data)
        with patch("routes.orders.send_email"):
            r = client.post("/place_order", data={"csrf_token": csrf}, follow_redirects=True)
        assert b"Order #" in r.data

        with app.app_context():
            order = Order.query.filter_by(customer_id=seed_users["cust1_id"]).first()
            assert order is not None and order.status == "Pending"
            order_id = order.id
            item_id = OrderItem.query.filter_by(order_id=order_id).first().id

        # 4) Increase order quantity while Pending
        r = client.get(f"/edit_order/{order_id}")
        csrf = extract_csrf(r.data)
        r = client.post(f"/increase_order_quantity/{item_id}", data={"csrf_token": csrf}, follow_redirects=True)
        assert r.status_code == 200
        with app.app_context():
            assert OrderItem.query.get(item_id).quantity == 2

        client.post("/logout", data={"csrf_token": extract_csrf(r.data)})

        # 5) Admin confirms and delivers order
        r = client.get("/admin_login")
        csrf = extract_csrf(r.data)
        client.post("/admin_login", data={"csrf_token": csrf, "username": "admin", "password": "AdminPass123!"})

        r = client.get("/admin_orders")
        csrf = extract_csrf(r.data)
        r = client.post(f"/confirm_order/{order_id}", data={"csrf_token": csrf}, follow_redirects=True)
        assert r.status_code == 200

        with app.app_context():
            assert Order.query.get(order_id).status == "Confirmed"
            assert Product.query.get(prod_id).stock == 3

        # Admin download invoice
        r = client.get(f"/admin/download_invoice/{order_id}")
        assert r.status_code == 200
        assert r.mimetype == "application/pdf"
        assert r.data.startswith(b"%PDF")

        # Deliver order
        r = client.get("/admin_orders")
        csrf = extract_csrf(r.data)
        client.post(f"/deliver_order/{order_id}", data={"csrf_token": csrf}, follow_redirects=True)
        with app.app_context():
            assert Order.query.get(order_id).status == "Delivered"

    def test_profile_preserves_inputs_on_invalid_mobile(self, client, seed_users):
        r = client.get("/login")
        csrf = extract_csrf(r.data)
        client.post("/login", data={"csrf_token": csrf, "email": "alice@example.com", "password": "Password123!"})

        r = client.get("/profile")
        csrf = extract_csrf(r.data)
        r = client.post(
            "/profile",
            data={
                "csrf_token": csrf,
                "name": "Alice Updated",
                "shop_name": "Alice New Shop",
                "mobile": "bad-phone",
                "city": "Chennai",
                "address": "99 Marina Rd",
            },
        )
        assert b"Invalid mobile number" in r.data
        assert b"Alice Updated" in r.data
        assert b"Alice New Shop" in r.data
        assert b"Chennai" in r.data

    def test_add_to_cart_out_of_stock_does_not_claim_added(self, client, app, seed_users):
        with app.app_context():
            p = Product(name="ZeroStock", mrp=50, price=40, stock=0, is_active=True, image="x.png")
            db.session.add(p)
            db.session.commit()
            pid = p.id

        r = client.get("/login")
        csrf = extract_csrf(r.data)
        client.post("/login", data={"csrf_token": csrf, "email": "alice@example.com", "password": "Password123!"})

        r = client.get("/products")
        csrf = extract_csrf(r.data)
        r = client.post(f"/add_to_cart/{pid}", data={"csrf_token": csrf}, follow_redirects=True)
        assert b"Product added to cart." not in r.data
        assert b"out of stock" in r.data

    def test_security_headers_and_auth_guards(self, client):
        r = client.get("/")
        assert r.headers.get("X-Frame-Options") == "SAMEORIGIN"
        assert r.headers.get("X-Content-Type-Options") == "nosniff"
        assert r.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"

        for protected in ["/dashboard", "/products", "/cart", "/my_orders", "/profile"]:
            resp = client.get(protected, follow_redirects=False)
            assert resp.status_code == 302 and "/login" in resp.location

        for admin_protected in ["/admin_dashboard", "/admin_orders", "/add_product"]:
            resp = client.get(admin_protected, follow_redirects=False)
            assert resp.status_code == 302 and "/admin_login" in resp.location

    def test_login_rate_limiting(self, client, seed_users):
        r = client.get("/login")
        csrf = extract_csrf(r.data)
        statuses = []
        for _ in range(12):
            resp = client.post(
                "/login",
                data={"csrf_token": csrf, "email": "alice@example.com", "password": "wrong"},
            )
            statuses.append(resp.status_code)
        assert 429 in statuses, f"Rate limiter did not trigger 429: {statuses}"
