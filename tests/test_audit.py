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
                    "image": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 16), "test.png"),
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
                    "image": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 16), "sugar.png"),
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
            assert db.session.get(OrderItem, item_id).quantity == 2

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
            assert db.session.get(Order, order_id).status == "Confirmed"
            assert db.session.get(Product, prod_id).stock == 3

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
            assert db.session.get(Order, order_id).status == "Delivered"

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


class TestDeepAuditRegressions:
    def test_order_edit_decrease_remove_and_add_to_order_work_end_to_end(self, client, app, seed_users):
        """Regression for NameError/UnboundLocalError 500s in decrease_order_quantity, remove_order_item, add_to_order."""
        with app.app_context():
            p1 = Product(name="Item A", mrp=100, price=80, stock=10, is_active=True, image="a.png")
            p2 = Product(name="Item B", mrp=100, price=90, stock=10, is_active=True, image="b.png")
            p3 = Product(name="Item C", mrp=100, price=95, stock=10, is_active=True, image="c.png")
            db.session.add_all([p1, p2, p3])
            db.session.flush()
            o = Order(customer_id=seed_users["cust1_id"], status="Pending")
            db.session.add(o)
            db.session.flush()
            oi1 = OrderItem(order_id=o.id, product_id=p1.id, quantity=2)
            oi2 = OrderItem(order_id=o.id, product_id=p2.id, quantity=1)
            db.session.add_all([oi1, oi2])
            db.session.commit()
            oid, oi1_id, oi2_id, p3_id = o.id, oi1.id, oi2.id, p3.id

        r = client.get("/login")
        csrf = extract_csrf(r.data)
        client.post("/login", data={"csrf_token": csrf, "email": "alice@example.com", "password": "Password123!"})

        r = client.get(f"/edit_order/{oid}")
        csrf = extract_csrf(r.data)

        # Decrease quantity 2 -> 1
        r = client.post(f"/decrease_order_quantity/{oi1_id}", data={"csrf_token": csrf}, follow_redirects=True)
        assert r.status_code == 200
        with app.app_context():
            assert db.session.get(OrderItem, oi1_id).quantity == 1

        # Add third product to pending order
        r = client.post(f"/add_to_order/{oid}/{p3_id}", data={"csrf_token": csrf}, follow_redirects=True)
        assert r.status_code == 200
        with app.app_context():
            assert OrderItem.query.filter_by(order_id=oid, product_id=p3_id).first() is not None

        # Remove item oi2
        r = client.post(f"/remove_order_item/{oi2_id}", data={"csrf_token": csrf}, follow_redirects=True)
        assert r.status_code == 200
        with app.app_context():
            assert db.session.get(OrderItem, oi2_id) is None

    def test_concurrent_confirm_order_never_oversells_stock(self, app, seed_users):
        """Atomic conditional updates must prevent overselling or double confirmation."""
        import threading

        with app.app_context():
            p = Product(name="Limited", mrp=100, price=90, stock=5, is_active=True, image="l.png")
            db.session.add(p)
            db.session.flush()
            o1 = Order(customer_id=seed_users["cust1_id"], status="Pending")
            o2 = Order(customer_id=seed_users["cust2_id"], status="Pending")
            db.session.add_all([o1, o2])
            db.session.flush()
            db.session.add_all([
                OrderItem(order_id=o1.id, product_id=p.id, quantity=4),
                OrderItem(order_id=o2.id, product_id=p.id, quantity=4),
            ])
            db.session.commit()
            pid, o1_id, o2_id = p.id, o1.id, o2.id

        app.config["WTF_CSRF_ENABLED"] = False
        try:
            barrier = threading.Barrier(2)

            def confirm(oid):
                c = app.test_client()
                with c.session_transaction() as sess:
                    sess["admin_id"] = seed_users["admin_id"]
                barrier.wait()
                c.post(f"/confirm_order/{oid}")

            t1 = threading.Thread(target=confirm, args=(o1_id,))
            t2 = threading.Thread(target=confirm, args=(o2_id,))
            t1.start()
            t2.start()
            t1.join()
            t2.join()

            with app.app_context():
                prod = db.session.get(Product, pid)
                s1 = db.session.get(Order, o1_id).status
                s2 = db.session.get(Order, o2_id).status
                assert prod.stock >= 0, f"Oversold stock: {prod.stock}"
                assert {s1, s2} == {"Confirmed", "Pending"}, f"Unexpected statuses: {s1}, {s2}"
                assert prod.stock == 1
        finally:
            app.config["WTF_CSRF_ENABLED"] = True

    def test_cannot_confirm_empty_order(self, client, app, seed_users):
        with app.app_context():
            o = Order(customer_id=seed_users["cust1_id"], status="Pending")
            db.session.add(o)
            db.session.commit()
            oid = o.id

        r = client.get("/admin_login")
        client.post("/admin_login", data={"csrf_token": extract_csrf(r.data), "username": "admin", "password": "AdminPass123!"})
        r = client.get("/admin_orders")
        r = client.post(f"/confirm_order/{oid}", data={"csrf_token": extract_csrf(r.data)}, follow_redirects=True)
        assert b"Cannot confirm an empty order" in r.data
        with app.app_context():
            assert db.session.get(Order, oid).status == "Pending"

    def test_fake_image_magic_bytes_rejected(self, client, seed_users):
        r = client.get("/admin_login")
        client.post("/admin_login", data={"csrf_token": extract_csrf(r.data), "username": "admin", "password": "AdminPass123!"})
        r = client.get("/add_product")
        csrf = extract_csrf(r.data)
        with patch("cloudinary.uploader.upload") as mock_up:
            r = client.post(
                "/add_product",
                data={
                    "csrf_token": csrf,
                    "name": "Fake PNG",
                    "mrp": "100",
                    "price": "90",
                    "stock": "5",
                    "image": (io.BytesIO(b"<script>alert(1)</script>"), "evil.png"),
                },
                content_type="multipart/form-data",
            )
            assert b"Invalid file type" in r.data
            assert not mock_up.called

    def test_like_wildcards_escaped_in_product_search(self, client, app, seed_users):
        with app.app_context():
            db.session.add_all([
                Product(name="100% Pure Ghee", mrp=500, price=450, stock=5, is_active=True, image="g.png"),
                Product(name="Plain Rice", mrp=200, price=180, stock=5, is_active=True, image="r.png"),
            ])
            db.session.commit()

        r = client.get("/login")
        client.post("/login", data={"csrf_token": extract_csrf(r.data), "email": "alice@example.com", "password": "Password123!"})

        r = client.get("/products?search=%25")
        assert b"100% Pure Ghee" in r.data
        assert b"Plain Rice" not in r.data

    def test_stale_session_for_deleted_customer_redirects_cleanly(self, client, app, seed_users):
        r = client.get("/login")
        client.post("/login", data={"csrf_token": extract_csrf(r.data), "email": "alice@example.com", "password": "Password123!"})
        with app.app_context():
            c = db.session.get(Customer, seed_users["cust1_id"])
            db.session.delete(c)
            db.session.commit()

        r = client.get("/dashboard", follow_redirects=False)
        assert r.status_code == 302 and "/login" in r.location

    def test_order_details_handles_deleted_customer_safely(self, client, app, seed_users):
        with app.app_context():
            p = Product(name="SafeProd", mrp=100, price=80, stock=5, is_active=True, image="s.png")
            db.session.add(p)
            db.session.flush()
            o = Order(customer_id=999999, status="Confirmed")
            db.session.add(o)
            db.session.flush()
            db.session.add(OrderItem(order_id=o.id, product_id=p.id, quantity=1))
            db.session.commit()
            oid = o.id

        r = client.get("/admin_login")
        client.post("/admin_login", data={"csrf_token": extract_csrf(r.data), "username": "admin", "password": "AdminPass123!"})
        r = client.get(f"/order_details/{oid}")
        assert r.status_code == 200
        assert b"Deleted Customer" in r.data

    def test_dashboard_query_count_and_latency_budget(self, client, app, seed_users):
        """Dashboard must execute <= 3 SQL queries (user lookup, aggregated order stats, cart count)."""
        from sqlalchemy import event
        import time

        r = client.get("/login")
        client.post("/login", data={"csrf_token": extract_csrf(r.data), "email": "alice@example.com", "password": "Password123!"})

        queries = []
        with app.app_context():
            def on_query(conn, cursor, statement, *args):
                queries.append(statement)

            event.listen(db.engine, "before_cursor_execute", on_query)
            t0 = time.perf_counter()
            r = client.get("/dashboard")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            event.remove(db.engine, "before_cursor_execute", on_query)

        assert r.status_code == 200
        assert len(queries) <= 3, f"Expected <=3 queries on /dashboard, got {len(queries)}: {queries}"
        assert elapsed_ms < 500, f"Dashboard too slow: {elapsed_ms:.1f}ms"

    def test_oversized_fields_rejected_before_db(self, client):
        r = client.get("/register")
        csrf = extract_csrf(r.data)
        r = client.post(
            "/register",
            data={
                "csrf_token": csrf,
                "name": "A" * 101,
                "shop_name": "Shop",
                "mobile": "9876543210",
                "city": "City",
                "address": "Address",
                "email": "long@example.com",
                "password": "StrongPassword123",
            },
        )
        assert r.status_code == 200
        assert b"exceed the maximum allowed length" in r.data

    def test_database_indexes_created(self, app):
        from sqlalchemy import text
        with app.app_context():
            rows = db.session.execute(
                text("SELECT name FROM sqlite_master WHERE type='index'")
            ).fetchall()
            idx_names = {r[0] for r in rows}
            expected = {
                "ix_product_is_active",
                "ix_cart_customer_id",
                "ix_cart_product_id",
                "ix_order_customer_id",
                "ix_order_status",
                "ix_order_item_order_id",
                "ix_order_item_product_id",
                "ix_customer_email_lower",
            }
            missing = expected - idx_names
            assert not missing, f"Missing DB indexes: {missing}"


