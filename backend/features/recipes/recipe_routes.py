# =============================================================================
# backend/features/recipes/recipe_routes.py
# =============================================================================
# Recipes: building blocks (sauces, prep, what the commissary makes) that
# mapping rules and other recipes point to. Admins only.
#
# A recipe has VERSIONS. Editing works on a DRAFT (one per recipe); publishing
# the draft gives it a start date (default today; any earlier date = backdated):
#   - the version that was current before ends the day before
#   - a version starting the SAME day is replaced: a correction (it stays in
#     the history as "replaced", and reports use the new one)
# Reports are calculated live, so a backdated change shows in every report
# pulled afterwards. The publish preview shows what it changes first.
# Every change is written to recipe_change_log.
#
# Lines: a product (stored as base quantity + the unit it was entered in; the
# unit must convert to the product's base unit by one direct conversion) or a
# sub-recipe (quantity + a unit that is one of its yields, or converts to one).
# A line brought in by the import that could not be used (product not in
# SupplyTrain, unknown unit, no conversion) keeps its note; the editor sends it
# back with "unresolved": true until someone fixes it, and it is stored as it was.
# The page has no usage preview (user, 2026-12-09); the preview endpoints stay
# for later use.
#
# Endpoints in this file:
#   GET    /api/recipes                          list_recipes       ?q= &tag= &makes=1
#   GET    /api/recipes/tags                     list_recipe_tags
#   GET    /api/recipes/line-options             line_options       ?q= (products + recipes to add as a line)
#                                                                   &product_ids= &recipe_ids= (unit choices of
#                                                                   lines already on a recipe)
#   GET    /api/recipes/<id>                     get_recipe         versions, lines, used in
#   POST   /api/recipes                          create_recipe      (+ its first draft)
#   PUT    /api/recipes/<id>                     update_recipe      name, tags, notes, makes, active
#   PUT    /api/recipes/<id>/draft               save_recipe_draft  yield, alternate yields, lines
#   DELETE /api/recipes/<id>/draft               delete_recipe_draft
#   POST   /api/recipes/<id>/draft/preview       preview_recipe_draft   what publishing would change
#   POST   /api/recipes/<id>/draft/publish       publish_recipe_draft   {effective_from}
#   PUT    /api/recipes/versions/<vid>/dates     change_version_dates   {effective_from, preview?}
#   GET    /api/recipes/<id>/log                 get_recipe_log
# =============================================================================

import logging
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text

from core.auth import admin_required
from core.database import get_engine
from core.units import load_unit_choices
from features.recipes.recipe_service import (
    LineError, DateError, check_product_line, check_recipe_line, uses_recipe, place_new, move_start, log, ONE_DAY)

logger = logging.getLogger(__name__)

bp = Blueprint('recipe_routes', __name__, url_prefix='/api')

STORE_TZ = os.environ.get('STORE_TIMEZONE', 'America/New_York')


def _today():
    return datetime.now(ZoneInfo(STORE_TZ)).date()


def _who():
    return g.user.get('email')


def _day(v, default=None):
    if not v:
        return default
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


# =============================================================================
# List / detail
# =============================================================================

