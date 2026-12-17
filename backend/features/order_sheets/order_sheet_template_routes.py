# =============================================================================
# backend/features/order_sheets/order_sheet_template_routes.py
# =============================================================================
# Order Templates (admin): the templates stores count from. Templates, sections, products, count units, and which locations use them.
#
# Endpoints in this file:
#   GET     /api/sheet-templates                                            list_sheet_templates
#   POST    /api/sheet-templates                                            create_sheet_template
#   POST    /api/sheet-templates/<int:template_id>/sort                     sort_sheet_template
#   GET     /api/sheet-templates/<int:template_id>                          get_sheet_template
#   GET     /api/sheet-templates/<int:template_id>/print                    print_sheet_template
#           PDF like the paper count sheets: a page per store and count day, that day's pars
#           (?location_id= one store, ?day=0-6 one weekday; non-admins get their own store)
#   POST    /api/sheet-templates/<int:template_id>/duplicate                duplicate_sheet_template
#   POST    /api/sheet-templates/<int:template_id>/toggle-active            toggle_template_active
#   PUT     /api/sheet-templates/<int:template_id>                          update_sheet_template
#   POST    /api/sheet-templates/<int:template_id>/locations                assign_template_location
#   DELETE  /api/sheet-templates/<int:template_id>/locations/<location_id>  unassign_template_location
#   PUT     /api/sheet-templates/<int:template_id>/locations/<location_id>  set_template_location_days
#           weekly on checked days {days}, or every 14 / 28 days {repeat_every, start_date}
#   PUT     /api/sheet-templates/<int:template_id>/additional/<location_id> set_template_additional
#           {on}: the store may pick this template as an additional order list on
#           Unscheduled Order (sheet_template_additional_locations; separate from count days)
#   POST    /api/sheet-sections                                             create_sheet_section
#   PUT     /api/sheet-sections/<int:section_id>                            update_sheet_section
#   DELETE  /api/sheet-sections/<int:section_id>                            delete_sheet_section
#   POST    /api/sheet-sections/<int:section_id>/items                      add_section_item
#   POST    /api/sheet-section-items/<int:item_id>/units                    add_section_item_unit
#   DELETE  /api/sheet-section-item-units/<int:unit_id>                     remove_section_item_unit
#   DELETE  /api/sheet-section-items/<int:item_id>                          remove_section_item
# =============================================================================

from flask import Blueprint, jsonify, request, g, send_file
from sqlalchemy import text
import logging

from core.auth import (
    admin_required, staff_required, _get_user_location,
)
from core.database import get_engine
from core.units import has_base_conversion, load_conversion_map, base_factor
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import io
import os

ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]   # 0 = Sunday ... 6 = Saturday (same as product_par_levels.day_of_week)
REPEATS  = (14, 28)                # every 14 days (bi-weekly), every 28 days (monthly)

# Is the template on for :count_date at this store? Weekly: the weekday is checked.
# Repeating: count_date is start_date or a multiple of repeat_every days after it.
ON_DATE_SQL = """(
    CAST(:count_date AS date) IS NULL
    OR (stl.repeat_every IS NULL AND CAST(:dow AS smallint) = ANY(stl.days))
    OR (stl.repeat_every IS NOT NULL
        AND CAST(:count_date AS date) >= stl.start_date
        AND (CAST(:count_date AS date) - stl.start_date) % stl.repeat_every = 0)
)"""


