from flask import Blueprint, render_template, request, session, redirect, flash, current_app, url_for
from werkzeug.security import generate_password_hash, check_password_hash
from email_validator import validate_email, EmailNotValidError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import hashlib
import hmac
import os
import secrets
import re

from utils.brevo_email import send_email

from models import db, Customer, Admin, PasswordResetToken, utcnow_naive
from routes.extensions import limiter
from routes.helpers import logger

IST = ZoneInfo("Asia/Kolkata")
MAX_OTP_ATTEMPTS = 5
RESET_TOKEN_EXPIRY_MINUTES = 15

auth_bp = Blueprint('auth', __name__)


def _hash_reset_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest for storing password reset tokens safely."""
    return hashlib.sha256(raw_token.encode('utf-8')).hexdigest()


def _build_reset_url(raw_token: str) -> str:
    """Build password reset URL using configured APP_BASE_URL when set to prevent Host header poisoning."""
    base_url = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    path = url_for('auth.reset_password', token=raw_token)
    if base_url:
        return f"{base_url}{path}"
    return url_for('auth.reset_password', token=raw_token, _external=True)


def _hash_otp(otp: str) -> str:
    """Compute an HMAC-SHA256 digest of the OTP using the app secret key."""
    secret = current_app.secret_key
    key = secret.encode('utf-8') if isinstance(secret, str) else secret
    return hmac.new(key, otp.encode('utf-8'), hashlib.sha256).hexdigest()


def _clear_otp_session() -> None:
    session.pop('otp', None)
    session.pop('otp_hash', None)
    session.pop('otp_time', None)
    session.pop('otp_attempts', None)
    session.pop('registration_data', None)


@auth_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if not email or not password or len(email) > 100 or len(password) > 128:
            flash('Email and password are required.' if not email or not password else 'Invalid Email or Password')
            return render_template('login.html', email=email[:100])

        customer = Customer.query.filter(func.lower(Customer.email) == email).first()

        if customer and check_password_hash(customer.password, password):
            # Regenerate session to prevent fixation
            session.clear()
            session['customer_id'] = customer.id
            session.permanent = True
            logger.info("Customer %s logged in.", customer.id)
            return redirect('/dashboard')

        logger.warning("Failed login attempt for email: [redacted]")
        flash('Invalid Email or Password', 'danger')
        return render_template('login.html', email=email)

    return render_template('login.html', email='')


@auth_bp.route('/register', methods=['GET', 'POST'])
@limiter.limit("5 per minute", methods=["POST"])
def register():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        shop_name = request.form.get('shop_name', '').strip()
        mobile = request.form.get('mobile', '').strip()
        city = request.form.get('city', '').strip()
        address = request.form.get('address', '').strip()
        raw_email = request.form.get('email', '').strip()
        password = request.form.get('password', '')

        form_data = {
            'name': name,
            'shop_name': shop_name,
            'mobile': mobile,
            'city': city,
            'address': address,
            'email': raw_email,
        }

        # Required field validation
        if not all([name, shop_name, mobile, city, address, raw_email, password]):
            flash('All fields are required.')
            return render_template('register.html', show_otp=False, form_data=form_data)

        if len(name) > 100 or len(shop_name) > 150 or len(city) > 100 or len(raw_email) > 100 or len(address) > 1000:
            flash('One or more fields exceed the maximum allowed length.')
            return render_template('register.html', show_otp=False, form_data=form_data)

        try:
            email = validate_email(
                raw_email,
                check_deliverability=False
            ).normalized.lower()
        except EmailNotValidError:
            flash('Invalid email format.')
            return render_template('register.html', show_otp=False, form_data=form_data)

        if len(email) > 100:
            flash('Email address is too long.')
            return render_template('register.html', show_otp=False, form_data=form_data)

        if len(password) < 8 or len(password) > 128:
            flash('Password must be between 8 and 128 characters.')
            return render_template('register.html', show_otp=False, form_data=form_data)

        if not re.match(r'^\d{7,15}$', mobile):
            flash('Invalid mobile number.')
            return render_template('register.html', show_otp=False, form_data=form_data)

        existing_customer = Customer.query.filter(func.lower(Customer.email) == email).first()
        if existing_customer:
            flash('Email already registered')
            return render_template('register.html', show_otp=False, form_data=form_data)

        otp = str(secrets.randbelow(900000) + 100000)

        try:
            send_email(
                email,
                "Veloxa Registration OTP",
                f"""Your OTP for Veloxa Registration is:

        {otp}

        Do not share this OTP with anyone.

        This OTP is valid for 5 minutes."""
            )

            logger.info("Registration OTP sent to [redacted email].")

        except Exception as e:
            logger.exception("Failed to send registration OTP email: %s", e)
            _clear_otp_session()
            flash("Unable to send OTP at the moment. Please try again later.", 'danger')
            return render_template('register.html', show_otp=False, form_data=form_data)

        session['otp_hash'] = _hash_otp(otp)
        session['otp_time'] = datetime.now(IST).isoformat()
        session['otp_attempts'] = 0
        session['registration_data'] = {
            'name': name,
            'shop_name': shop_name,
            'mobile': mobile,
            'city': city,
            'address': address,
            'email': email,
            'password': generate_password_hash(password)
        }

        return render_template('register.html', show_otp=True, form_data={}, otp_email=email)

    return render_template('register.html', show_otp=False, form_data={})


@auth_bp.route('/verify_otp', methods=['POST'])
@limiter.limit("10 per minute")
def verify_otp():
    if 'otp_time' not in session or 'otp_hash' not in session or 'registration_data' not in session:
        return redirect('/register')

    entered_otp = request.form.get('otp', '').strip()

    if not re.match(r'^\d{6}$', entered_otp):
        flash('Invalid OTP format.')
        otp_email = session.get('registration_data', {}).get('email', '')
        return render_template('register.html', show_otp=True, form_data={}, otp_email=otp_email)

    otp_time = datetime.fromisoformat(session['otp_time'])

    if datetime.now(IST) - otp_time > timedelta(minutes=5):
        _clear_otp_session()
        flash('OTP Expired. Please register again.', 'danger')
        return redirect('/register')

    if hmac.compare_digest(_hash_otp(entered_otp), session.get('otp_hash', '')):
        data = session['registration_data']

        existing_customer = Customer.query.filter(
            func.lower(Customer.email) == data['email'].lower()
        ).first()
        if existing_customer:
            _clear_otp_session()
            flash('Email already registered')
            return redirect('/login')

        customer = Customer(
            name=data['name'],
            shop_name=data['shop_name'],
            mobile=data['mobile'],
            city=data['city'],
            address=data['address'],
            email=data['email'],
            password=data['password']
        )

        try:
            db.session.add(customer)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            _clear_otp_session()
            flash('Email already registered')
            return redirect('/login')

        _clear_otp_session()

        logger.info("New customer registered successfully.")
        flash('Registration Successful', 'success')
        return redirect('/login')

    attempts = session.get('otp_attempts', 0) + 1
    if attempts >= MAX_OTP_ATTEMPTS:
        _clear_otp_session()
        flash('Too many invalid OTP attempts. Please register again.', 'danger')
        return redirect('/register')

    session['otp_attempts'] = attempts
    flash('Invalid OTP', 'danger')
    otp_email = session.get('registration_data', {}).get('email', '')
    return render_template('register.html', show_otp=True, form_data={}, otp_email=otp_email)


@auth_bp.route('/resend_otp', methods=['POST'])
@limiter.limit("3 per minute")
def resend_otp():
    if 'registration_data' not in session:
        return redirect('/register')

    otp = str(secrets.randbelow(900000) + 100000)
    email = session['registration_data']['email']

    try:
        send_email(
            email,
            "Veloxa Registration OTP",
            f"""Your OTP for Veloxa Registration is:

    {otp}

    Do not share this OTP with anyone.

    This OTP is valid for 5 minutes."""
        )

        logger.info("OTP resent to [redacted email].")

    except Exception as e:
        logger.exception("Failed to resend OTP email: %s", e)
        flash("Unable to resend OTP. Please try again later.", 'danger')
        return render_template("register.html", show_otp=True, form_data={}, otp_email=email)

    session['otp_hash'] = _hash_otp(otp)
    session['otp_time'] = datetime.now(IST).isoformat()
    session['otp_attempts'] = 0

    flash("New OTP sent successfully.", 'success')
    return render_template("register.html", show_otp=True, form_data={}, otp_email=email)


@auth_bp.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect('/login')


@auth_bp.route('/admin_login', methods=['GET', 'POST'])
@limiter.limit("10 per minute", methods=["POST"])
def admin_login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')

        if not username or not password or len(username) > 100 or len(password) > 128:
            flash('Username and password are required.' if not username or not password else 'Invalid Username or Password')
            return render_template('admin_login.html', username=username[:100])

        admin = Admin.query.filter_by(username=username).first()

        if admin and check_password_hash(admin.password, password):
            session.clear()
            session['admin_id'] = admin.id
            session.permanent = True
            logger.info("Admin %s logged in.", admin.id)
            return redirect('/admin_dashboard')

        logger.warning("Failed admin login attempt for username: [redacted]")
        flash('Invalid Username or Password', 'danger')
        return render_template('admin_login.html', username=username)

    return render_template('admin_login.html', username='')


@auth_bp.route('/admin_logout', methods=['POST'])
def admin_logout():
    session.clear()
    return redirect('/admin_login')


@auth_bp.route('/forgot_password', methods=['GET', 'POST'])
@limiter.limit("5 per minute", methods=["POST"])
def forgot_password():
    if request.method == 'POST':
        raw_email = request.form.get('email', '').strip()
        if not raw_email:
            flash('Email address is required.')
            return render_template('forgot_password.html', email=raw_email)

        if len(raw_email) > 100:
            flash('Invalid email format.')
            return render_template('forgot_password.html', email=raw_email[:100])

        try:
            email = validate_email(raw_email, check_deliverability=False).normalized.lower()
        except EmailNotValidError:
            flash('Invalid email format.')
            return render_template('forgot_password.html', email=raw_email)

        customer = Customer.query.filter(func.lower(Customer.email) == email).first()
        if customer:
            now = utcnow_naive()
            raw_token = secrets.token_urlsafe(32)
            token_hash = _hash_reset_token(raw_token)
            expires_at = now + timedelta(minutes=RESET_TOKEN_EXPIRY_MINUTES)

            try:
                db.session.query(PasswordResetToken).filter(
                    PasswordResetToken.customer_id == customer.id,
                    PasswordResetToken.used_at.is_(None),
                ).update({'used_at': now}, synchronize_session=False)

                reset_entry = PasswordResetToken(
                    customer_id=customer.id,
                    token_hash=token_hash,
                    expires_at=expires_at,
                )
                db.session.add(reset_entry)
                db.session.flush()

                reset_url = _build_reset_url(raw_token)
                send_email(
                    customer.email,
                    "Veloxa Password Reset",
                    f"""You requested a password reset for your Veloxa account.

