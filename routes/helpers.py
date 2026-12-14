import os
import math
import logging
from functools import wraps
from flask import session, redirect, abort, g

from models import db, Product, Customer, Admin

logger = logging.getLogger(__name__)

# File uploads
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
UPLOAD_FOLDER = os.path.join('static', 'product_images')


def allowed_file(filename: str) -> bool:
    return (
        '.' in filename
        and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS
    )


def is_valid_image_stream(file_storage) -> bool:
    """Verify uploaded file header matches PNG, JPEG, GIF, or WEBP magic bytes."""
    stream = getattr(file_storage, 'stream', file_storage)
    try:
        pos = stream.tell()
    except Exception:
        pos = 0
    header = stream.read(16)
    try:
        stream.seek(pos)
    except Exception:
        pass
    if not header or len(header) < 8:
        return False
    if header.startswith(b'\x89PNG\r\n\x1a\n'):
        return True
    if header.startswith(b'\xff\xd8\xff'):
        return True
    if header.startswith((b'GIF87a', b'GIF89a')):
        return True
    if len(header) >= 12 and header[:4] == b'RIFF' and header[8:12] == b'WEBP':
        return True
    return False


def escape_like(term: str) -> str:
    """Escape SQL LIKE/ILIKE wildcard characters (%, _, \\)."""
    return term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def safe_positive_float(value: str, field: str) -> float:
    """Parse a string to a finite non-negative float; abort(400) on failure."""
    try:
        v = float(value)
        if not math.isfinite(v) or v < 0:
            raise ValueError
        return v
    except (ValueError, TypeError):
        logger.warning("Invalid value for field '%s': %s", field, value)
        abort(400)


def safe_positive_int(value: str, field: str) -> int:
    """Parse a string to a non-negative int; abort(400) on failure."""
    try:
        v = int(value)
        if v < 0:
            raise ValueError
        return v
    except (ValueError, TypeError):
        logger.warning("Invalid value for field '%s': %s", field, value)
        abort(400)


def products_by_id(product_ids):
    """Batch-fetch products for a list of ids in a single query.

    Returns a dict of {product_id: Product}, avoiding the N+1 pattern of
    calling Product.query.get() once per row in a loop.
    """
    ids = {pid for pid in product_ids if pid is not None}
    if not ids:
        return {}
    products = Product.query.filter(Product.id.in_(ids)).all()
    return {p.id: p for p in products}


def customers_by_id(customer_ids):
    """Batch-fetch customers for a list of ids in a single query."""
    ids = {cid for cid in customer_ids if cid is not None}
    if not ids:
        return {}
    customers = Customer.query.filter(Customer.id.in_(ids)).all()
    return {c.id: c for c in customers}


def require_customer(f):
    """Route decorator: redirect to /login if no valid customer is logged in."""
    @wraps(f)
    def decorated(*args, **kwargs):
        customer_id = session.get('customer_id')
        if not customer_id:
            return redirect('/login')
        customer = db.session.get(Customer, customer_id)
        if not customer:
            session.pop('customer_id', None)
            return redirect('/login')
        g.current_customer = customer
        return f(*args, **kwargs)
    return decorated


def require_admin(f):
    """Route decorator: redirect to /admin_login if no valid admin is logged in."""
    @wraps(f)
    def decorated(*args, **kwargs):
        admin_id = session.get('admin_id')
        if not admin_id:
            return redirect('/admin_login')
        admin = db.session.get(Admin, admin_id)
        if not admin:
            session.pop('admin_id', None)
            return redirect('/admin_login')
        g.current_admin = admin
        return f(*args, **kwargs)
    return decorated