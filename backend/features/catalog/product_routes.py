# =============================================================================
# backend/features/catalog/product_routes.py
# =============================================================================
# Products (admin): the product catalog. List/search, detail, create, update.
#
# Endpoints in this file:
#   GET   /api/products                   list_products
#   GET   /api/products/<int:product_id>  get_product
#   POST  /api/products                   create_product
#   PUT   /api/products/<int:product_id>  update_product
# =============================================================================

from flask import Blueprint, jsonify, request
from sqlalchemy import text
import logging

from core.auth import (
    admin_required,
)
from core.database import get_engine
from core.units import load_base_units, load_conversion_map, base_factor

logger = logging.getLogger(__name__)

bp = Blueprint('product_routes', __name__, url_prefix='/api')


# =============================================================================
# Products — list
# =============================================================================

@bp.route('/products', methods=['GET'])
@admin_required
def list_products():
    """
    List products with optional filters.
    Query params:
        category_id  — filter by category
        product_type — filter by type
        active       — true | false (default: true)
        search       — name search
        has_vendor   — true = has vendor items, false = no vendor items
        ordered_from — vendor id: a location has the product assigned to one of that vendor's items
        page         — page number (default: 1)
        per_page     — results per page (default: 50)
    """
    category_id  = request.args.get('category_id', type=int)
    product_type = request.args.get('product_type')
    active       = request.args.get('active', 'true').lower() != 'false'
    search       = request.args.get('search', '').strip()
    has_vendor   = request.args.get('has_vendor')
    vendor_id    = request.args.get('vendor_id', type=int)
    ordered_from = request.args.get('ordered_from', type=int)  # vendor id (location assignments)
    location_id  = request.args.get('location_id')
    page         = request.args.get('page', 1, type=int)
    per_page     = request.args.get('per_page', 50, type=int)
    offset       = (page - 1) * per_page

    filters = ['p.active = :active']
    params  = {'active': active, 'limit': per_page, 'offset': offset}

    if category_id:
        filters.append('p.category_id = :category_id')
        params['category_id'] = category_id

    if product_type:
        filters.append('p.product_type = :product_type')
        params['product_type'] = product_type

    if search:
        filters.append('p.name ILIKE :search')
        params['search'] = f'%{search}%'

    if has_vendor == 'true':
        filters.append('EXISTS (SELECT 1 FROM vendor_items vi WHERE vi.product_id = p.id)')
    elif has_vendor == 'false':
        filters.append('NOT EXISTS (SELECT 1 FROM vendor_items vi WHERE vi.product_id = p.id)')

    if vendor_id and location_id:
        # Filter by resolved vendor — location-specific first, then global active
        filters.append("""
            EXISTS (
                SELECT 1 FROM vendor_items vi
                LEFT JOIN location_vendor_items lvi
                    ON lvi.product_id   = p.id
                    AND lvi.location_id = :location_id
                LEFT JOIN vendor_items lvi_vi ON lvi.vendor_item_id = lvi_vi.id
                WHERE vi.product_id = p.id
                AND COALESCE(lvi_vi.vendor_id, vi.vendor_id) = :vendor_id
                AND (lvi.vendor_item_id IS NOT NULL OR vi.active = TRUE)
            )
        """)
        params['vendor_id']   = vendor_id
        params['location_id'] = location_id
    elif vendor_id:
        # No location — just filter by global active vendor item
        filters.append("""
            EXISTS (
                SELECT 1 FROM vendor_items vi
                WHERE vi.product_id = p.id
                AND vi.vendor_id    = :vendor_id
                AND vi.active       = TRUE
            )
        """)
        params['vendor_id'] = vendor_id

    if ordered_from:
        filters.append("""EXISTS (
            SELECT 1 FROM location_vendor_items lvi
            JOIN vendor_items ovi ON ovi.id = lvi.vendor_item_id
            WHERE lvi.product_id = p.id AND ovi.vendor_id = :ordered_from)""")
        params['ordered_from'] = ordered_from

    where = ' AND '.join(filters)

    with get_engine().connect() as conn:
        total = conn.execute(text(f"""
            SELECT COUNT(*) FROM products p WHERE {where}
        """), params).scalar()

        rows = conn.execute(text(f"""
            SELECT
                p.id,
                p.name,
                p.internal_name,
                p.product_type,
                p.active,
                p.retired_date,
                c.id   AS category_id,
                c.name AS category_name,
                u.name AS base_unit,
                u.id   AS base_unit_id,
                (SELECT COUNT(*) FROM vendor_items vi
                 WHERE vi.product_id = p.id)                              AS vendor_item_count,
                (SELECT COUNT(*) FROM vendor_items vi
                 WHERE vi.product_id = p.id AND vi.active = TRUE)         AS active_vendor_count,
                (SELECT COUNT(*) FROM vendor_items vi
                 WHERE vi.product_id = p.id AND vi.vendor_code IS NOT NULL
                 AND vi.active = TRUE)                                     AS has_vendor_code,
                (EXISTS (
                    SELECT 1 FROM recipe_lines rl JOIN recipe_versions rv ON rv.id = rl.version_id
                    WHERE rl.product_id = p.id AND rv.status = 'published'
                      AND (rv.effective_to IS NULL OR rv.effective_to >= CURRENT_DATE)
                 ) OR EXISTS (
                    SELECT 1 FROM toast_map_rule_lines ml JOIN toast_map_rules mr ON mr.id = ml.rule_id
                    WHERE ml.product_id = p.id
                      AND (mr.effective_to IS NULL OR mr.effective_to >= CURRENT_DATE)
                 )) AS used_in_recipe
            FROM products p
            LEFT JOIN product_categories c ON p.category_id = c.id
            LEFT JOIN units u              ON p.base_unit_id = u.id
            WHERE {where}
            ORDER BY c.name NULLS LAST, p.name
            LIMIT :limit OFFSET :offset
        """), params).mappings().all()

    return jsonify({
        'total':    total,
        'page':     page,
        'per_page': per_page,
        'pages':    max(1, (total + per_page - 1) // per_page),
        'products': [dict(r) for r in rows],
    })


# =============================================================================
# Products — single detail
# =============================================================================

@bp.route('/products/<int:product_id>', methods=['GET'])
@admin_required
def get_product(product_id):
    """Full product detail with vendor items, unit conversions, recipe usage."""
    with get_engine().connect() as conn:
        product = conn.execute(text("""
            SELECT
                p.id, p.name, p.internal_name, p.sku,
                p.product_type, p.active, p.retired_date, p.notes,
                p.created_at, p.updated_at,
                p.order_rounding_threshold,
                p.temp_check_max_f,
                p.inventory_unit_id,
                iu.name AS inventory_unit,
                c.id    AS category_id,
                c.name  AS category_name,
                u.id    AS base_unit_id,
                u.name  AS base_unit,
                u.display AS base_unit_display
            FROM products p
            LEFT JOIN product_categories c ON p.category_id = c.id
            LEFT JOIN units u              ON p.base_unit_id = u.id
            LEFT JOIN units iu             ON p.inventory_unit_id = iu.id
            WHERE p.id = :id
        """), {'id': product_id}).mappings().fetchone()

        if not product:
            return jsonify({'error': 'Product not found'}), 404

        vendor_items = conn.execute(text("""
            SELECT
                vi.id, vi.external_id, vi.vendor_code,
                vi.name AS vendor_item_name, vi.packaging,
                vi.order_quantity, vi.price, vi.active,
                vi.retired_date, vi.notes,
                vi.product_id,
                v.id    AS vendor_id,
                v.name  AS vendor_name,
                u.name  AS order_unit,
                u.id    AS order_unit_id
            FROM vendor_items vi
            JOIN vendors v    ON vi.vendor_id     = v.id
            LEFT JOIN units u ON vi.order_unit_id = u.id
            WHERE vi.product_id = :id
            ORDER BY vi.active DESC, v.name
        """), {'id': product_id}).mappings().all()

        unit_convs = conn.execute(text("""
            SELECT
                uc.id, uc.conversion, uc.notes, uc.product_id,
                f.id   AS from_unit_id, f.name AS from_unit,
                t.id   AS to_unit_id,   t.name AS to_unit,
                CASE WHEN uc.product_id IS NULL THEN 'global' ELSE 'product' END AS scope
            FROM unit_conversions uc
            JOIN units f ON uc.from_unit_id = f.id
            JOIN units t ON uc.to_unit_id   = t.id
            WHERE uc.product_id = :id OR uc.product_id IS NULL
            ORDER BY scope DESC, f.name
        """), {'id': product_id}).mappings().all()

        # Current recipe versions that use the product, then mapping rules that use it directly
        # (a Toast item or option: "Oz-M-Chicken" became "1 oz M-CHICKEN" on the option).
        recipes = conn.execute(text("""
            SELECT r.id, r.name AS recipe_name, rl.entered_quantity AS quantity, u.name AS unit,
                   'recipe' AS kind
            FROM recipe_lines rl
            JOIN recipe_versions rv ON rv.id = rl.version_id AND rv.status = 'published'
                 AND rv.effective_from <= CURRENT_DATE
                 AND (rv.effective_to IS NULL OR rv.effective_to >= CURRENT_DATE)
            JOIN recipes r ON r.id = rv.recipe_id
            LEFT JOIN units u ON u.id = rl.entered_unit_id
            WHERE rl.product_id = :id AND r.active = TRUE
            UNION ALL
            SELECT mr.id, COALESCE(e.name, mr.toast_guid::text) AS recipe_name, ml.entered_quantity, u.name,
                   'mapping' AS kind
            FROM toast_map_rule_lines ml
            JOIN toast_map_rules mr ON mr.id = ml.rule_id
                 AND mr.effective_from <= CURRENT_DATE
                 AND (mr.effective_to IS NULL OR mr.effective_to >= CURRENT_DATE)
            LEFT JOIN LATERAL (SELECT name FROM toast_menu_entities te WHERE te.guid = mr.toast_guid
                               ORDER BY te.on_menu DESC LIMIT 1) e ON TRUE
            LEFT JOIN units u ON u.id = ml.entered_unit_id
            WHERE ml.product_id = :id
            ORDER BY kind DESC, recipe_name
        """), {'id': product_id}).mappings().all()

        location_assignments = conn.execute(text("""
            SELECT
                l.store_guid::text  AS location_id,
                l.location_name,
                l.route,
                lvi.id              AS assignment_id,
                lvi.vendor_item_id,
                vi.name             AS vendor_item_name,
                vi.vendor_code,
                vi.active           AS vendor_item_active,
                v.id                AS vendor_id,
                v.name              AS vendor_name,
                lvi.pick_area_id,
                sa.name             AS pick_area_name
            FROM locations l
            LEFT JOIN location_vendor_items lvi
                ON lvi.location_id = l.store_guid::text
                AND lvi.product_id = :id
            LEFT JOIN vendor_items vi ON lvi.vendor_item_id = vi.id
            LEFT JOIN vendors v       ON vi.vendor_id       = v.id
            LEFT JOIN storage_areas sa ON sa.id = lvi.pick_area_id
            ORDER BY l.location_name
        """), {'id': product_id}).mappings().all()

        # Commissary vendors linked to a commissary location: the areas their
        # items can be picked from ({vendor_id: [{id, name, kind}]})
        pick_areas = {}
        for r in conn.execute(text("""
            SELECT v.id AS vendor_id, sa.id, sa.name, sa.kind
            FROM vendors v
            JOIN storage_areas sa ON sa.location_id = v.commissary_location_id AND sa.active
            WHERE v.is_commissary
              AND v.id IN (SELECT vendor_id FROM vendor_items WHERE product_id = :id)
            ORDER BY v.id, (sa.kind = 'main') DESC, sa.sort_order, lower(sa.name)
        """), {'id': product_id}).mappings().all():
            pick_areas.setdefault(r['vendor_id'], []).append(
                {'id': r['id'], 'name': r['name'], 'kind': r['kind']})

    result = dict(product)
    result['vendor_items']          = [dict(v) for v in vendor_items]
    result['unit_conversions']      = [dict(u) for u in unit_convs]
    result['used_in_recipes']       = [dict(r) for r in recipes]
    result['location_assignments']  = [dict(l) for l in location_assignments]
    result['pick_areas']            = {str(k): v for k, v in pick_areas.items()}

    # Units this product can be SHOWN in on inventories: the base unit, plus any
    # unit with a direct conversion to it (product-specific or global).
    options = {product['base_unit_id']: product['base_unit']}
    for uc in unit_convs:
        if uc['to_unit_id'] == product['base_unit_id']:
            options.setdefault(uc['from_unit_id'], uc['from_unit'])
        elif uc['from_unit_id'] == product['base_unit_id']:
            options.setdefault(uc['to_unit_id'], uc['to_unit'])
    result['inventory_unit_options'] = [
        {'unit_id': uid, 'unit_name': name} for uid, name in options.items() if uid is not None
    ]
    return jsonify(result)


# =============================================================================
# Products — create / update
# =============================================================================

@bp.route('/products', methods=['POST'])
@admin_required
def create_product():
    """Create a new product manually — uses products_manual_id_seq for id."""
    data = request.get_json(force=True)
    name = (data.get('name') or '').strip()

    if not name:
        return jsonify({'error': 'Name is required'}), 400
    if not data.get('base_unit_id'):
        return jsonify({'error': 'base_unit_id is required'}), 400

    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                INSERT INTO products (
                    id, name, internal_name, sku, product_type,
                    category_id, base_unit_id, active, notes
                ) VALUES (
                    nextval('products_manual_id_seq'),
                    :name, :internal_name, :sku, :product_type,
                    :category_id, :base_unit_id, TRUE, :notes
                )
                RETURNING id
            """), {
                'name':          name,
                'internal_name': data.get('internal_name'),
                'sku':           data.get('sku'),
                'product_type':  data.get('product_type'),
                'category_id':   data.get('category_id'),
                'base_unit_id':  data.get('base_unit_id'),
                'notes':         data.get('notes'),
            })
            product_id = result.fetchone().id
        return jsonify({'id': product_id}), 201
    except Exception as e:
        logger.error(f'create_product: {e}')
        return jsonify({'error': str(e)}), 500


class InventoryUnitError(Exception):
    """The chosen inventory unit has no conversion to the base unit (rolls the save back)."""


class TempLimitError(Exception):
    """temp_check_max_f out of range."""


@bp.route('/products/<int:product_id>', methods=['PUT'])
@admin_required
def update_product(product_id):
    data = request.get_json(force=True)
    try:
        with get_engine().begin() as conn:
            # Inventory unit (display only). Changed only when the page sends it;
            # empty = the store's vendor order unit. Checked BEFORE anything is
            # written, against the base unit this save leaves the product with.
            inv_unit = None
            if 'inventory_unit_id' in data:
                inv_unit = int(data['inventory_unit_id']) if data.get('inventory_unit_id') else None
                if inv_unit is not None:
                    base_unit = (int(data['base_unit_id']) if data.get('base_unit_id')
                                 else load_base_units(conn, [product_id]).get(product_id))
                    conv = load_conversion_map(conn, [product_id], [inv_unit], [base_unit]) if base_unit else {}
                    if base_factor(conv, inv_unit, base_unit, product_id) is None:
                        raise InventoryUnitError()

            conn.execute(text("""
                UPDATE products SET
                    name                     = COALESCE(:name, name),
                    internal_name            = COALESCE(:internal_name, internal_name),
                    sku                      = COALESCE(:sku, sku),
                    product_type             = :product_type,
                    category_id              = :category_id,
                    base_unit_id             = COALESCE(:base_unit_id, base_unit_id),
                    active                   = COALESCE(:active, active),
                    retired_date             = :retired_date,
                    notes                    = :notes,
                    order_rounding_threshold = COALESCE(:order_rounding_threshold, order_rounding_threshold),
                    updated_at               = NOW()
                WHERE id = :id
            """), {
                'id':                       product_id,
                'name':                     data.get('name'),
                'internal_name':            data.get('internal_name'),
                'sku':                      data.get('sku'),
                'product_type':             data.get('product_type'),
                'category_id':              data.get('category_id'),
                'base_unit_id':             data.get('base_unit_id'),
                'active':                   data.get('active'),
                'retired_date':             data.get('retired_date'),
                'notes':                    data.get('notes'),
                'order_rounding_threshold': data.get('order_rounding_threshold'),
            })

            if 'inventory_unit_id' in data:
                conn.execute(text("""
                    UPDATE products SET inventory_unit_id = :u WHERE id = :id
                """), {'u': inv_unit, 'id': product_id})
            # Temp check at delivery: max °F, empty = none (receiving_plan.md, Dec 21)
            if 'temp_check_max_f' in data:
                raw = data.get('temp_check_max_f')
                t = None if raw in (None, '') else float(raw)
                if t is not None and not -60 <= t <= 100:
                    raise TempLimitError()
                conn.execute(text("""
                    UPDATE products SET temp_check_max_f = :t WHERE id = :id
                """), {'t': t, 'id': product_id})
        return jsonify({'status': 'ok'})
    except InventoryUnitError:
        return jsonify({'error': 'The inventory unit needs a conversion to the product\'s '
                                 'base unit. Add the conversion first. Nothing was saved.'}), 400
    except (TempLimitError, ValueError):
        return jsonify({'error': 'The delivery temperature limit must be a number of °F between -60 and 100 '
                                 '(or empty for no check). Nothing was saved.'}), 400
    except Exception as e:
        logger.error(f'update_product: {e}')
        return jsonify({'error': str(e)}), 500
