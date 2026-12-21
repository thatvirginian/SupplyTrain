# =============================================================================
# backend/features/catalog/unit_and_category_routes.py
# =============================================================================
# Global units of measure and product categories: dropdown data, and the
# Admin → Units and Admin → Categories pages.
#
# Endpoints in this file:
#   GET   /api/units            list_units        (?include_inactive=true adds inactive + usage counts)
#   POST  /api/units            create_unit
#   PUT   /api/units/<id>       update_unit
#   GET   /api/categories       list_categories   (?include_inactive=true)
#   POST  /api/categories       create_category
#   PUT   /api/categories/<id>  update_category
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

bp = Blueprint('unit_and_category_routes', __name__, url_prefix='/api')


# =============================================================================
# Units (dropdowns everywhere; Admin → Units page)
# =============================================================================
# Only GLOBAL units are managed here. Product-specific units are made on the
# product page (POST /api/products/<id>/units).
#
# Units are never deleted (products, vendor items, conversions and old orders
# point at them). Turning one off hides it from dropdowns and from the transfer /
# unscheduled order unit pickers; conversion math ignores the flag. A unit that
# is still the base unit of an active product cannot be turned off.

UNIT_TYPES = ('weight', 'volume', 'count', 'order')

UNIT_COLUMNS = """
    u.id, u.name, u.display, u.abbreviation, u.unit_type, u.active,
    (SELECT COUNT(*) FROM products p WHERE p.base_unit_id = u.id)                      AS base_product_count,
    (SELECT COUNT(*) FROM products p WHERE p.base_unit_id = u.id AND p.active = TRUE)  AS active_base_product_count,
    (SELECT COUNT(*) FROM products p WHERE p.inventory_unit_id = u.id)                 AS inventory_product_count,
    (SELECT COUNT(*) FROM vendor_items vi WHERE vi.order_unit_id = u.id)               AS vendor_item_count,
    (SELECT COUNT(*) FROM unit_conversions uc
      WHERE uc.from_unit_id = u.id OR uc.to_unit_id = u.id)                            AS conversion_count
"""


def _fetch_unit(conn, unit_id):
    row = conn.execute(text(f"""
        SELECT {UNIT_COLUMNS} FROM units u WHERE u.id = :id AND u.is_global = TRUE
    """), {'id': unit_id}).mappings().fetchone()
    return dict(row) if row else None


def _global_name_taken(conn, name, exclude_id=None):
    """units_name_product_unique does not catch duplicate global names (product_id is NULL)."""
    return conn.execute(text("""
        SELECT 1 FROM units
        WHERE is_global = TRUE AND lower(name) = lower(:name)
          AND (CAST(:exclude_id AS integer) IS NULL OR id <> :exclude_id)
    """), {'name': name, 'exclude_id': exclude_id}).fetchone() is not None


@bp.route('/units', methods=['GET'])
@admin_required
def list_units():
    """Global units for dropdowns (active only). include_inactive=true adds the
    inactive ones plus usage counts, for Admin → Units."""
    if request.args.get('include_inactive') != 'true':
        with get_engine().connect() as conn:
            rows = conn.execute(text("""
                SELECT id, name, display, abbreviation, unit_type
                FROM units
                WHERE is_global = TRUE AND active = TRUE
                ORDER BY unit_type, name
            """)).mappings().all()
        return jsonify([dict(r) for r in rows])

    with get_engine().connect() as conn:
        rows = conn.execute(text(f"""
            SELECT {UNIT_COLUMNS}
            FROM units u
            WHERE u.is_global = TRUE
            ORDER BY u.unit_type, u.name
        """)).mappings().all()
    return jsonify([dict(r) for r in rows])


