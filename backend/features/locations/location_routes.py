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


@bp.route('/locations/receiving-settings', methods=['GET'])
@admin_required
def list_receiving_settings():
    """Every location with its commissary-delivery cutoff (null = end of day)."""
    with get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT l.store_guid::text AS store_guid, l.location_name, l.abbreviation, l.is_commissary,
                   to_char(rs.commissary_cutoff, 'HH24:MI') AS commissary_cutoff,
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
    cutoff = (data.get('commissary_cutoff') or '').strip() or None
    if cutoff and not TIME_RE.match(cutoff):
        return jsonify({'error': 'Cutoff must be a time like 21:00'}), 400
    with get_engine().begin() as conn:
        if not conn.execute(text("SELECT 1 FROM locations WHERE store_guid::text = :id"),
                            {'id': location_id}).fetchone():
            return jsonify({'error': 'Location not found'}), 404
        conn.execute(text("""
            INSERT INTO location_receiving_settings (location_id, commissary_cutoff, updated_at, updated_by)
            VALUES (:id, CAST(:c AS time), NOW(), :by)
            ON CONFLICT (location_id) DO UPDATE SET
                commissary_cutoff = EXCLUDED.commissary_cutoff,
                updated_at = NOW(), updated_by = EXCLUDED.updated_by
        """), {'id': location_id, 'c': cutoff, 'by': g.user.get('email')})
    return jsonify({'status': 'ok', 'commissary_cutoff': cutoff})
