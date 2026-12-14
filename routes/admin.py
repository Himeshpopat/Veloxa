from flask import Blueprint, render_template, request, redirect, flash, send_file
import cloudinary.uploader
import cloudinary.api
from models import db, Product, Order, OrderItem
from routes.helpers import (
    require_admin,
    allowed_file,
    is_valid_image_stream,
    safe_positive_float,
    safe_positive_int,
    UPLOAD_FOLDER,
    logger,
    products_by_id,
    customers_by_id,
)
from utils.invoice_generator import generate_invoice

ORDERS_PER_PAGE = 20

admin_bp = Blueprint('admin', __name__)


@admin_bp.route('/admin_dashboard')
@require_admin
def admin_dashboard():
    return render_template('admin_dashboard.html')


@admin_bp.route('/admin_orders')
@require_admin
def admin_orders():
    page = request.args.get('page', 1, type=int) or 1
    if page < 1:
        page = 1
    status_filter = request.args.get('status', '').strip()
    allowed_statuses = {'Pending', 'Confirmed', 'Delivered', 'Cancelled'}
    query = Order.query
    if status_filter in allowed_statuses:
        query = query.filter(Order.status == status_filter)
    else:
        status_filter = ''

    pagination = query.order_by(Order.id.desc()).paginate(
        page=page, per_page=ORDERS_PER_PAGE, error_out=False
    )
    orders = pagination.items
    customers = customers_by_id(order.customer_id for order in orders)
    return render_template(
        'admin_orders.html',
        orders=orders,
        pagination=pagination,
        customers=customers,
        status_filter=status_filter,
    )


@admin_bp.route('/add_product', methods=['GET', 'POST'])
@require_admin
def add_product():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        raw_mrp = request.form.get('mrp', '')
        raw_price = request.form.get('price', '')
        raw_stock = request.form.get('stock', '')
        form_data = {
            'name': name,
            'mrp': raw_mrp,
            'price': raw_price,
            'stock': raw_stock,
        }

        if not name:
            flash('Product name is required.')
            return render_template('add_product.html', form_data=form_data)

        if len(name) > 100:
            flash('Product name must be 100 characters or fewer.')
            return render_template('add_product.html', form_data=form_data)

        image = request.files.get('image')
        if not image or image.filename == '':
            flash('Please select an image.')
            return render_template('add_product.html', form_data=form_data)

        if not allowed_file(image.filename) or not is_valid_image_stream(image):
            flash('Invalid file type. Allowed: png, jpg, jpeg, gif, webp.')
            return render_template('add_product.html', form_data=form_data)

        mrp = safe_positive_float(raw_mrp, 'mrp')
        price = safe_positive_float(raw_price, 'price')
        stock = safe_positive_int(raw_stock, 'stock')

        try:
            result = cloudinary.uploader.upload(
                image,
                folder="veloxa_products"
            )
            image_url = result["secure_url"]
        except Exception as e:
            logger.exception("Cloudinary upload failed in add_product: %s", e)
            flash('Image upload failed. Please try again.', 'danger')
            return render_template('add_product.html', form_data=form_data)

        product = Product(
            name=name,
            image=image_url,
            mrp=mrp,
            price=price,
            stock=stock
        )
        db.session.add(product)
        db.session.commit()

        logger.info("Admin added product id=%s", product.id)

        flash("Product added successfully.", "success")
        return redirect('/products')

    return render_template('add_product.html', form_data={})


@admin_bp.route('/edit_product/<int:product_id>', methods=['GET', 'POST'])
@require_admin
def edit_product(product_id):
    product = db.get_or_404(Product, product_id)

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        raw_mrp = request.form.get('mrp', '')
        raw_price = request.form.get('price', '')
        raw_stock = request.form.get('stock', '')
        form_data = {
            'name': name,
            'mrp': raw_mrp,
            'price': raw_price,
            'stock': raw_stock,
        }

        if not name:
            flash('Product name is required.')
            return render_template('add_product.html', product=product, form_data=form_data)

        if len(name) > 100:
            flash('Product name must be 100 characters or fewer.')
            return render_template('add_product.html', product=product, form_data=form_data)

        mrp = safe_positive_float(raw_mrp, 'mrp')
        price = safe_positive_float(raw_price, 'price')
        stock = safe_positive_int(raw_stock, 'stock')

        image = request.files.get('image')
        if image and image.filename != '':
            if not allowed_file(image.filename) or not is_valid_image_stream(image):
                flash('Invalid file type. Allowed: png, jpg, jpeg, gif, webp.')
                return render_template('add_product.html', product=product, form_data=form_data)

            try:
                result = cloudinary.uploader.upload(
                    image,
                    folder="veloxa_products"
                )
                product.image = result["secure_url"]
            except Exception as e:
                logger.exception("Cloudinary upload failed in edit_product: %s", e)
                flash('Image upload failed. Please try again.', 'danger')
                return render_template('add_product.html', product=product, form_data=form_data)

        product.name = name
        product.mrp = mrp
        product.price = price
        product.stock = stock

        db.session.commit()
        logger.info("Admin updated product id=%s", product_id)
        flash("Product updated successfully.", "success")
        return redirect('/products')

    return render_template('add_product.html', product=product, form_data={})