@bp.route('/units', methods=['POST'])
@admin_required
def create_unit():
    data = request.get_json(force=True) or {}
    name      = _clean(data.get('name'))
    display   = _clean(data.get('display'))
    abbr      = _clean(data.get('abbreviation'))
    unit_type = _clean(data.get('unit_type'))
    if abbr and len(abbr) > 4:
        return jsonify({'error': 'The abbreviation can be at most 4 characters'}), 400
    if not name:
        return jsonify({'error': 'Name is required'}), 400
    if len(name) > 32:
        return jsonify({'error': 'Name can be at most 32 characters'}), 400
    if display and len(display) > 64:
        return jsonify({'error': 'Display name can be at most 64 characters'}), 400
    if unit_type not in UNIT_TYPES:
        return jsonify({'error': f'Type must be one of: {", ".join(UNIT_TYPES)}'}), 400
    try:
        with get_engine().begin() as conn:
            if _global_name_taken(conn, name):
                return jsonify({'error': 'A unit with that name already exists (it may be turned off).'}), 409
            new_id = conn.execute(text("""
                INSERT INTO units (name, display, abbreviation, unit_type, is_global, product_id, active)
                VALUES (:name, :display, :abbr, :unit_type, TRUE, NULL, TRUE)
                RETURNING id
            """), {'name': name, 'display': display, 'abbr': abbr, 'unit_type': unit_type}).scalar()
            unit = _fetch_unit(conn, new_id)
        return jsonify(unit), 201
    except IntegrityError:
        return jsonify({'error': 'A unit with that name already exists.'}), 409
    except Exception as e:
        logger.error(f'create_unit: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/units/<int:unit_id>', methods=['PUT'])
@admin_required
def update_unit(unit_id):
    """Update any of: name, display, abbreviation (≤ 4, printouts), unit_type, active (global units only)."""
    data = request.get_json(force=True) or {}

    sets, params = [], {'id': unit_id}
    if 'name' in data:
        name = _clean(data.get('name'))
        if not name:
            return jsonify({'error': 'Name is required'}), 400
        if len(name) > 32:
            return jsonify({'error': 'Name can be at most 32 characters'}), 400
        sets.append('name = :name')
        params['name'] = name
    if 'display' in data:
        display = _clean(data.get('display'))
        if display and len(display) > 64:
            return jsonify({'error': 'Display name can be at most 64 characters'}), 400
        sets.append('display = :display')
        params['display'] = display
    if 'abbreviation' in data:
        abbr = _clean(data.get('abbreviation'))
        if abbr and len(abbr) > 4:
            return jsonify({'error': 'The abbreviation can be at most 4 characters'}), 400
        sets.append('abbreviation = :abbr')
        params['abbr'] = abbr
    if 'unit_type' in data:
        if data.get('unit_type') not in UNIT_TYPES:
            return jsonify({'error': f'Type must be one of: {", ".join(UNIT_TYPES)}'}), 400
        sets.append('unit_type = :unit_type')
        params['unit_type'] = data['unit_type']
    if 'active' in data:
        sets.append('active = :active')
        params['active'] = bool(data.get('active'))
    if not sets:
        return jsonify({'error': 'Nothing to update'}), 400

    try:
        with get_engine().begin() as conn:
            unit = _fetch_unit(conn, unit_id)
            if not unit:
                return jsonify({'error': 'Unit not found'}), 404
            if 'name' in params and _global_name_taken(conn, params['name'], unit_id):
                return jsonify({'error': 'A unit with that name already exists (it may be turned off).'}), 409
            if params.get('active') is False and unit['active'] and unit['active_base_product_count'] > 0:
                n = unit['active_base_product_count']
                return jsonify({'error': f'{n} active product{"" if n == 1 else "s"} use {unit["name"]} as '
                                         f'their base unit. Change their base unit first.'}), 409
            conn.execute(text(f"UPDATE units SET {', '.join(sets)} WHERE id = :id"), params)
            unit = _fetch_unit(conn, unit_id)
        return jsonify(unit)
    except IntegrityError:
        return jsonify({'error': 'A unit with that name already exists.'}), 409
    except Exception as e:
        logger.error(f'update_unit: {e}')
        return jsonify({'error': str(e)}), 500


# =============================================================================
# Categories (Admin → Categories page; dropdowns everywhere)
# =============================================================================
# Categories are never deleted (products point at them). Turning one off hides it
# from dropdowns; products keep it until someone picks another.

