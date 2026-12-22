# =============================================================================
# backend/features/locations/location_routes.py
# =============================================================================
# The list of store locations used by dropdowns and assignment panels (reads the Toast locations table).
#
# Endpoints in this file:
#   GET  /api/locations                               list_locations
#   GET  /api/locations/receiving-settings            list_receiving_settings   (admin)
#   PUT  /api/locations/<id>/receiving-settings       set_receiving_settings    (admin)
#        {commissary_cutoff: "HH:MM" | null}   null / blank = end of day
#        Cutoff for COMMISSARY deliveries: after it a delivered order is marked
#        received automatically. A delivery after the cutoff gets until the end
#        of that day. Outside vendors always use end of day.
#        {count_date_open_until: "YYYY-MM-DD" | null}   (Dec 22) through that date the
#        store's staff may pick the count date on Count Sheets (holidays); null = off.
#        Only the keys sent are changed.
# =============================================================================

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text
import logging
import re

from core.auth import (
    staff_required, admin_required,
)
from core.database import get_engine

logger = logging.getLogger(__name__)

bp = Blueprint('location_routes', __name__, url_prefix='/api')


# =============================================================================
# Sheet Templates — list / create
# =============================================================================

@bp.route('/locations', methods=['GET'])
@staff_required
def list_locations():
    """List all locations for dropdowns and assignment."""
    with get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT
                store_guid::text AS store_guid,
                location_name,
                route,
                abbreviation,
                is_commissary
            FROM locations
            ORDER BY location_name
        """)).mappings().all()
    return jsonify([dict(r) for r in rows])


# =============================================================================
# Receiving settings (per store)
# =============================================================================

TIME_RE = re.compile(r'^([01]\d|2[0-3]):([0-5]\d)$')
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


@bp.route('/locations/receiving-settings', methods=['GET'])
@admin_required
def list_receiving_settings():
    """Every location with its commissary-delivery cutoff (null = end of day)."""
    with get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT l.store_guid::text AS store_guid, l.location_name, l.abbreviation, l.is_commissary,
                   to_char(rs.commissary_cutoff, 'HH24:MI') AS commissary_cutoff,
                   to_char(rs.count_date_open_until, 'YYYY-MM-DD') AS count_date_open_until,
                   rs.updated_at, rs.updated_by
            FROM locations l
            LEFT JOIN location_receiving_settings rs ON rs.location_id = l.store_guid::text
            ORDER BY l.location_name
        """)).mappings().all()
    return jsonify([dict(r) for r in rows])


@bp.route('/locations/<location_id>/receiving-settings', methods=['PUT'])
@admin_required
def set_receiving_settings(location_id):
    data = request.get_json(force=True) or {}
    # Only the settings sent are changed (saving one must not clear the other)
    sets, params = [], {'id': location_id, 'by': g.user.get('email')}
    if 'commissary_cutoff' in data:
        cutoff = (data.get('commissary_cutoff') or '').strip() or None
        if cutoff and not TIME_RE.match(cutoff):
            return jsonify({'error': 'Cutoff must be a time like 21:00'}), 400
        sets.append('commissary_cutoff = CAST(:c AS time)'); params['c'] = cutoff
    if 'count_date_open_until' in data:
        until = (data.get('count_date_open_until') or '').strip() or None
        if until and not DATE_RE.match(until):
            return jsonify({'error': 'The end date must be a date'}), 400
        sets.append('count_date_open_until = CAST(:u AS date)'); params['u'] = until
    if not sets:
        return jsonify({'error': 'Nothing to change'}), 400
    with get_engine().begin() as conn:
        if not conn.execute(text("SELECT 1 FROM locations WHERE store_guid::text = :id"),
                            {'id': location_id}).fetchone():
            return jsonify({'error': 'Location not found'}), 404
        conn.execute(text("""
            INSERT INTO location_receiving_settings (location_id, updated_at, updated_by)
            VALUES (:id, NOW(), :by)
            ON CONFLICT (location_id) DO NOTHING
        """), params)
        conn.execute(text(f"""
            UPDATE location_receiving_settings
            SET {', '.join(sets)}, updated_at = NOW(), updated_by = :by
            WHERE location_id = :id
        """), params)
        row = conn.execute(text("""
            SELECT to_char(commissary_cutoff, 'HH24:MI') AS commissary_cutoff,
                   to_char(count_date_open_until, 'YYYY-MM-DD') AS count_date_open_until
            FROM location_receiving_settings WHERE location_id = :id
        """), params).mappings().first()
    return jsonify({'status': 'ok', **dict(row)})
