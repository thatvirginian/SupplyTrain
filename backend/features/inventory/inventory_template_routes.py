# =============================================================================
# backend/features/inventory/inventory_template_routes.py
# =============================================================================
# Inv Templates (admin): templates for inventory counts. Templates, sections, products, count units, locations.
#
# Endpoints in this file:
#   GET     /api/inventory-templates                                            list_inventory_templates
#   POST    /api/inventory-templates                                            create_inventory_template
#   GET     /api/inventory-templates/<int:template_id>                          get_inventory_template
#   PUT     /api/inventory-templates/<int:template_id>                          update_inventory_template
#   POST    /api/inventory-templates/<int:template_id>/toggle-active            toggle_inventory_template
#   POST    /api/inventory-templates/<int:template_id>/sort                     sort_inventory_template
#   POST    /api/inventory-templates/<int:template_id>/locations                add_inventory_template_location
#   DELETE  /api/inventory-templates/<int:template_id>/locations/<location_id>  remove_inventory_template_location
#   PUT     /api/inventory-templates/<int:template_id>/locations/<location_id>/areas  set_inventory_template_areas
#
# Storage areas (commissaries, storage_areas_plan.md): a template assigned to a
# commissary can be limited to some of its areas (inventory_template_areas).
# No areas = every area. The location list (?location_id) returns area_ids per
# template ([] = every area); the template GET returns, per location, its
# area_ids and the location's areas to choose from.
#   POST    /api/inventory-sections                                             create_inventory_section
#   PUT     /api/inventory-sections/<int:section_id>                            update_inventory_section
#   DELETE  /api/inventory-sections/<int:section_id>                            delete_inventory_section
#   POST    /api/inventory-sections/<int:section_id>/items                      add_inventory_section_item
#   DELETE  /api/inventory-template-items/<int:item_id>                         delete_inventory_section_item
#   POST    /api/inventory-template-items/<int:item_id>/units                   add_inventory_item_unit
#   DELETE  /api/inventory-template-item-units/<int:unit_id>                    remove_inventory_item_unit
# =============================================================================

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text
import logging

from core.auth import (
    admin_required, staff_required, get_user_location_or_raise,
)
from core.database import get_engine
from core.units import has_base_conversion

logger = logging.getLogger(__name__)

from core.operators import inventory_location

bp = Blueprint('inventory_template_routes', __name__, url_prefix='/api')


# =============================================================================
# Inventory Templates
# =============================================================================

@bp.route('/inventory-templates', methods=['GET'])
@staff_required
def list_inventory_templates():
    roles       = g.user.get('roles', [])
    is_admin    = 'admin' in roles
    location_id = request.args.get('location_id')
    show_inactive = request.args.get('show_inactive', 'false').lower() == 'true'

    with get_engine().connect() as conn:
        if is_admin and not location_id:
            active_filter = '' if show_inactive else 'WHERE it.active = TRUE'
            rows = conn.execute(text(f"""
                SELECT
                    it.id, it.name, it.notes, it.active,
                    it.created_at, it.updated_at,
                    COUNT(DISTINCT itl.location_id) AS location_count,
                    COUNT(DISTINCT its.id)           AS section_count
                FROM inventory_templates it
                LEFT JOIN inventory_template_locations itl ON itl.template_id = it.id
                LEFT JOIN inventory_template_sections  its ON its.template_id = it.id
                {active_filter}
                GROUP BY it.id
                ORDER BY it.name
            """)).mappings().all()
        else:
            if not is_admin:
                # Own location only; commissary staff on a store iPad get the commissary's (step 3)
                location_id = inventory_location(conn)
                if not location_id:
                    raise ValueError('Could not determine location')
            rows = conn.execute(text("""
                SELECT
                    it.id, it.name, it.notes, it.active,
                    it.created_at, it.updated_at,
                    COUNT(DISTINCT its.id) AS section_count,
                    COALESCE((
                        SELECT array_agg(ta.storage_area_id ORDER BY ta.storage_area_id)
                        FROM inventory_template_areas ta
                        JOIN storage_areas sa ON sa.id = ta.storage_area_id
                        WHERE ta.template_id = it.id AND sa.location_id = :location_id
                    ), ARRAY[]::integer[]) AS area_ids
                FROM inventory_templates it
                JOIN inventory_template_locations itl ON itl.template_id = it.id
                LEFT JOIN inventory_template_sections its ON its.template_id = it.id
                WHERE it.active = TRUE
                AND itl.location_id = :location_id
                GROUP BY it.id
                ORDER BY it.name
            """), {'location_id': location_id}).mappings().all()

    out = []
    for r in rows:
        d = dict(r)
        if 'area_ids' in d:
            d['area_ids'] = list(d['area_ids'] or [])
        out.append(d)
    return jsonify(out)