CATEGORY_COLUMNS = """
    c.id, c.name, c.description, c.sort_order, c.active,
    COUNT(p.id)                                  AS product_count,
    COUNT(p.id) FILTER (WHERE p.active = TRUE)   AS active_product_count
"""


def _fetch_category(conn, category_id):
    row = conn.execute(text(f"""
        SELECT {CATEGORY_COLUMNS}
        FROM product_categories c
        LEFT JOIN products p ON p.category_id = c.id
        WHERE c.id = :id
        GROUP BY c.id
    """), {'id': category_id}).mappings().fetchone()
    return dict(row) if row else None


def _clean(value):
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _sort_order(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        raise ValueError('Sort order must be a whole number')


@bp.route('/categories', methods=['GET'])
@admin_required
def list_categories():
    """Active categories (all of them with include_inactive=true), with product counts."""
    include_inactive = request.args.get('include_inactive') == 'true'
    where = '' if include_inactive else 'WHERE c.active = TRUE'
    with get_engine().connect() as conn:
        rows = conn.execute(text(f"""
            SELECT {CATEGORY_COLUMNS}
            FROM product_categories c
            LEFT JOIN products p ON p.category_id = c.id
            {where}
            GROUP BY c.id
            ORDER BY c.sort_order, c.name
        """)).mappings().all()
    return jsonify([dict(r) for r in rows])


@bp.route('/categories', methods=['POST'])
@admin_required
def create_category():
    data = request.get_json(force=True) or {}
    name = _clean(data.get('name'))
    if not name:
        return jsonify({'error': 'Name is required'}), 400
    try:
        sort_order = _sort_order(data.get('sort_order'))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    try:
        with get_engine().begin() as conn:
            existing = conn.execute(text(
                "SELECT active FROM product_categories WHERE lower(name) = lower(:name)"
            ), {'name': name}).fetchone()
            if existing:
                msg = ('A category with that name already exists.' if existing.active else
                       'That category exists but is turned off. Show inactive and turn it back on.')
                return jsonify({'error': msg}), 409
            new_id = conn.execute(text("""
                INSERT INTO product_categories (name, description, sort_order)
                VALUES (:name, :description, :sort_order)
                RETURNING id
            """), {
                'name':        name,
                'description': _clean(data.get('description')),
                'sort_order':  sort_order,
            }).scalar()
            category = _fetch_category(conn, new_id)
        return jsonify(category), 201
    except IntegrityError:
        return jsonify({'error': 'A category with that name already exists.'}), 409
    except Exception as e:
        logger.error(f'create_category: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/categories/<int:category_id>', methods=['PUT'])
@admin_required
def update_category(category_id):
    """Update any of: name, description, sort_order, active."""
    data = request.get_json(force=True) or {}

    sets, params = [], {'id': category_id}
    if 'name' in data:
        name = _clean(data.get('name'))
        if not name:
            return jsonify({'error': 'Name is required'}), 400
        sets.append('name = :name')
        params['name'] = name
    if 'description' in data:
        sets.append('description = :description')
        params['description'] = _clean(data.get('description'))
    if 'sort_order' in data:
        try:
            params['sort_order'] = _sort_order(data.get('sort_order'))
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        sets.append('sort_order = :sort_order')
    if 'active' in data:
        sets.append('active = :active')
        params['active'] = bool(data.get('active'))
    if not sets:
        return jsonify({'error': 'Nothing to update'}), 400

    try:
        with get_engine().begin() as conn:
            result = conn.execute(text(
                f"UPDATE product_categories SET {', '.join(sets)} WHERE id = :id"
            ), params)
            if result.rowcount == 0:
                return jsonify({'error': 'Category not found'}), 404
            category = _fetch_category(conn, category_id)
        return jsonify(category)
    except IntegrityError:
        return jsonify({'error': 'A category with that name already exists.'}), 409
    except Exception as e:
        logger.error(f'update_category: {e}')
        return jsonify({'error': str(e)}), 500
