# =============================================================================
# backend/features/catalog/vendor_routes.py
# =============================================================================
# Vendors: dropdown list (can filter to commissary vendors) and the
# Admin → Vendors page (add, edit, turn on / off).
#
# Vendors are never deleted: vendor items, purchase orders and inventory counts
# point at them. Turning a vendor off hides it from every dropdown.
#
# Endpoints in this file:
#   GET   /api/vendors       list_vendors     (?is_commissary=true|false, ?include_inactive=true)
#   POST  /api/vendors       create_vendor
#   PUT   /api/vendors/<id>  update_vendor
# =============================================================================

from flask import Blueprint, jsonify, request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
import logging

from core.auth import (
    admin_required,
)
from core.database import get_engine

logger = logging.getLogger(__name__)

bp = Blueprint('vendor_routes', __name__, url_prefix='/api')

# Usage counts. How ordering picks a vendor item for a store + product: the
# store's own assignment (location_vendor_items) if it has one, else the
# product's active vendor item (the default). So:
#   ordered_product_count  active products that at least one location has assigned to one of this
#                          vendor's items (the product page assignments that order sheets follow)
#   location_count         locations with at least one of this vendor's items assigned
#   in_use_item_count      this vendor's items assigned to at least one location
#   default_item_count     active items linked to a product (used where a store has no assignment)
#   item_count             every item, any status
VENDOR_COLUMNS = """
    v.id, v.name, v.external_id, v.central_id, v.active, v.is_commissary, v.notes,
    (SELECT COUNT(*) FROM vendor_items vi WHERE vi.vendor_id = v.id)              AS item_count,
    (SELECT COUNT(DISTINCT lvi.vendor_item_id)
       FROM location_vendor_items lvi JOIN vendor_items vi ON vi.id = lvi.vendor_item_id
      WHERE vi.vendor_id = v.id)                                                  AS in_use_item_count,
    (SELECT COUNT(DISTINCT lvi.location_id)
       FROM location_vendor_items lvi JOIN vendor_items vi ON vi.id = lvi.vendor_item_id
      WHERE vi.vendor_id = v.id)                                                  AS location_count,
    (SELECT COUNT(*) FROM vendor_items vi
      WHERE vi.vendor_id = v.id AND vi.active = TRUE AND vi.product_id IS NOT NULL) AS default_item_count,
    (SELECT COUNT(DISTINCT lvi.product_id)
       FROM location_vendor_items lvi
       JOIN vendor_items vi ON vi.id = lvi.vendor_item_id
       JOIN products p      ON p.id  = lvi.product_id AND p.active = TRUE
      WHERE vi.vendor_id = v.id)                                                  AS ordered_product_count
"""


def _clean(value):
    """Blank strings become NULL (external_id / central_id are unique)."""
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _fetch_vendor(conn, vendor_id):
    row = conn.execute(text(f"""
        SELECT {VENDOR_COLUMNS}
        FROM vendors v
        WHERE v.id = :id
    """), {'id': vendor_id}).mappings().fetchone()
    return dict(row) if row else None


def _unique_error(e):
    msg = str(getattr(e, 'orig', e))
    if 'vendors_name_key' in msg:
        return 'A vendor with that name already exists.'
    if 'vendors_external_id_key' in msg:
        return 'Another vendor already has that external ID.'
    if 'vendors_central_id_key' in msg:
        return 'Another vendor already has that central ID.'
    return 'That vendor clashes with an existing one.'


# =============================================================================
# Vendors
# =============================================================================

@bp.route('/vendors', methods=['GET'])
@admin_required
def list_vendors():
    """List vendors with usage counts (active vendors only unless include_inactive=true)."""
    is_commissary    = request.args.get('is_commissary')
    include_inactive = request.args.get('include_inactive') == 'true'

    filters = []
    if not include_inactive:
        filters.append('v.active = TRUE')
    if is_commissary == 'true':
        filters.append('v.is_commissary = TRUE')
    elif is_commissary == 'false':
        filters.append('v.is_commissary = FALSE')
    where = ('WHERE ' + ' AND '.join(filters)) if filters else ''

    with get_engine().connect() as conn:
        rows = conn.execute(text(f"""
            SELECT {VENDOR_COLUMNS}
            FROM vendors v
            {where}
            ORDER BY v.name
        """)).mappings().all()
    return jsonify([dict(r) for r in rows])


@bp.route('/vendors', methods=['POST'])
@admin_required
def create_vendor():
    data = request.get_json(force=True) or {}
    name = _clean(data.get('name'))
    if not name:
        return jsonify({'error': 'Name is required'}), 400
    try:
        with get_engine().begin() as conn:
            new_id = conn.execute(text("""
                INSERT INTO vendors (name, external_id, central_id, is_commissary, notes, active)
                VALUES (:name, :external_id, :central_id, :is_commissary, :notes, TRUE)
                RETURNING id
            """), {
                'name':          name,
                'external_id':   _clean(data.get('external_id')),
                'central_id':    _clean(data.get('central_id')),
                'is_commissary': bool(data.get('is_commissary')),
                'notes':         _clean(data.get('notes')),
            }).scalar()
            vendor = _fetch_vendor(conn, new_id)
        return jsonify(vendor), 201
    except IntegrityError as e:
        return jsonify({'error': _unique_error(e)}), 409
    except Exception as e:
        logger.error(f'create_vendor: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/vendors/<int:vendor_id>', methods=['PUT'])
@admin_required
def update_vendor(vendor_id):
    """Update any of: name, external_id, central_id, is_commissary, notes, active."""
    data = request.get_json(force=True) or {}

    sets, params = [], {'id': vendor_id}
    if 'name' in data:
        name = _clean(data.get('name'))
        if not name:
            return jsonify({'error': 'Name is required'}), 400
        sets.append('name = :name')
        params['name'] = name
    for col in ('external_id', 'central_id', 'notes'):
        if col in data:
            sets.append(f'{col} = :{col}')
            params[col] = _clean(data.get(col))
    for col in ('is_commissary', 'active'):
        if col in data:
            sets.append(f'{col} = :{col}')
            params[col] = bool(data.get(col))
    if not sets:
        return jsonify({'error': 'Nothing to update'}), 400

    try:
        with get_engine().begin() as conn:
            result = conn.execute(text(f"""
                UPDATE vendors SET {', '.join(sets)}, updated_at = now()
                WHERE id = :id
            """), params)
            if result.rowcount == 0:
                return jsonify({'error': 'Vendor not found'}), 404
            vendor = _fetch_vendor(conn, vendor_id)
        return jsonify(vendor)
    except IntegrityError as e:
        return jsonify({'error': _unique_error(e)}), 409
    except Exception as e:
        logger.error(f'update_vendor: {e}')
        return jsonify({'error': str(e)}), 500