def _next_dates(start, every, n=4, today=None):
    """The next n count dates (today or later) of a repeating assignment, as ISO strings."""
    if not start or not every:
        return []
    start = start if isinstance(start, date) else date.fromisoformat(str(start)[:10])
    today = today or datetime.now(ZoneInfo(os.environ.get('STORE_TIMEZONE', 'America/New_York'))).date()
    first = start if start >= today else start + timedelta(days=-(-(today - start).days // every) * every)
    return [(first + timedelta(days=every * i)).isoformat() for i in range(n)]


def _location_out(row):
    """A sheet_template_locations row for the API: days as a list, repeat and next dates."""
    d = dict(row)
    d['days'] = _days_list(d.get('days'))
    if d.get('start_date') is not None:
        d['start_date'] = str(d['start_date'])[:10]
    d['next_dates'] = _next_dates(d.get('start_date'), d.get('repeat_every'))
    return d


def _weekday_of(count_date):
    """0 = Sunday ... 6 = Saturday for a 'YYYY-MM-DD' string, or None if missing / not a date."""
    if not count_date:
        return None
    try:
        return (date.fromisoformat(str(count_date)[:10]).weekday() + 1) % 7
    except ValueError:
        return None


def _days_list(value):
    """sheet_template_locations.days as a list of ints (drivers hand arrays back as a list or as '{1,3,5}')."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [v for v in value.strip('{}').split(',') if v.strip()]
    return sorted(int(v) for v in value)

logger = logging.getLogger(__name__)

bp = Blueprint('order_sheet_template_routes', __name__, url_prefix='/api')


@bp.route('/sheet-templates', methods=['GET'])
@staff_required
def list_sheet_templates():
    """
    List sheet templates.
    Admin sees all. Staff sees only templates assigned to their location.
    With ?count_date=YYYY-MM-DD (and a location), only the templates the store
    counts on that date: weekly on a checked weekday (sheet_template_locations.days),
    or every 14 / 28 days from start_date (repeat_every).
    """
    roles        = g.user.get('roles', [])
    is_admin     = 'admin' in roles
    location_id  = request.args.get('location_id')
    show_inactive = request.args.get('show_inactive', 'false').lower() == 'true'
    dow           = _weekday_of(request.args.get('count_date'))
    count_date    = request.args.get('count_date')[:10] if dow is not None else None
    active_filter = '' if (is_admin and show_inactive) else 'WHERE st.active = TRUE'

    with get_engine().connect() as conn:
        if is_admin and not location_id:
            # locations: one entry per assigned store (abbreviation, days or repeat), for the
            # list page's store / day filters, sorting and chips
            rows = conn.execute(text(f"""
                SELECT
                    st.id, st.name, st.notes, st.active, st.is_commissary,
                    st.created_by, st.created_at, st.updated_at,
                    (SELECT COUNT(*) FROM sheet_template_locations x WHERE x.template_id = st.id) AS location_count,
                    (SELECT COUNT(*) FROM sheet_sections x WHERE x.template_id = st.id)          AS section_count,
                    (SELECT COUNT(*) FROM sheet_sections x
                       JOIN sheet_section_items i ON i.section_id = x.id
                      WHERE x.template_id = st.id)                                               AS item_count,
                    COALESCE((
                        SELECT json_agg(json_build_object(
                                   'location_id',   stl.location_id,
                                   'abbreviation',  l.abbreviation,
                                   'location_name', COALESCE(l.location_name, stl.location_id),
                                   'days',          stl.days,
                                   'repeat_every',  stl.repeat_every,
                                   'start_date',    stl.start_date
                               ) ORDER BY COALESCE(l.abbreviation, l.location_name, stl.location_id))
                        FROM sheet_template_locations stl
                        LEFT JOIN locations l ON l.store_guid::text = stl.location_id
                        WHERE stl.template_id = st.id
                    ), '[]'::json) AS locations
                FROM sheet_templates st
                {active_filter}
                ORDER BY st.name
            """)).mappings().all()
        else:
            if not location_id and not is_admin:
                with get_engine().connect() as c2:
                    location_id = _get_user_location(c2)

            rows = conn.execute(text("""
                SELECT
                    st.id, st.name, st.notes, st.active,
                    st.created_by, st.created_at,
                    stl.days, stl.repeat_every, stl.start_date,
                    COUNT(DISTINCT ss.id) AS section_count
                FROM sheet_templates st
                JOIN sheet_template_locations stl ON stl.template_id = st.id
                LEFT JOIN sheet_sections ss        ON ss.template_id  = st.id
                WHERE st.active = TRUE
                AND stl.location_id = :location_id
                AND """ + ON_DATE_SQL + """
                GROUP BY st.id, stl.days, stl.repeat_every, stl.start_date
                ORDER BY st.name
            """), {'location_id': location_id, 'dow': dow, 'count_date': count_date}).mappings().all()

    result = [dict(r) for r in rows]
    for i, r in enumerate(result):
        if 'days' in r:
            result[i] = _location_out(r)
    return jsonify(result)


@bp.route('/sheet-templates', methods=['POST'])
@admin_required
def create_sheet_template():
    data = request.get_json(force=True)
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Name is required'}), 400

    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                INSERT INTO sheet_templates (name, notes, created_by)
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
        if 'unique' in str(e).lower() or 'duplicate' in str(e).lower():
            return jsonify({'error': f'A template named "{name}" already exists.'}), 409
        logger.error(f'create_sheet_template: {e}')
        return jsonify({'error': str(e)}), 500


# =============================================================================
# Sheet Templates — detail / update
# =============================================================================

@bp.route('/sheet-templates/<int:template_id>/sort', methods=['POST'])
@admin_required
def sort_sheet_template(template_id):
    """
    Save section and item sort orders in one call.
    Also updates section_id when items have been moved between sections.
    Body: { sections: [{ id, sort_order, items: [{ id, sort_order }] }] }
    """
    data     = request.get_json(force=True)
    sections = data.get('sections', [])
    try:
        with get_engine().begin() as conn:
            for section in sections:
                conn.execute(text("""
                    UPDATE sheet_sections
                    SET sort_order = :sort_order
                    WHERE id = :id
                """), {'id': section['id'], 'sort_order': section['sort_order']})

                for item in section.get('items', []):
                    conn.execute(text("""
                        UPDATE sheet_section_items
                        SET sort_order = :sort_order,
                            section_id = :section_id
                        WHERE id = :id
                    """), {
                        'id':         item['id'],
                        'sort_order': item['sort_order'],
                        'section_id': section['id'],
                    })

        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'sort_sheet_template: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-templates/<int:template_id>', methods=['GET'])
@staff_required
def get_sheet_template(template_id):
    """Full template detail with sections, items, and assigned locations."""
    with get_engine().connect() as conn:
        template = conn.execute(text("""
            SELECT id, name, notes, active, is_commissary, created_by, created_at, updated_at
            FROM sheet_templates WHERE id = :id
        """), {'id': template_id}).mappings().fetchone()

        if not template:
            return jsonify({'error': 'Template not found'}), 404

        # Sections with their items
        sections = conn.execute(text("""
            SELECT
                ss.id, ss.name, ss.sort_order,
                json_agg(
                    json_build_object(
                        'id',           ssi.id,
                        'product_id',   ssi.product_id,
                        'product_name', p.name,
                        'category',     c.name,
                        'base_unit',    u.name,
                        'base_unit_id', p.base_unit_id,
                        'sort_order',   ssi.sort_order
                    ) ORDER BY ssi.sort_order
                ) FILTER (WHERE ssi.id IS NOT NULL) AS items
            FROM sheet_sections ss
            LEFT JOIN sheet_section_items ssi ON ssi.section_id = ss.id
            LEFT JOIN products p              ON ssi.product_id = p.id
            LEFT JOIN product_categories c    ON p.category_id  = c.id
            LEFT JOIN units u                 ON p.base_unit_id = u.id
            WHERE ss.template_id = :id
            GROUP BY ss.id
            ORDER BY ss.sort_order
        """), {'id': template_id}).mappings().all()

        # Assigned locations
        locations = conn.execute(text("""
            SELECT stl.location_id, l.location_name, stl.days, stl.repeat_every, stl.start_date
            FROM sheet_template_locations stl
            JOIN locations l ON l.store_guid::text = stl.location_id
            WHERE stl.template_id = :id
            ORDER BY l.location_name
        """), {'id': template_id}).mappings().all()

        # Stores that may pick this template on Unscheduled Order (separate from count days)
        additional = [r.location_id for r in conn.execute(text("""
            SELECT location_id FROM sheet_template_additional_locations WHERE template_id = :id
        """), {'id': template_id}).fetchall()]

        # Count units per section item
        count_units = conn.execute(text("""
            SELECT
                ssiu.id,
                ssiu.item_id,
                ssiu.unit_id,
                ssiu.sort_order,
                u.name    AS unit_name,
                u.display AS unit_display
            FROM sheet_section_item_units ssiu
            JOIN units u ON ssiu.unit_id = u.id
            JOIN sheet_section_items ssi ON ssiu.item_id = ssi.id
            JOIN sheet_sections ss ON ssi.section_id = ss.id
            WHERE ss.template_id = :id
            ORDER BY ssiu.item_id, ssiu.sort_order
        """), {'id': template_id}).mappings().all()

    # Build count units map: item_id → [units]
    count_units_map = {}
    for cu in count_units:
        iid = cu['item_id']
        if iid not in count_units_map:
            count_units_map[iid] = []
        count_units_map[iid].append(dict(cu))

    result = dict(template)
    result['sections']  = [dict(s) for s in sections]
    result['locations'] = [_location_out(l) for l in locations]
    result['additional_locations'] = additional

    # Merge count units into section items
    for section in result['sections']:
        if section.get('items'):
            for item in section['items']:
                item['count_units'] = count_units_map.get(item['id'], [])

    return jsonify(result)


DAY_ABBR = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']
DAY_FULL = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']


def _fmt_qty(v):
    if v is None:
        return ''
    v = round(float(v), 2)
    return str(int(v)) if v == int(v) else f'{v:g}'


def _print_data(conn, template_id, location_id=None, day=None):
    """
    What the print shows: the template's lines in order, and one page per
    (assigned store, count day) with that store's par for that day.
      name = the product's internal name (the sheet shorthand) when set, else its name
      units = one row per count unit (each with its own O/H box); the par's unit
             first, with the par on it
      par  = the store's par for the weekday (else its every-day par), manual over
             recommended; when the line doesn't count in the par's unit, converted
             into the first count unit (or printed with its unit when it doesn't convert)
      pack / code = the vendor item the store orders the product from (its own
             item, else the product's active item), only when that vendor isn't the
             commissary (flagged, or "commissary" in its name); a page shows PACK /
             CODE columns when at least half its lines have a code
    Weekly assignments give a page per checked day; every 14 / 28 days gives one
    page on the start date's weekday.
    Returns None when the template doesn't exist.
    """
    tmpl = conn.execute(text("SELECT id, name FROM sheet_templates WHERE id = :id"),
                        {'id': template_id}).mappings().first()
    if not tmpl:
        return None

    lines = conn.execute(text("""
        SELECT ss.id AS section_id, ss.name AS section_name,
               ssi.id AS item_id, ssi.product_id, p.base_unit_id,
               COALESCE(NULLIF(TRIM(p.internal_name), ''), p.name) AS product_name,
               ARRAY(SELECT ssiu.unit_id FROM sheet_section_item_units ssiu
                      WHERE ssiu.item_id = ssi.id ORDER BY ssiu.sort_order, ssiu.id) AS unit_ids
        FROM sheet_sections ss
        JOIN sheet_section_items ssi ON ssi.section_id = ss.id
        JOIN products p ON p.id = ssi.product_id
        WHERE ss.template_id = :id
        ORDER BY ss.sort_order, ss.id, ssi.sort_order, ssi.id
    """), {'id': template_id}).mappings().all()
    locs = conn.execute(text("""
        SELECT stl.location_id, stl.days, stl.repeat_every, stl.start_date,
               COALESCE(l.location_name, stl.location_id) AS location_name, l.abbreviation
        FROM sheet_template_locations stl
        LEFT JOIN locations l ON l.store_guid::text = stl.location_id
        WHERE stl.template_id = :id
          AND (CAST(:loc AS text) IS NULL OR stl.location_id = :loc)
        ORDER BY COALESCE(l.location_name, stl.location_id)
    """), {'id': template_id, 'loc': location_id}).mappings().all()

    pids = sorted({r['product_id'] for r in lines})
    loc_ids = [l['location_id'] for l in locs]
    pars, own, active = {}, {}, {}
    if pids and loc_ids:
        for r in conn.execute(text("""
            SELECT product_id, location_id, day_of_week,
                   override_qty, override_unit_id, recommended_qty, recommended_unit_id
            FROM product_par_levels
            WHERE product_id = ANY(:pids) AND location_id = ANY(:locs)
        """), {'pids': pids, 'locs': loc_ids}).mappings():
            pars[(r['product_id'], r['location_id'], r['day_of_week'])] = r
        for r in conn.execute(text("""
            SELECT lvi.location_id, lvi.product_id, vi.vendor_code, vi.packaging,
                   (COALESCE(v.is_commissary, FALSE) OR v.name ILIKE '%commissary%') AS is_commissary
            FROM location_vendor_items lvi
            JOIN vendor_items vi ON vi.id = lvi.vendor_item_id
            LEFT JOIN vendors v ON v.id = vi.vendor_id
            WHERE lvi.location_id = ANY(:locs) AND lvi.product_id = ANY(:pids)
        """), {'pids': pids, 'locs': loc_ids}).mappings():
            own[(r['location_id'], r['product_id'])] = r
    if pids:
        for r in conn.execute(text("""
            SELECT DISTINCT ON (vi.product_id) vi.product_id, vi.vendor_code, vi.packaging,
                   (COALESCE(v.is_commissary, FALSE) OR v.name ILIKE '%commissary%') AS is_commissary
            FROM vendor_items vi LEFT JOIN vendors v ON v.id = vi.vendor_id
            WHERE vi.active AND vi.product_id = ANY(:pids)
            ORDER BY vi.product_id, vi.id DESC
        """), {'pids': pids}).mappings():
            active[r['product_id']] = r

    # count units per line, in template order; the base unit when the line has none
    def _id_list(v):     # an int[] as a list, keeping its order (drivers may hand back '{3,1}')
        if isinstance(v, str):
            v = [x for x in v.strip('{}').split(',') if x.strip()]
        return [int(x) for x in (v or [])]
    lines = [dict(r, unit_ids=_id_list(r['unit_ids']) or [r['base_unit_id']]) for r in lines]
    unit_ids = {u for r in lines for u in r['unit_ids'] if u}
    for p in pars.values():
        unit_ids.update(u for u in (p['override_unit_id'], p['recommended_unit_id']) if u)
    base_ids = {r['base_unit_id'] for r in lines if r['base_unit_id']}
    conv = load_conversion_map(conn, pids, list(unit_ids), list(base_ids)) if pids else {}
    unit_names = {}
    if unit_ids:
        for r in conn.execute(text("SELECT id, name FROM units WHERE id = ANY(:ids)"),
                              {'ids': list(unit_ids)}):
            unit_names[r.id] = r.name

    def par_for(line, loc_id, d):
        """(qty, unit_id) of the store's par for the weekday, else its every-day par; manual over recommended."""
        p = pars.get((line['product_id'], loc_id, d)) if d is not None else None
        p = p or pars.get((line['product_id'], loc_id, None))
        if not p:
            return None, None
        if p['override_qty'] is not None:
            return p['override_qty'], p['override_unit_id']
        return p['recommended_qty'], p['recommended_unit_id']

    def unit_rows(line, loc_id, d):
        """
        The line's count units in print order, and the par text for the first one.
        The par's unit comes first when the line counts in it (par shown as is);
        otherwise the par is converted into the first count unit, or printed with
        its own unit name when it doesn't convert.
        """
        units = list(line['unit_ids'])
        qty, punit = par_for(line, loc_id, d)
        if qty is None:
            return units, ''
        if punit in units:
            units.remove(punit)
            return [punit] + units, _fmt_qty(qty)
        if not punit:
            return units, _fmt_qty(qty)
        f_par = base_factor(conv, punit, line['base_unit_id'], line['product_id'])
        f_cnt = base_factor(conv, units[0], line['base_unit_id'], line['product_id'])
        if f_par and f_cnt:
            return units, _fmt_qty(float(qty) * f_par / f_cnt)
        return units, f"{_fmt_qty(qty)} {unit_names.get(punit, '')}".strip()

    def rows_for(loc_id, d):
        rows, last, coded = [], None, 0
        for line in lines:
            if line['section_id'] != last:
                rows.append({'kind': 'section', 'name': line['section_name'] or ''})
                last = line['section_id']
            vi = own.get((loc_id, line['product_id'])) or active.get(line['product_id'])
            code = pack = ''
            if vi and not vi['is_commissary']:
                code, pack = (vi['vendor_code'] or ''), (vi['packaging'] or '')
                coded += 1 if code else 0
            units, par = unit_rows(line, loc_id, d)
            rows.append({'kind': 'item', 'name': line['product_name'],
                         'unit': unit_names.get(units[0], ''),
                         'par': par, 'pack': pack, 'code': code})
            # one more row (its own O/H box) per extra count unit
            for u in units[1:]:
                rows.append({'kind': 'unit', 'unit': unit_names.get(u, '')})
        # PACK / CODE columns for vendor sheets: most lines ordered from an outside vendor
        return rows, bool(lines) and coded * 2 >= len(lines)

    pages = []
    for l in locs:
        days = _days_list(l['days'])
        if l['repeat_every'] and l['start_date']:
            sd = l['start_date'] if isinstance(l['start_date'], date) else date.fromisoformat(str(l['start_date'])[:10])
            wd = (sd.weekday() + 1) % 7
            sched = [(wd, f"every {l['repeat_every']} days from {sd.month}/{sd.day}")]
        elif days:
            sched = [(d, None) for d in days]
        else:
            sched = [(None, 'no count days set')]
        for d, note in sched:
            if day is not None and d != day:
                continue
            rows, has_code = rows_for(l['location_id'], d)
            pages.append({
                'location_name': l['location_name'], 'abbreviation': l['abbreviation'],
                'day_label': DAY_ABBR[d] if d is not None else '',
                'day_name': DAY_FULL[d] if d is not None else '', 'schedule_note': note,
                'show_codes': has_code, 'rows': rows,
            })
    now = datetime.now(ZoneInfo(os.environ.get('STORE_TIMEZONE', 'America/New_York')))
    return {'template_name': tmpl['name'], 'pages': pages,
            'printed_at': f'{now.month}/{now.day}/{now.year % 100:02d}'}


@bp.route('/sheet-templates/<int:template_id>/print', methods=['GET'])
@staff_required
def print_sheet_template(template_id):
    """The template as printable count sheets (PDF), a page per store and count day."""
    roles = g.user.get('roles', [])
    location_id = request.args.get('location_id') or None
    day = request.args.get('day')
    day = int(day) if day not in (None, '') and str(day).isdigit() and 0 <= int(day) <= 6 else None
    with get_engine().connect() as conn:
        if 'admin' not in roles:
            own_loc = _get_user_location(conn)
            if not own_loc:
                return jsonify({'error': 'No store for this login'}), 403
            location_id = own_loc
        data = _print_data(conn, template_id, location_id, day)
    if data is None:
        return jsonify({'error': 'Template not found'}), 404
    from features.order_sheets.order_sheet_print_pdf import build_template_print_pdf
    pdf = build_template_print_pdf(data)
    name = ''.join(ch if ch.isalnum() else '-' for ch in data['template_name']).strip('-').lower()
    return send_file(io.BytesIO(pdf), mimetype='application/pdf', as_attachment=False,
                     download_name=f'{name or "template"}.pdf')


@bp.route('/sheet-templates/<int:template_id>/duplicate', methods=['POST'])
@admin_required
def duplicate_sheet_template(template_id):
    """Duplicate a sheet template with all sections, items and count units."""
    try:
        with get_engine().begin() as conn:
            # Get source template
            source = conn.execute(text("""
                SELECT name, notes, is_commissary FROM sheet_templates WHERE id = :id
            """), {'id': template_id}).fetchone()

            if not source:
                return jsonify({'error': 'Template not found'}), 404

            # Create new template
            new_tmpl = conn.execute(text("""
                INSERT INTO sheet_templates (name, notes, is_commissary, active, created_by)
                VALUES (:name, :notes, :is_commissary, TRUE, :created_by)
                RETURNING id
            """), {
                'name':          f'Copy of {source.name}',
                'notes':         source.notes,
                'is_commissary': source.is_commissary,
                'created_by':    g.user.get('email'),
            }).fetchone().id

            # Get source sections
            sections = conn.execute(text("""
                SELECT id, name, sort_order FROM sheet_sections
                WHERE template_id = :id ORDER BY sort_order
            """), {'id': template_id}).fetchall()

            for section in sections:
                # Create new section
                new_section = conn.execute(text("""
                    INSERT INTO sheet_sections (template_id, name, sort_order)
                    VALUES (:template_id, :name, :sort_order)
                    RETURNING id
                """), {
                    'template_id': new_tmpl,
                    'name':        section.name,
                    'sort_order':  section.sort_order,
                }).fetchone().id

                # Get source items
                items = conn.execute(text("""
                    SELECT id, product_id, sort_order FROM sheet_section_items
                    WHERE section_id = :id ORDER BY sort_order
                """), {'id': section.id}).fetchall()

                for item in items:
                    # Create new item
                    new_item = conn.execute(text("""
                        INSERT INTO sheet_section_items (section_id, product_id, sort_order)
                        VALUES (:section_id, :product_id, :sort_order)
                        RETURNING id
                    """), {
                        'section_id': new_section,
                        'product_id': item.product_id,
                        'sort_order': item.sort_order,
                    }).fetchone().id

                    # Copy count units
                    units = conn.execute(text("""
                        SELECT unit_id, sort_order FROM sheet_section_item_units
                        WHERE item_id = :id ORDER BY sort_order
                    """), {'id': item.id}).fetchall()

                    for unit in units:
                        conn.execute(text("""
                            INSERT INTO sheet_section_item_units (item_id, unit_id, sort_order)
                            VALUES (:item_id, :unit_id, :sort_order)
                        """), {
                            'item_id':    new_item,
                            'unit_id':    unit.unit_id,
                            'sort_order': unit.sort_order,
                        })

            # Copy location assignments
            conn.execute(text("""
                INSERT INTO sheet_template_locations (template_id, location_id, days, repeat_every, start_date)
                SELECT :new_id, location_id, days, repeat_every, start_date FROM sheet_template_locations
                WHERE template_id = :old_id
            """), {'new_id': new_tmpl, 'old_id': template_id})

        return jsonify({'id': new_tmpl}), 201
    except Exception as e:
        if 'unique' in str(e).lower() or 'duplicate' in str(e).lower():
            return jsonify({'error': 'A template with that name already exists. Rename the original first.'}), 409
        logger.error(f'duplicate_sheet_template: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-templates/<int:template_id>/toggle-active', methods=['POST'])
@admin_required
def toggle_template_active(template_id):
    """Toggle a sheet template active/inactive."""
    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                UPDATE sheet_templates SET
                    active     = NOT active,
                    updated_at = NOW()
                WHERE id = :id
                RETURNING active
            """), {'id': template_id})
            new_active = result.fetchone().active
        return jsonify({'status': 'ok', 'active': new_active})
    except Exception as e:
        logger.error(f'toggle_template_active: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-templates/<int:template_id>', methods=['PUT'])
@admin_required
def update_sheet_template(template_id):
    data = request.get_json(force=True)
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                UPDATE sheet_templates SET
                    name          = COALESCE(:name, name),
                    notes         = :notes,
                    active        = COALESCE(:active, active),
                    is_commissary = COALESCE(:is_commissary, is_commissary),
                    updated_at    = NOW()
                WHERE id = :id
            """), {
                'id':            template_id,
                'name':          data.get('name'),
                'notes':         data.get('notes'),
                'active':        data.get('active'),
                'is_commissary': data.get('is_commissary'),
            })
        return jsonify({'status': 'ok'})
    except Exception as e:
        if 'unique' in str(e).lower() or 'duplicate' in str(e).lower():
            return jsonify({'error': f'A template with that name already exists.'}), 409
        logger.error(f'update_sheet_template: {e}')
        return jsonify({'error': str(e)}), 500


# =============================================================================
# Template location assignment
# =============================================================================

@bp.route('/sheet-templates/<int:template_id>/locations', methods=['POST'])
@admin_required
def assign_template_location(template_id):
    data        = request.get_json(force=True)
    location_id = data.get('location_id')
    if not location_id:
        return jsonify({'error': 'location_id is required'}), 400

    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                INSERT INTO sheet_template_locations (template_id, location_id)
                VALUES (:template_id, :location_id)
                ON CONFLICT DO NOTHING
            """), {'template_id': template_id, 'location_id': location_id})
        return jsonify({'status': 'ok'}), 201
    except Exception as e:
        logger.error(f'assign_template_location: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-templates/<int:template_id>/locations/<location_id>', methods=['DELETE'])
@admin_required
def unassign_template_location(template_id, location_id):
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                DELETE FROM sheet_template_locations
                WHERE template_id = :template_id
                AND location_id   = :location_id
            """), {'template_id': template_id, 'location_id': location_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'unassign_template_location: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-templates/<int:template_id>/locations/<location_id>', methods=['PUT'])
@admin_required
def set_template_location_days(template_id, location_id):
    """
    How often a store counts this template. Either:
      {"days": [0..6]}                                weekly on these weekdays (0 = Sunday);
                                                      no days = not assigned (row removed)
      {"repeat_every": 14 | 28, "start_date": "YYYY-MM-DD"}
                                                      every 14 / 28 days from start_date
    """
    data = request.get_json(force=True) or {}
    repeat = data.get('repeat_every')
    start = None
    if repeat not in (None, ''):
        try:
            repeat = int(repeat)
        except (TypeError, ValueError):
            repeat = None
        if repeat not in REPEATS:
            return jsonify({'error': 'repeat_every must be 14 or 28'}), 400
        try:
            start = date.fromisoformat(str(data.get('start_date') or '')[:10])
        except ValueError:
            return jsonify({'error': 'Pick a starting date'}), 400
        days = [(start.weekday() + 1) % 7]
    else:
        repeat = None
        days = data.get('days')
        if not isinstance(days, list):
            return jsonify({'error': 'days must be a list of weekdays (0 = Sunday ... 6 = Saturday)'}), 400
        try:
            days = sorted({int(d) for d in days})
        except (TypeError, ValueError):
            return jsonify({'error': 'days must be whole numbers 0-6'}), 400
        if any(d not in ALL_DAYS for d in days):
            return jsonify({'error': 'days must be whole numbers 0-6 (0 = Sunday)'}), 400

    try:
        with get_engine().begin() as conn:
            exists = conn.execute(text("SELECT 1 FROM sheet_templates WHERE id = :id"),
                                  {'id': template_id}).fetchone()
            if not exists:
                return jsonify({'error': 'Template not found'}), 404
            if not days:
                conn.execute(text("""
                    DELETE FROM sheet_template_locations
                    WHERE template_id = :template_id AND location_id = :location_id
                """), {'template_id': template_id, 'location_id': location_id})
            else:
                known = conn.execute(text(
                    "SELECT 1 FROM locations WHERE store_guid::text = :location_id"),
                    {'location_id': location_id}).fetchone()
                if not known:
                    return jsonify({'error': 'Unknown location'}), 400
                conn.execute(text("""
                    INSERT INTO sheet_template_locations (template_id, location_id, days, repeat_every, start_date)
                    VALUES (:template_id, :location_id, CAST(:days AS smallint[]), :repeat, :start)
                    ON CONFLICT (template_id, location_id) DO UPDATE SET
                        days = EXCLUDED.days, repeat_every = EXCLUDED.repeat_every,
                        start_date = EXCLUDED.start_date
                """), {'template_id': template_id, 'location_id': location_id,
                       'days': '{' + ','.join(str(d) for d in days) + '}',
                       'repeat': repeat, 'start': start.isoformat() if start else None})
        return jsonify(_location_out({'location_id': location_id, 'days': days, 'repeat_every': repeat,
                                      'start_date': start}) | {'assigned': bool(days)})
    except Exception as e:
        logger.error(f'set_template_location_days: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-templates/<int:template_id>/additional/<location_id>', methods=['PUT'])
@admin_required
def set_template_additional(template_id, location_id):
    """
    {"on": true|false}: the store may (or may no longer) pick this template as an
    additional order list on Unscheduled Order. Independent of its count days: a
    template can be counted on days, be an additional list only, or both.
    """
    on = bool((request.get_json(force=True) or {}).get('on'))
    try:
        with get_engine().begin() as conn:
            if not conn.execute(text("SELECT 1 FROM sheet_templates WHERE id = :id"), {'id': template_id}).fetchone():
                return jsonify({'error': 'Template not found'}), 404
            if on:
                if not conn.execute(text("SELECT 1 FROM locations WHERE store_guid::text = :l"),
                                    {'l': location_id}).fetchone():
                    return jsonify({'error': 'Unknown location'}), 400
                conn.execute(text("""
                    INSERT INTO sheet_template_additional_locations (template_id, location_id, created_by)
                    VALUES (:t, :l, :by) ON CONFLICT DO NOTHING
                """), {'t': template_id, 'l': location_id, 'by': g.user.get('email')})
            else:
                conn.execute(text("""
                    DELETE FROM sheet_template_additional_locations WHERE template_id = :t AND location_id = :l
                """), {'t': template_id, 'l': location_id})
        return jsonify({'location_id': location_id, 'on': on})
    except Exception as e:
        logger.error(f'set_template_additional: {e}')
        return jsonify({'error': str(e)}), 500


# =============================================================================
# Sheet Sections
# =============================================================================

@bp.route('/sheet-sections', methods=['POST'])
@admin_required
def create_sheet_section():
    data        = request.get_json(force=True)
    template_id = data.get('template_id')
    name        = (data.get('name') or '').strip()

    if not template_id:
        return jsonify({'error': 'template_id is required'}), 400
    if not name:
        return jsonify({'error': 'name is required'}), 400

    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                INSERT INTO sheet_sections (template_id, name, sort_order)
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
        logger.error(f'create_sheet_section: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-sections/<int:section_id>', methods=['PUT'])
@admin_required
def update_sheet_section(section_id):
    data = request.get_json(force=True)
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                UPDATE sheet_sections SET
                    name       = COALESCE(:name, name),
                    sort_order = COALESCE(:sort_order, sort_order)
                WHERE id = :id
            """), {
                'id':         section_id,
                'name':       data.get('name'),
                'sort_order': data.get('sort_order'),
            })
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'update_sheet_section: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-sections/<int:section_id>', methods=['DELETE'])
@admin_required
def delete_sheet_section(section_id):
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                DELETE FROM sheet_sections WHERE id = :id
            """), {'id': section_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'delete_sheet_section: {e}')
        return jsonify({'error': str(e)}), 500