@bp.route('/inventory-templates', methods=['POST'])
@admin_required
def create_inventory_template():
    data = request.get_json(force=True)
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'name is required'}), 400
    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                INSERT INTO inventory_templates (name, notes, created_by)
                VALUES (:name, :notes, :created_by)
                RETURNING id
            """), {
                'name':       name,
                'notes':      data.get('notes'),
                'created_by': g.user.get('email'),
            })
            template_id = result.fetchone().id
        return jsonify({'id': template_id}), 201
    except Exception as e:
        logger.error(f'create_inventory_template: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-templates/<int:template_id>', methods=['GET'])
@staff_required
def get_inventory_template(template_id):
    with get_engine().connect() as conn:
        template = conn.execute(text("""
            SELECT id, name, notes, active, created_at, updated_at
            FROM inventory_templates WHERE id = :id
        """), {'id': template_id}).mappings().fetchone()

        if not template:
            return jsonify({'error': 'Template not found'}), 404

        sections = conn.execute(text("""
            SELECT
                its.id, its.name, its.sort_order,
                json_agg(
                    json_build_object(
                        'id',           iti.id,
                        'product_id',   iti.product_id,
                        'product_name', p.name,
                        'category',     c.name,
                        'base_unit',    u.name,
                        'base_unit_id', p.base_unit_id,
                        'sort_order',   iti.sort_order
                    ) ORDER BY iti.sort_order
                ) FILTER (WHERE iti.id IS NOT NULL) AS items
            FROM inventory_template_sections its
            LEFT JOIN inventory_template_items iti ON iti.section_id  = its.id
            LEFT JOIN products p                   ON iti.product_id  = p.id
            LEFT JOIN product_categories c         ON p.category_id   = c.id
            LEFT JOIN units u                      ON p.base_unit_id  = u.id
            WHERE its.template_id = :id
            GROUP BY its.id
            ORDER BY its.sort_order
        """), {'id': template_id}).mappings().all()

        # Count units per item
        item_ids = []
        for s in sections:
            if s['items']:
                item_ids.extend([i['id'] for i in s['items']])

        count_units_map = {}
        if item_ids:
            cu_rows = conn.execute(text("""
                SELECT itiu.id, itiu.item_id, itiu.unit_id, itiu.sort_order,
                       u.name AS unit_name
                FROM inventory_template_item_units itiu
                JOIN units u ON itiu.unit_id = u.id
                WHERE itiu.item_id = ANY(:item_ids)
                ORDER BY itiu.item_id, itiu.sort_order
            """), {'item_ids': item_ids}).mappings().all()
            for cu in cu_rows:
                iid = cu['item_id']
                if iid not in count_units_map:
                    count_units_map[iid] = []
                count_units_map[iid].append(dict(cu))

        locations = conn.execute(text("""
            SELECT itl.location_id, l.location_name
            FROM inventory_template_locations itl
            JOIN locations l ON l.store_guid::text = itl.location_id
            WHERE itl.template_id = :id
            ORDER BY l.location_name
        """), {'id': template_id}).mappings().all()
        # Storage areas of the assigned locations (commissaries), and which ones
        # this template is limited to. Switched-off areas show only when chosen.
        area_rows = conn.execute(text("""
            SELECT sa.id, sa.location_id, sa.name, sa.kind, sa.active,
                   (ta.template_id IS NOT NULL) AS chosen
            FROM storage_areas sa
            JOIN inventory_template_locations itl
                 ON itl.location_id = sa.location_id AND itl.template_id = :id
            LEFT JOIN inventory_template_areas ta
                 ON ta.storage_area_id = sa.id AND ta.template_id = :id
            WHERE sa.active OR ta.template_id IS NOT NULL
            ORDER BY (sa.kind = 'main') DESC, sa.sort_order, lower(sa.name)
        """), {'id': template_id}).mappings().all()

    result = dict(template)
    # Merge count units into items
    sections_list = []
    for s in sections:
        sd = dict(s)
        if sd.get('items'):
            for item in sd['items']:
                item['count_units'] = count_units_map.get(item['id'], [])
        sections_list.append(sd)
    result['sections']  = sections_list
    by_loc = {}
    for a in area_rows:
        by_loc.setdefault(str(a['location_id']), []).append(a)
    result['locations'] = []
    for l in locations:
        d = dict(l)
        mine = by_loc.get(str(l['location_id']), [])
        d['areas'] = [{'id': a['id'], 'name': a['name'], 'kind': a['kind'], 'active': a['active']} for a in mine]
        d['area_ids'] = [a['id'] for a in mine if a['chosen']]
        result['locations'].append(d)
    return jsonify(result)


@bp.route('/inventory-templates/<int:template_id>', methods=['PUT'])
@admin_required
def update_inventory_template(template_id):
    data = request.get_json(force=True)
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                UPDATE inventory_templates SET
                    name       = COALESCE(:name, name),
                    notes      = :notes,
                    active     = COALESCE(:active, active),
                    updated_at = NOW()
                WHERE id = :id
            """), {
                'id':     template_id,
                'name':   data.get('name'),
                'notes':  data.get('notes'),
                'active': data.get('active'),
            })
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'update_inventory_template: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-templates/<int:template_id>/toggle-active', methods=['POST'])
@admin_required
def toggle_inventory_template(template_id):
    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                UPDATE inventory_templates SET active = NOT active, updated_at = NOW()
                WHERE id = :id RETURNING active
            """), {'id': template_id})
            new_active = result.fetchone().active
        return jsonify({'status': 'ok', 'active': new_active})
    except Exception as e:
        logger.error(f'toggle_inventory_template: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-templates/<int:template_id>/sort', methods=['POST'])
@admin_required
def sort_inventory_template(template_id):
    data     = request.get_json(force=True)
    sections = data.get('sections', [])
    try:
        with get_engine().begin() as conn:
            for section in sections:
                conn.execute(text("""
                    UPDATE inventory_template_sections
                    SET sort_order = :sort_order WHERE id = :id
                """), {'id': section['id'], 'sort_order': section['sort_order']})
                for item in section.get('items', []):
                    conn.execute(text("""
                        UPDATE inventory_template_items
                        SET sort_order = :sort_order, section_id = :section_id
                        WHERE id = :id
                    """), {
                        'id':         item['id'],
                        'sort_order': item['sort_order'],
                        'section_id': section['id'],
                    })
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'sort_inventory_template: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-templates/<int:template_id>/locations', methods=['POST'])
@admin_required
def add_inventory_template_location(template_id):
    data = request.get_json(force=True)
    location_id = data.get('location_id')
    if not location_id:
        return jsonify({'error': 'location_id is required'}), 400
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                INSERT INTO inventory_template_locations (template_id, location_id)
                VALUES (:template_id, :location_id)
                ON CONFLICT DO NOTHING
            """), {'template_id': template_id, 'location_id': location_id})
        return jsonify({'status': 'ok'}), 201
    except Exception as e:
        logger.error(f'add_inventory_template_location: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-templates/<int:template_id>/locations/<location_id>', methods=['DELETE'])