@bp.route('/recipes', methods=['GET'])
@admin_required
def list_recipes():
    q = (request.args.get('q') or '').strip()
    tag = (request.args.get('tag') or '').strip()
    where, params = ['TRUE'], {}
    if q:
        where.append('lower(r.name) LIKE :q')
        params['q'] = f'%{q.lower()}%'
    if tag:
        where.append(':tag = ANY(r.tags)')
        params['tag'] = tag
    if request.args.get('makes') == '1':
        where.append('r.makes_product_id IS NOT NULL')
    with get_engine().connect() as conn:
        rows = conn.execute(text(f"""
            SELECT r.id, r.name, r.tags, r.active, r.makes_product_id, p.name AS makes_product,
                   v.id AS version_id, v.version_no, v.effective_from, v.yield_qty, u.name AS yield_unit,
                   (SELECT count(*) FROM recipe_lines l WHERE l.version_id = v.id) AS line_count,
                   EXISTS (SELECT 1 FROM recipe_versions d WHERE d.recipe_id = r.id AND d.status = 'draft') AS has_draft,
                   (SELECT count(*) FROM recipe_lines l WHERE l.version_id = v.id AND l.note IS NOT NULL) AS lines_to_fix,
                   (SELECT count(DISTINCT rl.rule_id) FROM toast_map_rule_lines rl JOIN toast_map_rules ru ON ru.id = rl.rule_id
                     WHERE rl.recipe_id = r.id AND (ru.effective_to IS NULL OR ru.effective_to >= CURRENT_DATE)) AS mapping_count,
                   (SELECT count(DISTINCT vv.recipe_id) FROM recipe_lines l JOIN recipe_versions vv ON vv.id = l.version_id
                     WHERE l.sub_recipe_id = r.id AND vv.status = 'published'
                       AND (vv.effective_to IS NULL OR vv.effective_to >= CURRENT_DATE)) AS used_by_recipes
            FROM recipes r
            LEFT JOIN products p ON p.id = r.makes_product_id
            LEFT JOIN recipe_versions v ON v.recipe_id = r.id AND v.status = 'published'
                  AND v.effective_from <= CURRENT_DATE AND (v.effective_to IS NULL OR v.effective_to >= CURRENT_DATE)
            LEFT JOIN units u ON u.id = v.yield_unit_id
            WHERE {' AND '.join(where)}
            ORDER BY lower(r.name)
        """), params).mappings().all()
    return jsonify({'recipes': [dict(r) for r in rows]})