# =============================================================================
# Sheet Section Items
# =============================================================================

@bp.route('/sheet-sections/<int:section_id>/items', methods=['POST'])
@admin_required
def add_section_item(section_id):
    data       = request.get_json(force=True)
    product_id = data.get('product_id')

    if not product_id:
        return jsonify({'error': 'product_id is required'}), 400

    try:
        with get_engine().begin() as conn:
            result = conn.execute(text("""
                INSERT INTO sheet_section_items (section_id, product_id, sort_order)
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
        logger.error(f'add_section_item: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-section-items/<int:item_id>/units', methods=['POST'])
@admin_required
def add_section_item_unit(item_id):
    """Add a count unit to a section item."""
    data    = request.get_json(force=True)
    unit_id = data.get('unit_id')

    if not unit_id:
        return jsonify({'error': 'unit_id is required'}), 400

    try:
        with get_engine().begin() as conn:
            item = conn.execute(text("""
                SELECT product_id FROM sheet_section_items WHERE id = :id
            """), {'id': item_id}).fetchone()
            if not item:
                return jsonify({'error': 'Template item not found'}), 404
            if not has_base_conversion(conn, item.product_id, int(unit_id)):
                return jsonify({'error': 'This unit has no conversion to the product\'s base unit. '
                                         'Add the conversion on the product first.'}), 400
            result = conn.execute(text("""
                INSERT INTO sheet_section_item_units (item_id, unit_id, sort_order)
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
        logger.error(f'add_section_item_unit: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-section-item-units/<int:unit_id>', methods=['DELETE'])
@admin_required
def remove_section_item_unit(unit_id):
    """Remove a count unit from a section item."""
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                DELETE FROM sheet_section_item_units WHERE id = :id
            """), {'id': unit_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'remove_section_item_unit: {e}')
        return jsonify({'error': str(e)}), 500


@bp.route('/sheet-section-items/<int:item_id>', methods=['DELETE'])
@admin_required
def remove_section_item(item_id):
    try:
        with get_engine().begin() as conn:
            conn.execute(text("""
                DELETE FROM sheet_section_items WHERE id = :id
            """), {'id': item_id})
        return jsonify({'status': 'ok'})
    except Exception as e:
        logger.error(f'remove_section_item: {e}')
        return jsonify({'error': str(e)}), 500