class TestUsabilityFixes:
    def test_login_page_has_accessible_password_label(self, client):
        r = client.get("/login")
        assert r.status_code == 200
        assert b'for="loginEmail"' in r.data
        assert b'for="loginPassword"' in r.data
        assert b'aria-label="Toggle password visibility"' in r.data

    def test_register_displays_all_flashed_messages_and_otp_email_expiry(self, client):
        with client.session_transaction() as sess:
            sess["_flashes"] = [("message", "First warning"), ("message", "Second warning")]
        r = client.get("/register")
        assert b"First warning" in r.data
        assert b"Second warning" in r.data

        csrf = extract_csrf(r.data)
        with patch("routes.auth.send_email"):
            r = client.post(
                "/register",
                data={
                    "csrf_token": csrf,
                    "name": "OTP User",
                    "shop_name": "OTP Shop",
                    "mobile": "9876543210",
                    "city": "Pune",
                    "address": "10 Main Rd",
                    "email": "otpuser@example.com",
                    "password": "StrongPassword123",
                },
            )
        assert r.status_code == 200
        assert b"otpuser@example.com" in r.data
        assert b"Valid for 5 minutes" in r.data

    def test_products_disables_out_of_stock_and_backend_enforces(self, client, app, seed_users):
        with app.app_context():
            p_zero = Product(name="Sold Out Item", mrp=100, price=80, stock=0, is_active=True, image="z.png")
            p_ok = Product(name="In Stock Item", mrp=100, price=80, stock=5, is_active=True, image="o.png")
            db.session.add_all([p_zero, p_ok])
            db.session.commit()
            zero_id = p_zero.id

        r = client.get("/login")
        client.post("/login", data={"csrf_token": extract_csrf(r.data), "email": "alice@example.com", "password": "Password123!"})

        r = client.get("/products")
        assert b"Out of Stock" in r.data
        assert f'action="/add_to_cart/{zero_id}"'.encode() not in r.data
        assert b"Add To Cart" in r.data

        # Direct POST to out-of-stock item is still blocked by backend
        r = client.post(f"/add_to_cart/{zero_id}", data={"csrf_token": extract_csrf(r.data)}, follow_redirects=True)
        assert b"out of stock" in r.data

    def test_save_order_validates_pending_ownership_and_stock(self, client, app, seed_users):
        with app.app_context():
            p = Product(name="EditItem", mrp=100, price=80, stock=3, is_active=True, image="e.png")
            db.session.add(p)
            db.session.flush()
            o1 = Order(customer_id=seed_users["cust1_id"], status="Pending")
            o2 = Order(customer_id=seed_users["cust2_id"], status="Pending")
            db.session.add_all([o1, o2])
            db.session.flush()
            db.session.add(OrderItem(order_id=o1.id, product_id=p.id, quantity=2))
            db.session.add(OrderItem(order_id=o2.id, product_id=p.id, quantity=1))
            db.session.commit()
            o1_id, o2_id = o1.id, o2.id

        r = client.get("/login")
        client.post("/login", data={"csrf_token": extract_csrf(r.data), "email": "alice@example.com", "password": "Password123!"})

        r = client.get(f"/edit_order/{o1_id}")
        assert b'action="/save_order/' in r.data
        csrf = extract_csrf(r.data)

        # Valid save redirects to /my_orders with confirmation
        r = client.post(f"/save_order/{o1_id}", data={"csrf_token": csrf}, follow_redirects=True)
        assert r.status_code == 200
        assert b"Order changes saved." in r.data

        # IDOR: cannot save another customer's order
        assert client.post(f"/save_order/{o2_id}", data={"csrf_token": csrf}).status_code == 403

    def test_desktop_navbar_includes_customer_logout(self, client, seed_users):
        r = client.get("/login")
        client.post("/login", data={"csrf_token": extract_csrf(r.data), "email": "alice@example.com", "password": "Password123!"})
        r = client.get("/dashboard")
        assert r.status_code == 200
        # Both desktop navbar and mobile offcanvas have /logout forms
        assert r.data.count(b'action="/logout"') >= 2