@bp.route('/recipes/tags', methods=['GET'])
@admin_required
def list_recipe_tags():
    with get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT t AS tag, count(*) AS recipes FROM recipes, unnest(tags) t GROUP BY t ORDER BY lower(t)
        """)).mappings().all()
    return jsonify({'tags': [dict(r) for r in rows]})


def _recipe_unit_choices(conn, recipe_ids):
    """{recipe_id: [{id, name, is_yield}]}: the yield units of the recipe's current version (or
    its draft when it has none), plus every unit with a global conversion to one of them."""
    if not recipe_ids:
        return {}
    rows = conn.execute(text("""
        WITH v AS (
            SELECT DISTINCT ON (recipe_id) recipe_id, id, yield_unit_id FROM recipe_versions
            WHERE recipe_id = ANY(:ids) AND (status = 'draft' OR (status = 'published'
                  AND effective_from <= CURRENT_DATE AND (effective_to IS NULL OR effective_to >= CURRENT_DATE)))
            ORDER BY recipe_id, (status = 'published') DESC
        ), y AS (
            SELECT recipe_id, yield_unit_id AS unit_id FROM v
            UNION SELECT v.recipe_id, ry.unit_id FROM v JOIN recipe_yields ry ON ry.version_id = v.id
        ), c AS (
            SELECT recipe_id, unit_id, TRUE AS is_yield FROM y
            UNION
            SELECT y.recipe_id, CASE WHEN uc.from_unit_id = y.unit_id THEN uc.to_unit_id ELSE uc.from_unit_id END, FALSE
            FROM y JOIN unit_conversions uc
              ON (uc.from_unit_id = y.unit_id OR uc.to_unit_id = y.unit_id)
             AND uc.product_id IS NULL AND uc.conversion > 0
        )
        SELECT c.recipe_id, u.id, u.name, bool_or(c.is_yield) AS is_yield
        FROM c JOIN units u ON u.id = c.unit_id AND u.active
        GROUP BY c.recipe_id, u.id, u.name
        ORDER BY c.recipe_id, bool_or(c.is_yield) DESC, u.name
    """), {'ids': list(recipe_ids)}).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r.recipe_id, []).append({'id': r.id, 'name': r.name, 'is_yield': bool(r.is_yield)})
    return out


def _ids(arg):
    out = []
    for x in (request.args.get(arg) or '').split(','):
        x = x.strip()
        if x.isdigit():
            out.append(int(x))
    return out


@bp.route('/recipes/line-options', methods=['GET'])
@admin_required
def line_options():
    """What can go on a recipe line: products (active) and recipes matching q, each with the
    units it can be entered in. product_ids / recipe_ids: unit choices for lines already there."""
    q = (request.args.get('q') or '').strip().lower()
    pids, rids = _ids('product_ids'), _ids('recipe_ids')
    with get_engine().connect() as conn:
        products, recipes = [], []
        if q:
            products = [dict(r) for r in conn.execute(text("""
                SELECT p.id, p.name, p.base_unit_id, u.name AS base_unit FROM products p
                LEFT JOIN units u ON u.id = p.base_unit_id
                WHERE p.active AND lower(p.name) LIKE :q ORDER BY (lower(p.name) LIKE :s) DESC, lower(p.name) LIMIT 15
            """), {'q': f'%{q}%', 's': f'{q}%'}).mappings().all()]
            recipes = [dict(r) for r in conn.execute(text("""
                SELECT r.id, r.name FROM recipes r
                WHERE r.active AND lower(r.name) LIKE :q
                  AND EXISTS (SELECT 1 FROM recipe_versions v WHERE v.recipe_id = r.id)
                ORDER BY (lower(r.name) LIKE :s) DESC, lower(r.name) LIMIT 10
            """), {'q': f'%{q}%', 's': f'{q}%'}).mappings().all()]
        pu = load_unit_choices(conn, [p['id'] for p in products] + pids)
        ru = _recipe_unit_choices(conn, [r['id'] for r in recipes] + rids)
    return jsonify({
        'products': [{**p, 'kind': 'product', 'units': pu.get(p['id'], [])} for p in products],
        'recipes': [{**r, 'kind': 'recipe', 'units': ru.get(r['id'], [])} for r in recipes],
        'product_units': {str(k): v for k, v in pu.items() if k in pids},
        'recipe_units': {str(k): v for k, v in ru.items() if k in rids},
    })


def _version_detail(conn, vid):
    v = conn.execute(text("""
        SELECT v.id, v.version_no, v.status, v.effective_from, v.effective_to, v.yield_qty, v.yield_unit_id,
               u.name AS yield_unit, v.notes, v.created_by, v.created_at, v.published_by, v.published_at
        FROM recipe_versions v JOIN units u ON u.id = v.yield_unit_id WHERE v.id = :v
    """), {'v': vid}).mappings().fetchone()
    out = dict(v)
    out['alt_yields'] = [dict(r) for r in conn.execute(text("""
        SELECT y.qty, y.unit_id, u.name AS unit FROM recipe_yields y JOIN units u ON u.id = y.unit_id
        WHERE y.version_id = :v ORDER BY u.name
    """), {'v': vid}).mappings().all()]
    out['lines'] = [dict(r) for r in conn.execute(text("""
        SELECT l.id, l.position, l.product_id, p.name AS product_name, l.sub_recipe_id, r.name AS sub_recipe_name,
               l.entered_quantity, l.entered_unit_id, eu.name AS entered_unit,
               l.base_quantity, l.base_unit_id, bu.name AS base_unit, l.note
        FROM recipe_lines l
        LEFT JOIN products p ON p.id = l.product_id
        LEFT JOIN recipes  r ON r.id = l.sub_recipe_id
        LEFT JOIN units   eu ON eu.id = l.entered_unit_id
        LEFT JOIN units   bu ON bu.id = l.base_unit_id
        WHERE l.version_id = :v ORDER BY l.position, l.id
    """), {'v': vid}).mappings().all()]
    return out


@bp.route('/recipes/<int:recipe_id>', methods=['GET'])
@admin_required
def get_recipe(recipe_id):
    with get_engine().connect() as conn:
        r = conn.execute(text("""
            SELECT r.id, r.name, r.tags, r.active, r.notes, r.makes_product_id, p.name AS makes_product,
                   p.base_unit_id AS makes_base_unit_id, r.source_ref, r.created_by, r.created_at, r.updated_at
            FROM recipes r LEFT JOIN products p ON p.id = r.makes_product_id WHERE r.id = :id
        """), {'id': recipe_id}).mappings().fetchone()
        if not r:
            return jsonify({'error': 'Recipe not found'}), 404
        vids = [x.id for x in conn.execute(text("""
            SELECT id FROM recipe_versions WHERE recipe_id = :id
            ORDER BY (status = 'draft') DESC, effective_from DESC NULLS FIRST, version_no DESC
        """), {'id': recipe_id}).fetchall()]
        versions = [_version_detail(conn, v) for v in vids]
        today = _today()
        current = next((v for v in versions if v['status'] == 'published' and v['effective_from'] <= today
                        and (v['effective_to'] is None or v['effective_to'] >= today)), None)
        used_by = [dict(x) for x in conn.execute(text("""
            SELECT DISTINCT rr.id, rr.name FROM recipe_lines l
            JOIN recipe_versions v ON v.id = l.version_id JOIN recipes rr ON rr.id = v.recipe_id
            WHERE l.sub_recipe_id = :id AND v.status = 'published'
              AND (v.effective_to IS NULL OR v.effective_to >= CURRENT_DATE)
            ORDER BY rr.name
        """), {'id': recipe_id}).mappings().all()]
        mappings = [dict(x) for x in conn.execute(text("""
            SELECT DISTINCT ru.id AS rule_id, ru.toast_guid::text AS toast_guid, e.name AS toast_name,
                   ru.context_type, ru.applies_to, ru.effective_from, ru.effective_to
            FROM toast_map_rule_lines rl JOIN toast_map_rules ru ON ru.id = rl.rule_id
            LEFT JOIN LATERAL (SELECT name FROM toast_menu_entities WHERE guid = ru.toast_guid
                               ORDER BY on_menu DESC LIMIT 1) e ON TRUE
            WHERE rl.recipe_id = :id AND (ru.effective_to IS NULL OR ru.effective_to >= CURRENT_DATE)
            ORDER BY e.name
        """), {'id': recipe_id}).mappings().all()]
    out = dict(r)
    out['versions'] = versions
    out['current_version_id'] = current['id'] if current else None
    out['draft'] = next((v for v in versions if v['status'] == 'draft'), None)
    out['used_by_recipes'] = used_by
    out['used_by_mappings'] = mappings
    return jsonify(out)


# =============================================================================
# Create / update
# =============================================================================

def _check_lines(conn, recipe_id, lines, errors):
    """Validate and normalise draft lines. Returns rows to insert."""
    out = []
    for n, l in enumerate(lines or []):
        pid, sid = l.get('product_id'), l.get('sub_recipe_id')
        try:
            qty = float(l.get('quantity'))
        except (TypeError, ValueError):
            errors.append(f'Line {n + 1}: quantity is missing'); continue
        uid = l.get('unit_id')
        if l.get('unresolved') and (l.get('note') or '').strip():
            # an imported line nobody has fixed yet: kept exactly as it was, with its note
            out.append({'p': n, 'pid': int(pid) if pid else None, 'sid': int(sid) if sid else None, 'q': qty,
                        'u': uid, 'bq': None, 'bu': None, 'note': l['note'].strip()})
            continue
        try:
            if pid and sid:
                raise LineError(f'Line {n + 1}: a product or a recipe, not both')
            if pid:
                bq, bu = check_product_line(conn, int(pid), qty, uid)
                out.append({'p': n, 'pid': int(pid), 'sid': None, 'q': qty, 'u': uid, 'bq': bq, 'bu': bu, 'note': None})
            elif sid:
                sid = int(sid)
                if recipe_id and (sid == recipe_id or uses_recipe(conn, sid, recipe_id)):
                    raise LineError(f'Line {n + 1}: that recipe uses this one, so it cannot be used here')
                check_recipe_line(conn, sid, uid)
                out.append({'p': n, 'pid': None, 'sid': sid, 'q': qty, 'u': uid, 'bq': None, 'bu': None, 'note': None})
            else:
                raise LineError(f'Line {n + 1}: pick a product or a recipe')
        except LineError as e:
            errors.append(str(e))
    return out


def _check_yield(conn, data, makes_product_id, errors):
    try:
        yq = float(data.get('yield_qty'))
        if yq <= 0:
            raise ValueError
    except (TypeError, ValueError):
        errors.append('Yield must be more than 0'); return None
    yu = data.get('yield_unit_id')
    if not yu:
        errors.append('Pick the yield unit'); return None
    alts = []
    for a in data.get('alt_yields') or []:
        try:
            q = float(a.get('qty'))
        except (TypeError, ValueError):
            continue
        if q > 0 and a.get('unit_id') and int(a['unit_id']) != int(yu):
            alts.append((q, int(a['unit_id'])))
    if makes_product_id:
        # the commissary view divides product usage by the yield: some yield must be the product's unit
        try:
            ok = False
            for q, u in [(yq, int(yu))] + alts:
                try:
                    check_product_line(conn, makes_product_id, q, u)
                    ok = True
                    break
                except LineError:
                    pass
            if not ok:
                raise LineError("The yield must be in a unit that converts to the product this recipe makes "
                                "(its base unit or one with a conversion)")
        except LineError as e:
            errors.append(str(e))
    return yq, int(yu), alts


@bp.route('/recipes', methods=['POST'])
@admin_required
def create_recipe():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Name is required'}), 400
    makes = data.get('makes_product_id') or None
    errors = []
    with get_engine().begin() as conn:
        if makes and conn.execute(text("SELECT 1 FROM recipes WHERE makes_product_id = :p"), {'p': makes}).fetchone():
            return jsonify({'error': 'Another recipe already makes that product'}), 400
        y = _check_yield(conn, data, makes, errors)
        lines = _check_lines(conn, None, data.get('lines'), errors)
        if errors:
            return jsonify({'error': 'Please fix the lines', 'errors': errors}), 400
        rid = conn.execute(text("""
            INSERT INTO recipes (name, makes_product_id, tags, notes, created_by)
            VALUES (:n, :m, CAST(:t AS text[]), :notes, :w) RETURNING id
        """), {'n': name, 'm': makes, 't': [t.strip() for t in data.get('tags') or [] if t.strip()],
               'notes': data.get('notes'), 'w': _who()}).scalar()
        vid = _insert_draft(conn, rid, 1, y, lines, data.get('version_notes'))
        log(conn, _who(), 'recipe', rid, 'created', f'Created {name} (draft)', {'version_id': vid})
    return jsonify({'id': rid, 'draft_version_id': vid}), 201


def _insert_draft(conn, rid, version_no, y, lines, notes):
    yq, yu, alts = y
    vid = conn.execute(text("""
        INSERT INTO recipe_versions (recipe_id, version_no, status, yield_qty, yield_unit_id, notes, created_by)
        VALUES (:r, :n, 'draft', :q, :u, :notes, :w) RETURNING id
    """), {'r': rid, 'n': version_no, 'q': yq, 'u': yu, 'notes': notes, 'w': _who()}).scalar()
    for q, u in alts:
        conn.execute(text("INSERT INTO recipe_yields (version_id, qty, unit_id) VALUES (:v, :q, :u) "
                          "ON CONFLICT (version_id, unit_id) DO NOTHING"), {'v': vid, 'q': q, 'u': u})
    for l in lines:
        conn.execute(text("""
            INSERT INTO recipe_lines (version_id, position, product_id, sub_recipe_id, entered_quantity,
                                      entered_unit_id, base_quantity, base_unit_id, note)
            VALUES (:v, :p, :pid, :sid, :q, :u, :bq, :bu, :note)
        """), {**l, 'v': vid})
    return vid


@bp.route('/recipes/<int:recipe_id>', methods=['PUT'])
@admin_required
def update_recipe(recipe_id):
    data = request.get_json(silent=True) or {}
    with get_engine().begin() as conn:
        r = conn.execute(text("SELECT * FROM recipes WHERE id = :id"), {'id': recipe_id}).mappings().fetchone()
        if not r:
            return jsonify({'error': 'Recipe not found'}), 404
        sets, params, changed = [], {'id': recipe_id}, {}
        if 'name' in data:
            n = (data.get('name') or '').strip()
            if not n:
                return jsonify({'error': 'Name is required'}), 400
            sets.append('name = :name'); params['name'] = n; changed['name'] = [r['name'], n]
        if 'tags' in data:
            t = [x.strip() for x in data.get('tags') or [] if x and x.strip()]
            sets.append('tags = CAST(:tags AS text[])'); params['tags'] = t; changed['tags'] = [r['tags'], t]
        if 'notes' in data:
            sets.append('notes = :notes'); params['notes'] = data.get('notes')
        if 'active' in data:
            sets.append('active = :active'); params['active'] = bool(data['active']); changed['active'] = bool(data['active'])
        if 'makes_product_id' in data:
            m = data.get('makes_product_id') or None
            if m and conn.execute(text("SELECT 1 FROM recipes WHERE makes_product_id = :p AND id <> :id"),
                                  {'p': m, 'id': recipe_id}).fetchone():
                return jsonify({'error': 'Another recipe already makes that product'}), 400
            sets.append('makes_product_id = :m'); params['m'] = m; changed['makes_product_id'] = [r['makes_product_id'], m]
        if not sets:
            return jsonify({'ok': True})
        conn.execute(text(f"UPDATE recipes SET {', '.join(sets)}, updated_at = now() WHERE id = :id"), params)
        log(conn, _who(), 'recipe', recipe_id, 'updated', f"Updated {params.get('name') or r['name']}", changed)
    return jsonify({'ok': True})


# =============================================================================
# Draft
# =============================================================================

@bp.route('/recipes/<int:recipe_id>/draft', methods=['PUT'])
@admin_required
def save_recipe_draft(recipe_id):
    """Replace the draft (created from scratch if there is none) with what was sent."""
    data = request.get_json(silent=True) or {}
    errors = []
    with get_engine().begin() as conn:
        r = conn.execute(text("SELECT id, name, makes_product_id FROM recipes WHERE id = :id"),
                         {'id': recipe_id}).fetchone()
        if not r:
            return jsonify({'error': 'Recipe not found'}), 404
        y = _check_yield(conn, data, r.makes_product_id, errors)
        lines = _check_lines(conn, recipe_id, data.get('lines'), errors)
        if errors:
            return jsonify({'error': 'Please fix the lines', 'errors': errors}), 400
        old = conn.execute(text("SELECT id, version_no FROM recipe_versions WHERE recipe_id = :r AND status = 'draft'"),
                           {'r': recipe_id}).fetchone()
        if old:
            conn.execute(text("DELETE FROM recipe_versions WHERE id = :v"), {'v': old.id})
            no = old.version_no
        else:
            no = (conn.execute(text("SELECT max(version_no) FROM recipe_versions WHERE recipe_id = :r"),
                               {'r': recipe_id}).scalar() or 0) + 1
        vid = _insert_draft(conn, recipe_id, no, y, lines, data.get('version_notes'))
        log(conn, _who(), 'recipe_version', vid, 'draft_saved', f'Saved the draft of {r.name}',
            {'recipe_id': recipe_id, 'lines': len(lines)})
    return jsonify({'draft_version_id': vid})


@bp.route('/recipes/<int:recipe_id>/draft', methods=['DELETE'])
@admin_required
def delete_recipe_draft(recipe_id):
    with get_engine().begin() as conn:
        v = conn.execute(text("SELECT id FROM recipe_versions WHERE recipe_id = :r AND status = 'draft'"),
                         {'r': recipe_id}).fetchone()
        if not v:
            return jsonify({'error': 'No draft'}), 404
        conn.execute(text("DELETE FROM recipe_versions WHERE id = :v"), {'v': v.id})
        log(conn, _who(), 'recipe_version', v.id, 'draft_deleted', 'Deleted a draft', {'recipe_id': recipe_id})
    return jsonify({'ok': True})


def _chain(conn, recipe_id):
    return [{'id': r.id, 'from': r.effective_from, 'to': r.effective_to} for r in conn.execute(text("""
        SELECT id, effective_from, effective_to FROM recipe_versions
        WHERE recipe_id = :r AND status = 'published'
    """), {'r': recipe_id}).fetchall()]


@bp.route('/recipes/<int:recipe_id>/draft/preview', methods=['POST'])
@admin_required
def preview_recipe_draft(recipe_id):
    """Theoretical usage of a sales period with the published recipes and with this draft.
    Body (all optional): {stores: [...] (default all), first_day, last_day (default the last 7 days)}"""
    from features.toast_mapping.theoretical_routes import compare_runs, InputError
    data = request.get_json(silent=True) or {}
    with get_engine().connect() as conn:
        if not conn.execute(text("SELECT 1 FROM recipe_versions WHERE recipe_id = :r AND status = 'draft'"),
                            {'r': recipe_id}).fetchone():
            return jsonify({'error': 'No draft'}), 404
        try:
            res = compare_runs(conn, data, draft_recipe_ids={recipe_id})
        except InputError as e:
            return jsonify({'error': str(e)}), 400
    return jsonify(res)


@bp.route('/recipes/<int:recipe_id>/draft/publish', methods=['POST'])
@admin_required
def publish_recipe_draft(recipe_id):
    data = request.get_json(silent=True) or {}
    start = _day(data.get('effective_from'), _today())
    if start is None:
        return jsonify({'error': 'effective_from must be YYYY-MM-DD'}), 400
    with get_engine().begin() as conn:
        d = conn.execute(text("""
            SELECT v.id, r.name FROM recipe_versions v JOIN recipes r ON r.id = v.recipe_id
            WHERE v.recipe_id = :r AND v.status = 'draft'
        """), {'r': recipe_id}).fetchone()
        if not d:
            return jsonify({'error': 'No draft to publish'}), 404
        replaced, updates, end = place_new(_chain(conn, recipe_id), start)
        for vid in replaced:
            conn.execute(text("UPDATE recipe_versions SET status = 'replaced' WHERE id = :v"), {'v': vid})
        for vid, to in updates.items():
            conn.execute(text("UPDATE recipe_versions SET effective_to = :t WHERE id = :v"), {'t': to, 'v': vid})
        conn.execute(text("""
            UPDATE recipe_versions SET status = 'published', effective_from = :f, effective_to = :t,
                   published_by = :w, published_at = now()
            WHERE id = :v
        """), {'f': start, 't': end, 'w': _who(), 'v': d.id})
        kind = 'correction' if replaced else ('backdated' if start < _today() else 'change')
        log(conn, _who(), 'recipe_version', d.id, 'published',
            f"Published {d.name} from {start}" + (' (correction)' if replaced else ''),
            {'recipe_id': recipe_id, 'effective_from': start, 'effective_to': end, 'kind': kind,
             'replaced_versions': replaced, 'ended_versions': updates})
    return jsonify({'ok': True, 'version_id': d.id, 'effective_from': start, 'effective_to': end,
                    'replaced': replaced, 'kind': kind})


@bp.route('/recipes/versions/<int:version_id>/dates', methods=['PUT'])
@admin_required
def change_version_dates(version_id):
    """Move a published version's start (backdate it, or start it later). The version before it
    follows, so exactly one version applies on every date. {effective_from, preview: true} makes
    the change, measures the days it touches (all stores, before and after), and rolls it back."""
    from features.toast_mapping.theoretical_routes import compare_runs, InputError
    data = request.get_json(silent=True) or {}
    start = _day(data.get('effective_from'))
    if start is None:
        return jsonify({'error': 'effective_from must be YYYY-MM-DD'}), 400
    with get_engine().connect() as conn:
        trans = conn.begin()
        v = conn.execute(text("""
            SELECT v.id, v.recipe_id, v.effective_from, v.effective_to, v.status, r.name
            FROM recipe_versions v JOIN recipes r ON r.id = v.recipe_id WHERE v.id = :v
        """), {'v': version_id}).fetchone()
        if not v or v.status != 'published':
            return jsonify({'error': 'Only a published version has dates'}), 400
        try:
            updates = move_start(_chain(conn, v.recipe_id), v.id, start)
        except DateError as e:
            return jsonify({'error': str(e)}), 400
        old = v.effective_from
        changed = {'version': {'from': [old, start]}, 'neighbours': {k: str(t) for k, t in updates.items()}}
        lo, hi = min(old, start), max(old, start) - ONE_DAY

        def apply(c):
            c.execute(text("UPDATE recipe_versions SET effective_from = :f WHERE id = :v"), {'f': start, 'v': v.id})
            for vid, to in updates.items():
                c.execute(text("UPDATE recipe_versions SET effective_to = :t WHERE id = :v"), {'t': to, 'v': vid})
            log(c, _who(), 'recipe_version', v.id, 'dates_changed',
                f'{v.name}: start moved from {old} to {start}', {**changed, 'recipe_id': v.recipe_id})

        if data.get('preview'):
            body = {**data, 'first_day': str(lo), 'last_day': str(min(hi, lo + timedelta(days=91)))}
            try:
                res = compare_runs(conn, body, apply_change=apply)
            except InputError as e:
                return jsonify({'error': str(e)}), 400
            trans.rollback()
            return jsonify({'preview': True, 'changes_to_dates': changed, **res})
        apply(conn)
        trans.commit()
    return jsonify({'ok': True, 'changes': changed, 'affected_days': {'first_day': lo, 'last_day': hi}})


@bp.route('/recipes/<int:recipe_id>/log', methods=['GET'])
@admin_required
def get_recipe_log(recipe_id):
    with get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT id, changed_at, changed_by, object_type, object_id, action, summary, details
            FROM recipe_change_log
            WHERE (object_type = 'recipe' AND object_id = :r)
               OR (object_type = 'recipe_version' AND (details->>'recipe_id')::int = :r)
            ORDER BY changed_at DESC, id DESC LIMIT 200
        """), {'r': recipe_id}).mappings().all()
    return jsonify({'log': [dict(r) for r in rows]})
