# =============================================================================
# backend/core/auth.py
# =============================================================================
# WHO may do WHAT: role names, role groups, the permission decorators used on
# every route, and the "which location does this user belong to" lookups.
#
# Roles: admin, gm (store general manager), store, commissary, commissary_gm, readonly
#
# Decorators (use one per route):
#   admin_required           admin only
#   manage_required          admin, gm, commissary_gm
#   gm_or_admin_required     admin, gm                (store-side inventory deletes)
#   inventory_edit_required  INVENTORY_EDIT_ROLES     (change a SUBMITTED inventory's counts)
#   staff_required           admin, gm, store, commissary, commissary_gm
#   store_required           admin, gm, store
#   comm_required            admin, commissary_gm, commissary
#   comm_manage_required     admin, commissary_gm
#   comm_item_edit_required  admin, gm, commissary_gm, commissary, store (route code narrows further)
#   production_template_required  PRODUCTION_TEMPLATE_ROLES (admin only, Dec 21)
#
# Commissary permissions (user, Dec 21): templates (commissary pick templates, production
# templates) are set by admins only; ANY commissary worker signed in by PIN may accept
# orders and correct a submitted production run; releasing / reopening pick sections,
# deleting a submitted run and changing accepted orders stay admin-only. No per-person
# roles: the login decides, the PIN records who.
#   any_role_required        any role including readonly
#   backdate_refused(date)   a count for another day than today = admin only (Dec 22)
# =============================================================================

from flask import jsonify, g
from sqlalchemy import text
from functools import wraps


# ── Role constants ────────────────────────────────────────────────────────────

ADMIN        = 'admin'
GM           = 'gm'
STORE        = 'store'
COMMISSARY   = 'commissary'
COMM_GM      = 'commissary_gm'
READONLY     = 'readonly'

ALL_ROLES    = [ADMIN, GM, STORE, COMMISSARY, COMM_GM, READONLY]
STORE_ROLES  = [ADMIN, GM, STORE]                    # store-side access
COMM_ROLES   = [ADMIN, COMM_GM, COMMISSARY]          # commissary-side access
MANAGE_ROLES = [ADMIN, GM, COMM_GM]                  # can edit orders
STAFF_ROLES  = [ADMIN, GM, STORE, COMMISSARY, COMM_GM]  # any active user

# Who may change the counts of an inventory after it was submitted (entry sheet
# edits and detail page corrections). Add a role here to allow it; nothing else
# needs to change, the pages read the answer from the API (can_edit).
INVENTORY_EDIT_ROLES = [ADMIN]

# Commissary production: who may build production templates, and who may change
# a SUBMITTED production run (corrections) or delete one. Recording production
# itself is comm_required (admin, commissary_gm, commissary).
PRODUCTION_TEMPLATE_ROLES = [ADMIN]
PRODUCTION_EDIT_ROLES     = [ADMIN, COMM_GM, COMMISSARY]   # correct a submitted run
PRODUCTION_DELETE_ROLES   = [ADMIN]                        # delete a submitted run


def _has_role(*roles):
    """Check if current user has any of the given roles."""
    user_roles = g.user.get('roles', [])
    return any(r in user_roles for r in roles)


def _user_roles():
    return g.user.get('roles', [])


def _is_admin():
    return ADMIN in _user_roles()


def _is_comm():
    """True for commissary or commissary_gm."""
    return any(r in _user_roles() for r in [COMM_GM, COMMISSARY])


# ── Auth decorators ───────────────────────────────────────────────────────────

def admin_required(f):
    """Admin only."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(ADMIN):
            return jsonify({'error': 'Admin access required'}), 403
        return f(*args, **kwargs)
    return decorated


def manage_required(f):
    """Admin, GM, or Commissary GM — can edit orders and manage data."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(ADMIN, GM, COMM_GM):
            return jsonify({'error': 'Manager access required'}), 403
        return f(*args, **kwargs)
    return decorated


def staff_required(f):
    """Any authenticated user except readonly."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(ADMIN, GM, STORE, COMMISSARY, COMM_GM):
            return jsonify({'error': 'Access required'}), 403
        return f(*args, **kwargs)
    return decorated


def store_required(f):
    """Admin, GM, or Store — store-side access."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(ADMIN, GM, STORE):
            return jsonify({'error': 'Store access required'}), 403
        return f(*args, **kwargs)
    return decorated