@admin_required
def remove_inventory_template_location(template_id, location_id):
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                DELETE FROM inventory_template_locations
                WHERE template_id = :template_id AND location_id = :location_id
            """), {'template_id': template_id, 'location_id': location_id})
            # Its area limits at that location go with it
            conn.execute(text("""
                DELETE FROM inventory_template_areas ta
                USING storage_areas sa
                WHERE ta.storage_area_id = sa.id AND ta.template_id = :template_id
                  AND sa.location_id = :location_id
            """), {'template_id': template_id, 'location_id': location_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'remove_inventory_template_location: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-templates/<int:template_id>/locations/<location_id>/areas', methods=['PUT'])
@admin_required
def set_inventory_template_areas(template_id, location_id):
    """
    Limit the template to some storage areas of one location (a commissary).
    Body: {storage_area_ids: [..]}; [] = every area. The template must be
    assigned to the location, and every area must belong to it.
    """
    data = request.get_json(force=True) or {}
    ids = data.get('storage_area_ids')
    if not isinstance(ids, list):
        return jsonify({'error': 'storage_area_ids must be a list'}), 400
    try:
        ids = sorted({int(i) for i in ids})
    except (TypeError, ValueError):
        return jsonify({'error': 'storage_area_ids must be numbers'}), 400
    try:
        with get_engine().begin() as conn:
            assigned = conn.execute(text("""
                SELECT 1 FROM inventory_template_locations
                WHERE template_id = :t AND location_id = :l
            """), {'t': template_id, 'l': location_id}).fetchone()
            if not assigned:
                return jsonify({'error': 'Assign the template to this location first'}), 400
            if ids:
                found = conn.execute(text("""
                    SELECT COUNT(*) FROM storage_areas WHERE id = ANY(:ids) AND location_id = :l
                """), {'ids': ids, 'l': location_id}).scalar()
                if found != len(ids):
                    return jsonify({'error': 'Every area must belong to this location'}), 400
            conn.execute(text("""
                DELETE FROM inventory_template_areas ta
                USING storage_areas sa
                WHERE ta.storage_area_id = sa.id AND ta.template_id = :t AND sa.location_id = :l
            """), {'t': template_id, 'l': location_id})
            for i in ids:
                conn.execute(text("""
                    INSERT INTO inventory_template_areas (template_id, storage_area_id) VALUES (:t, :a)
                """), {'t': template_id, 'a': i})
        return jsonify({'status': 'ok', 'storage_area_ids': ids})
    except Exception as e:
        logger.error(f'set_inventory_template_areas: {e}')
        return jsonify({'error': str(e)}), 500


# ── Template sections ──────────────────────────────────────────────────────────

@bp.route('/inventory-sections', methods=['POST'])
@admin_required
def create_inventory_section():
    data        = request.get_json(force=True)
    template_id = data.get('template_id')
    name        = (data.get('name') or '').strip()
    if not template_id or not name:
        return jsonify({'error': 'template_id and name are required'}), 400
    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                INSERT INTO inventory_template_sections (template_id, name, sort_order)
                VALUES (:template_id, :name, :sort_order)
                RETURNING id
            """), {
                'template_id': template_id,
                'name':        name,
                'sort_order':  data.get('sort_order', 0),
            })
            section_id = result.fetchone().id
        return jsonify({'id': section_id}), 201
    except Exception as e:
        logger.error(f'create_inventory_section: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-sections/<int:section_id>', methods=['PUT'])
