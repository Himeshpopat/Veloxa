from flask import Blueprint, render_template, request, session, redirect, flash, abort, send_file, g
from sqlalchemy import func, case
import re

from models import db, Customer, Product, Cart, Order
from routes.helpers import require_customer, products_by_id, escape_like
from utils.invoice_generator import generate_invoice

PRODUCTS_PER_PAGE = 12

customer_bp = Blueprint('customer', __name__)


@customer_bp.route('/dashboard')
@require_customer
def dashboard():
    customer_id = session['customer_id']
    customer = g.current_customer

    order_stats = db.session.query(
        func.count(Order.id).label('total'),
        func.coalesce(func.sum(case((Order.status == 'Pending', 1), else_=0)), 0).label('pending'),
        func.coalesce(func.sum(case((Order.status == 'Delivered', 1), else_=0)), 0).label('delivered'),
    ).filter(Order.customer_id == customer_id).one()

    cart_count = Cart.query.filter_by(customer_id=customer_id).count()

    return render_template(
        'dashboard.html',
        customer=customer,
        total_orders=order_stats.total,
        pending_orders=order_stats.pending,
        delivered_orders=order_stats.delivered,
        cart_count=cart_count,
    )


@customer_bp.route('/products')
def products():
    # Accessible to both logged-in customers and admins (different querysets)
    if 'admin_id' in session:
        admin = db.session.get(
            __import__('models').Admin, session['admin_id']
        )
        if not admin:
            session.pop('admin_id', None)
            return redirect('/admin_login')
        admin_logged_in = True
    elif 'customer_id' in session:
        cust = db.session.get(Customer, session['customer_id'])
        if not cust:
            session.pop('customer_id', None)
            return redirect('/login')
        admin_logged_in = False
    else:
        return redirect('/login')

    order_id = request.args.get('order_id', type=int)
    if order_id is not None and not admin_logged_in:
        order = db.session.get(Order, order_id)
        if not order or order.customer_id != session['customer_id'] or order.status != 'Pending':
            order_id = None
    elif admin_logged_in:
        order_id = None

    search = request.args.get('search', '').strip()[:100]
    page = request.args.get('page', 1, type=int) or 1
    if page < 1:
        page = 1

    escaped_search = escape_like(search)
    if admin_logged_in:
        query = Product.query.filter(Product.name.ilike(f"%{escaped_search}%", escape="\\"))
    else:
        query = Product.query.filter(
            Product.is_active == True,
            Product.name.ilike(f"%{escaped_search}%", escape="\\")
        )

    pagination = query.paginate(page=page, per_page=PRODUCTS_PER_PAGE, error_out=False)
    products = pagination.items

    return render_template(
        'products.html',
        products=products,
        pagination=pagination,
        search=search,
        order_id=order_id,
        admin_logged_in=admin_logged_in
    )


@customer_bp.route('/add_to_cart/<int:product_id>', methods=['POST'])
@require_customer
def add_to_cart(product_id):
    customer_id = session['customer_id']
    product = db.get_or_404(Product, product_id)

    # Only allow active products
    if not product.is_active:
        flash('Product is not available.')
        return redirect('/products')

    cart_item = Cart.query.filter_by(customer_id=customer_id, product_id=product_id).first()

    if cart_item:
        if cart_item.quantity < product.stock:
            cart_item.quantity += 1
            db.session.commit()
            flash('Product added to cart.')
        else:
            flash(f'Only {product.stock} units available in stock.')
    else:
        if product.stock > 0:
            cart_item = Cart(customer_id=customer_id, product_id=product_id, quantity=1)
            db.session.add(cart_item)
            db.session.commit()
            flash('Product added to cart.')
        else:
            flash('Product is out of stock.')

    return redirect('/products')


@customer_bp.route('/cart')
@require_customer
def cart():
    customer_id = session['customer_id']
    cart_items = Cart.query.filter_by(customer_id=customer_id).all()

    products = products_by_id(item.product_id for item in cart_items)

    total = 0
    cart_data = []
    removed_orphan = False

    for item in cart_items:
        product = products.get(item.product_id)
        if not product:
            db.session.delete(item)
            removed_orphan = True
            continue
        total += product.price * item.quantity
        cart_data.append({'product': product, 'quantity': item.quantity})

    if removed_orphan:
        db.session.commit()

    return render_template('cart.html', cart_data=cart_data, total=total)


@customer_bp.route('/remove_from_cart/<int:product_id>', methods=['POST'])
@require_customer
def remove_from_cart(product_id):
    customer_id = session['customer_id']
    cart_item = Cart.query.filter_by(customer_id=customer_id, product_id=product_id).first()

    if not cart_item:
        return redirect('/cart')

    db.session.delete(cart_item)
    db.session.commit()
    return redirect('/cart')


@customer_bp.route('/increase_quantity/<int:product_id>', methods=['POST'])
@require_customer
def increase_quantity(product_id):
    customer_id = session['customer_id']
    product = db.get_or_404(Product, product_id)
    if not product.is_active:
        flash('Product is not available.')
        return redirect('/cart')

    cart_item = Cart.query.filter_by(customer_id=customer_id, product_id=product_id).first()

    if cart_item and product.stock > cart_item.quantity:
        cart_item.quantity += 1
    elif cart_item:
        flash(f'Only {product.stock} units available in stock.')

    db.session.commit()
    return redirect('/cart')


@customer_bp.route('/decrease_quantity/<int:product_id>', methods=['POST'])
@require_customer
def decrease_quantity(product_id):
    customer_id = session['customer_id']
    cart_item = Cart.query.filter_by(customer_id=customer_id, product_id=product_id).first()

    if not cart_item:
        return redirect('/cart')

    if cart_item.quantity > 1:
        cart_item.quantity -= 1
    else:
        db.session.delete(cart_item)

    db.session.commit()
    return redirect('/cart')


@customer_bp.route('/profile', methods=['GET', 'POST'])
@require_customer
def profile():
    customer = g.current_customer

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        shop_name = request.form.get('shop_name', '').strip()
        mobile = request.form.get('mobile', '').strip()
        city = request.form.get('city', '').strip()
        address = request.form.get('address', '').strip()

        form_data = {
            'name': name,
            'shop_name': shop_name,
            'mobile': mobile,
            'city': city,
            'address': address,
        }

        if not all([name, shop_name, mobile, city, address]):
            flash('All fields are required.')
            return render_template('profile.html', customer=customer, form_data=form_data)

        if len(name) > 100 or len(shop_name) > 150 or len(city) > 100 or len(address) > 1000:
            flash('One or more fields exceed the maximum allowed length.')
            return render_template('profile.html', customer=customer, form_data=form_data)

        if not re.match(r'^\d{7,15}$', mobile):
            flash('Invalid mobile number.')
            return render_template('profile.html', customer=customer, form_data=form_data)

        customer.name = name
        customer.shop_name = shop_name
        customer.mobile = mobile
        customer.city = city
        customer.address = address

        db.session.commit()
        flash('Profile Updated Successfully')
        return redirect('/profile')

    return render_template('profile.html', customer=customer)


@customer_bp.route("/download_invoice/<int:order_id>")
@require_customer
def download_invoice(order_id):
    order = db.get_or_404(Order, order_id)

    if order.customer_id != session["customer_id"]:
        abort(403)

    if order.status not in ('Confirmed', 'Delivered'):
        abort(403)

    pdf = generate_invoice(order)

    return send_file(
        pdf,
        as_attachment=True,
        download_name=f"Invoice_LG-{order.id:06d}.pdf",
        mimetype="application/pdf",
    )