def comm_required(f):
    """Admin, Commissary GM, or Commissary — commissary-side access."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(ADMIN, COMM_GM, COMMISSARY):
            return jsonify({'error': 'Commissary access required'}), 403
        return f(*args, **kwargs)
    return decorated


def comm_manage_required(f):
    """Admin or Commissary GM — can manage commissary templates and orders."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(ADMIN, COMM_GM):
            return jsonify({'error': 'Commissary manager access required'}), 403
        return f(*args, **kwargs)
    return decorated


def comm_item_edit_required(f):
    """
    Admin, GM, Commissary GM, Commissary, or Store can access.
    Business logic inside each route enforces what each role can do.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(ADMIN, GM, COMM_GM, COMMISSARY, STORE):
            return jsonify({'error': 'Access required'}), 403
        return f(*args, **kwargs)
    return decorated


def any_role_required(f):
    """Any role including readonly."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(*ALL_ROLES):
            return jsonify({'error': 'Authentication required'}), 403
        return f(*args, **kwargs)
    return decorated


def _get_user_location(conn):
    """Get location_id for staff user from locations.contact_email."""
    email = (g.user.get('email') or '').strip().lower()
    if not email:
        return None
    row = conn.execute(text("""
        SELECT store_guid FROM locations WHERE LOWER(TRIM(contact_email)) = :email LIMIT 1
    """), {'email': email}).fetchone()
    return str(row.store_guid) if row else None


def gm_or_admin_required(f):
    """Admin or store GM only (NOT commissary_gm). Used by inventory corrections and deletes."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(ADMIN, GM):
            return jsonify({'error': 'Manager access required'}), 403
        return f(*args, **kwargs)
    return decorated


def can_edit_submitted_inventory():
    """True when the current user may change a submitted inventory's counts."""
    return _has_role(*INVENTORY_EDIT_ROLES)


def inventory_edit_required(f):
    """INVENTORY_EDIT_ROLES only. Used where every call changes a submitted inventory."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not can_edit_submitted_inventory():
            return jsonify({'error': 'You do not have permission to change a submitted inventory'}), 403
        return f(*args, **kwargs)
    return decorated


def can_edit_submitted_production():
    """True when the current user may correct or delete a submitted production run."""
    return _has_role(*PRODUCTION_EDIT_ROLES)


def can_delete_submitted_production():
    """True when the current user may delete a SUBMITTED production run (admins)."""
    return _has_role(*PRODUCTION_DELETE_ROLES)


def production_template_required(f):
    """PRODUCTION_TEMPLATE_ROLES only (build / change production templates)."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _has_role(*PRODUCTION_TEMPLATE_ROLES):
            return jsonify({'error': 'Only admins change production templates'}), 403
        return f(*args, **kwargs)
    return decorated


def store_today():
    """
    The count day (business day) where the stores are, as YYYY-MM-DD.
    Counts are taken at night after close and usage is figured by count day, so a
    count taken after midnight belongs to the night before (user, Dec 22): before
    COUNT_DAY_CUTOFF_HOUR (default 4 = 4 am) it is still the previous day.
    Time zone STORE_TIMEZONE, default America/New_York.
    """
    import os
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo(os.environ.get('STORE_TIMEZONE', 'America/New_York')))
    try:
        cutoff = int(os.environ.get('COUNT_DAY_CUTOFF_HOUR', '4'))
    except ValueError:
        cutoff = 4
    if now.hour < cutoff:
        now -= timedelta(days=1)
    return now.date().isoformat()


def count_date_open_until(conn, location_id):
    """Through this date (store setting, Dec 22) the store's staff may pick the count
    date on Count Sheets (holidays). None = off; a past date = off."""
    if not location_id:
        return None
    from sqlalchemy import text as _t
    until = conn.execute(_t("""
        SELECT count_date_open_until FROM location_receiving_settings WHERE location_id = :id
    """), {'id': str(location_id)}).scalar()
    if until and str(until)[:10] >= store_today():
        return str(until)[:10]
    return None


def backdate_refused(count_date):
    """
    Backdating (or forward-dating) a count is an admin-only task (user, Dec 22): anyone
    else counts for today. Returns an error message, or None when the date is allowed.
    """
    if _is_admin() or not count_date:
        return None
    if str(count_date)[:10] != store_today():
        return 'Counts are for the current count day. Only an admin can enter a count for another day.'
    return None


def get_user_location_or_raise(conn):
    """Like _get_user_location, but raises ValueError when the user has no location (used by inventory)."""
    email = (g.user.get('email') or '').strip().lower()
    row = conn.execute(text("""
        SELECT store_guid::text FROM locations WHERE LOWER(TRIM(contact_email)) = :email LIMIT 1
    """), {'email': email}).fetchone() if email else None
    if row:
        return row.store_guid
    raise ValueError('Could not determine location')