@admin_bp.route('/delete_product/<int:product_id>', methods=['POST'])
@require_admin
def delete_product(product_id):
    product = db.get_or_404(Product, product_id)
    product.is_active = False
    db.session.commit()
    logger.info("Admin soft-deleted product id=%s", product_id)
    return redirect('/products')


@admin_bp.route('/restore_product/<int:product_id>', methods=['POST'])
@require_admin
def restore_product(product_id):
    product = db.get_or_404(Product, product_id)
    product.is_active = True
    db.session.commit()
    logger.info("Admin restored product id=%s", product_id)
    return redirect('/products')


@admin_bp.route('/confirm_order/<int:order_id>', methods=['POST'])
@require_admin
def confirm_order(order_id):
    order = db.get_or_404(Order, order_id)

    if order.status != 'Pending':
        return redirect('/admin_orders')

    order_items = OrderItem.query.filter_by(order_id=order.id).all()
    if not order_items:
        flash('Cannot confirm an empty order.', 'warning')
        return redirect('/admin_orders')

    # Atomically claim the Pending -> Confirmed transition
    claimed = db.session.query(Order).filter(
        Order.id == order_id,
        Order.status == 'Pending',
    ).update({'status': 'Confirmed'}, synchronize_session=False)
    if not claimed:
        db.session.rollback()
        return redirect('/admin_orders')

    # Aggregate quantities per product_id in deterministic order to avoid deadlocks
    qty_by_product = {}
    for item in order_items:
        qty_by_product[item.product_id] = qty_by_product.get(item.product_id, 0) + (item.quantity or 0)

    products = products_by_id(qty_by_product.keys())
    for product_id in sorted(qty_by_product):
        qty = qty_by_product[product_id]
        product = products.get(product_id)
        if not product or qty <= 0:
            db.session.rollback()
            flash(f'Insufficient stock for {product.name if product else "a product"}.', 'danger')
            return redirect('/admin_orders')

        updated = db.session.query(Product).filter(
            Product.id == product_id,
            Product.stock >= qty,
        ).update({Product.stock: Product.stock - qty}, synchronize_session=False)
        if not updated:
            db.session.rollback()
            flash(f'Insufficient stock for {product.name}.', 'danger')
            return redirect('/admin_orders')

    db.session.commit()
    logger.info("Admin confirmed order %s", order_id)
    flash(f'Order #{order_id} confirmed.', 'success')
    return redirect('/admin_orders')


@admin_bp.route('/cancel_order/<int:order_id>', methods=['POST'])
@require_admin
def cancel_order(order_id):
    db.get_or_404(Order, order_id)

    updated = db.session.query(Order).filter(
        Order.id == order_id,
        Order.status == 'Pending',
    ).update({'status': 'Cancelled'}, synchronize_session=False)
    if updated:
        db.session.commit()
        logger.info("Admin cancelled order %s", order_id)
    else:
        db.session.rollback()

    return redirect('/admin_orders')


@admin_bp.route('/deliver_order/<int:order_id>', methods=['POST'])
@require_admin
def deliver_order(order_id):
    db.get_or_404(Order, order_id)

    updated = db.session.query(Order).filter(
        Order.id == order_id,
        Order.status == 'Confirmed',
    ).update({'status': 'Delivered'}, synchronize_session=False)
    if updated:
        db.session.commit()
        logger.info("Admin marked order %s as delivered", order_id)
    else:
        db.session.rollback()

    return redirect('/admin_orders')


@admin_bp.route("/admin/download_invoice/<int:order_id>")
@require_admin
def admin_download_invoice(order_id):
    order = db.get_or_404(Order, order_id)

    pdf = generate_invoice(order)

    return send_file(
        pdf,
        as_attachment=True,
        download_name=f"Invoice-{order.id:06d}.pdf",
        mimetype="application/pdf",
    )