Reset your password using this link (valid for {RESET_TOKEN_EXPIRY_MINUTES} minutes):

{reset_url}

If you did not request this, you can safely ignore this email."""
                )
                db.session.commit()
                logger.info("Password reset email sent for customer id=%s.", customer.id)
            except Exception as e:
                db.session.rollback()
                logger.exception("Failed to process password reset request: %s", e)

        flash('If an account with that email exists, a password reset link has been sent.', 'info')
        return redirect('/login')

    return render_template('forgot_password.html', email='')


@auth_bp.route('/reset_password/<token>', methods=['GET', 'POST'])
@limiter.limit("10 per minute")
def reset_password(token):
    if not token or len(token) > 128:
        flash('This password reset link is invalid or has expired.')
        return redirect('/forgot_password')

    token_hash = _hash_reset_token(token)
    now = utcnow_naive()
    reset_record = PasswordResetToken.query.filter_by(token_hash=token_hash).first()

    if not reset_record or reset_record.used_at is not None or reset_record.expires_at <= now:
        flash('This password reset link is invalid or has expired.')
        return redirect('/forgot_password')

    if request.method == 'POST':
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        if len(password) < 8 or len(password) > 128:
            flash('Password must be between 8 and 128 characters.')
            return render_template('reset_password.html', token=token)

        if password != confirm_password:
            flash('Passwords do not match.')
            return render_template('reset_password.html', token=token)

        try:
            consume_now = utcnow_naive()
            consumed = db.session.query(PasswordResetToken).filter(
                PasswordResetToken.id == reset_record.id,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.expires_at > consume_now,
            ).update({'used_at': consume_now}, synchronize_session=False)

            if not consumed:
                db.session.rollback()
                flash('This password reset link is invalid or has expired.')
                return redirect('/forgot_password')

            customer = db.session.get(Customer, reset_record.customer_id)
            if not customer:
                db.session.rollback()
                flash('This password reset link is invalid or has expired.')
                return redirect('/forgot_password')

            customer.password = generate_password_hash(password)
            db.session.commit()
        except SQLAlchemyError as e:
            db.session.rollback()
            logger.exception("Database error during password reset: %s", e)
            flash('Unable to reset password right now. Please try again.')
            return render_template('reset_password.html', token=token)

        session.clear()
        logger.info("Password reset completed for customer id=%s.", customer.id)
        flash('Your password has been reset successfully. Please login.', 'success')
        return redirect('/login')

    return render_template('reset_password.html', token=token)