@admin_required
def update_inventory_section(section_id):
    data = request.get_json(force=True)
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                UPDATE inventory_template_sections
                SET name = COALESCE(:name, name), sort_order = COALESCE(:sort_order, sort_order)
                WHERE id = :id
            """), {'id': section_id, 'name': data.get('name'), 'sort_order': data.get('sort_order')})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'update_inventory_section: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-sections/<int:section_id>', methods=['DELETE'])
@admin_required
def delete_inventory_section(section_id):
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""DELETE FROM inventory_template_sections WHERE id = :id"""), {'id': section_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'delete_inventory_section: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-sections/<int:section_id>/items', methods=['POST'])
@admin_required
def add_inventory_section_item(section_id):
    data       = request.get_json(force=True)
    product_id = data.get('product_id')
    if not product_id:
        return jsonify({'error': 'product_id is required'}), 400
    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                INSERT INTO inventory_template_items (section_id, product_id, sort_order)
                VALUES (:section_id, :product_id, :sort_order)
                ON CONFLICT (section_id, product_id) DO NOTHING
                RETURNING id
            """), {
                'section_id': section_id,
                'product_id': product_id,
                'sort_order': data.get('sort_order', 0),
            })
            row = result.fetchone()
        return jsonify({'id': row.id if row else None}), 201
    except Exception as e:
        logger.error(f'add_inventory_section_item: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-template-items/<int:item_id>', methods=['DELETE'])
@admin_required
def delete_inventory_section_item(item_id):
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""DELETE FROM inventory_template_items WHERE id = :id"""), {'id': item_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'delete_inventory_section_item: {e}')
        return jsonify({'error': str(e)}), 500


# =============================================================================
# Inventory Template Item Units
# =============================================================================

@bp.route('/inventory-template-items/<int:item_id>/units', methods=['POST'])
@admin_required
def add_inventory_item_unit(item_id):
    data    = request.get_json(force=True)
    unit_id = data.get('unit_id')
    if not unit_id:
        return jsonify({'error': 'unit_id is required'}), 400
    try:
        with get_engine().begin() as conn:
            item = conn.execute(text("""
                SELECT product_id FROM inventory_template_items WHERE id = :id
            """), {'id': item_id}).fetchone()
            if not item:
                return jsonify({'error': 'Template item not found'}), 404
            if not has_base_conversion(conn, item.product_id, int(unit_id)):
                return jsonify({'error': 'This unit has no conversion to the product\'s base unit. '
                                         'Add the conversion on the product first.'}), 400
            result = conn.execute(text("""
                INSERT INTO inventory_template_item_units (item_id, unit_id, sort_order)
                VALUES (:item_id, :unit_id, :sort_order)
                ON CONFLICT (item_id, unit_id) DO NOTHING
                RETURNING id
            """), {
                'item_id':    item_id,
                'unit_id':    unit_id,
                'sort_order': data.get('sort_order', 0),
            })
            row = result.fetchone()
        return jsonify({'id': row.id if row else None}), 201
    except Exception as e:
        logger.error(f'add_inventory_item_unit: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/inventory-template-item-units/<int:unit_id>', methods=['DELETE'])
@admin_required
def remove_inventory_item_unit(unit_id):
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                DELETE FROM inventory_template_item_units WHERE id = :id
            """), {'id': unit_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'remove_inventory_item_unit: {e}')
        return jsonify({'error': str(e)}), 500
