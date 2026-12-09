# =============================================================================
# backend/features/toast_mapping/mapping_rule_routes.py
# =============================================================================
# Mapping rules: what a Toast item or option uses. Admins only.
#
# A rule = a Toast GUID + where it applies + lines:
#   applies_to    any | item (sold as an item) | option (picked as an option)
#   context_type  default (everywhere) | menu_group | option_group | item | parent
#   context_guid  the group / item / parent GUID (none for default)
#   no_usage      true = uses nothing (comps, fees, "usage comes from the size")
#   lines         + or - an amount of a product or a recipe ("No cheese" = -1 oz)
# Most specific wins: parent > item > option_group > menu_group > default.
#
# Rules are dated like recipe versions. Saving a rule for a GUID + applies_to +
# context that already has one:
#   - starting today (default) or another day: the old one ends the day before
#   - starting the SAME day as the old one: a correction, the old one is
#     replaced (its content is kept in recipe_change_log)
# A start date can be moved (backdated); the rule before it follows.
# preview: true on a save / date change = make the change, measure the last 7
# days (or first_day/last_day/stores) before and after, then roll it back.
#
# Endpoints in this file:
#   GET    /api/toast-map/rules                  list_rules        ?guid=  (all dates)
#   POST   /api/toast-map/rules                  save_rule
#   PUT    /api/toast-map/rules/<id>/dates       change_rule_dates {effective_from, preview?}
#   POST   /api/toast-map/rules/<id>/end         end_rule          {last_day}
#   DELETE /api/toast-map/rules/<id>             delete_rule       (a mistake; logged)
#   GET    /api/toast-map/queue                  get_mapping_queue ?days=7 &stores= &fresh=1  (+ timing)
#          the answer is kept QUEUE_CACHE_SECONDS in this process; fresh=1 reads again,
#          and saving / ending / deleting a rule clears it
# =============================================================================

import logging
import os
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text

from core.auth import admin_required
from core.database import get_engine
from features.recipes.recipe_service import (
    LineError, DateError, check_product_line, check_recipe_line, place_new, move_start, log, ONE_DAY)
from features.toast_mapping.theoretical_routes import compare_runs, InputError, sales_period, timing_summary
from features.toast_mapping.theoretical_service import Catalog, Translation, iter_sales, menu_names

logger = logging.getLogger(__name__)

bp = Blueprint('mapping_rule_routes', __name__, url_prefix='/api')

QUEUE_CACHE_SECONDS = 300
_queue_cache = {}                 # (days, stores) -> (saved_at, answer)
_queue_lock = threading.Lock()


def _clear_queue_cache():
    with _queue_lock:
        _queue_cache.clear()

STORE_TZ = os.environ.get('STORE_TIMEZONE', 'America/New_York')
CONTEXTS = ('default', 'menu_group', 'option_group', 'item', 'parent')
APPLIES = ('any', 'item', 'option')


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


def load_rules(conn, where, params):
    rules = [dict(r) for r in conn.execute(text(f"""
        SELECT ru.id, ru.toast_guid::text AS toast_guid, ru.applies_to, ru.context_type,
               ru.context_guid::text AS context_guid, ru.no_usage, ru.effective_from, ru.effective_to,
               ru.notes, ru.source_ref, ru.created_by, ru.created_at, ru.updated_by, ru.updated_at,
               (SELECT name FROM toast_menu_entities e WHERE e.guid = ru.toast_guid ORDER BY e.on_menu DESC LIMIT 1) AS toast_name,
               (SELECT name FROM toast_menu_entities e WHERE e.guid = ru.context_guid ORDER BY e.on_menu DESC LIMIT 1) AS context_name
        FROM toast_map_rules ru WHERE {where}
        ORDER BY ru.toast_guid, ru.applies_to, ru.context_type, ru.effective_from DESC
    """), params).mappings().all()]
    if rules:
        lines = conn.execute(text("""
            SELECT l.id, l.rule_id, l.position, l.product_id, p.name AS product_name, l.recipe_id, r.name AS recipe_name,
                   l.entered_quantity, l.entered_unit_id, eu.name AS entered_unit,
                   l.base_quantity, l.base_unit_id, bu.name AS base_unit, l.note
            FROM toast_map_rule_lines l
            LEFT JOIN products p ON p.id = l.product_id
            LEFT JOIN recipes  r ON r.id = l.recipe_id
            LEFT JOIN units   eu ON eu.id = l.entered_unit_id
            LEFT JOIN units   bu ON bu.id = l.base_unit_id
            WHERE l.rule_id = ANY(:ids) ORDER BY l.rule_id, l.position, l.id
        """), {'ids': [r['id'] for r in rules]}).mappings().all()
        by = {}
        for l in lines:
            by.setdefault(l['rule_id'], []).append(dict(l))
        for r in rules:
            r['lines'] = by.get(r['id'], [])
    return rules


@bp.route('/toast-map/rules', methods=['GET'])
@admin_required
def list_rules():
    guid = request.args.get('guid')
    if not guid:
        return jsonify({'error': 'guid is required'}), 400
    with get_engine().connect() as conn:
        rules = load_rules(conn, 'ru.toast_guid = CAST(:g AS uuid)', {'g': guid})
    return jsonify({'rules': rules})


def _chain(conn, guid, applies_to, ctype, cguid):
    return [{'id': r.id, 'from': r.effective_from, 'to': r.effective_to} for r in conn.execute(text("""
        SELECT id, effective_from, effective_to FROM toast_map_rules
        WHERE toast_guid = CAST(:g AS uuid) AND applies_to = :a AND context_type = :ct
          AND context_guid IS NOT DISTINCT FROM CAST(:cg AS uuid)
    """), {'g': guid, 'a': applies_to, 'ct': ctype, 'cg': cguid}).fetchall()]


def _check_rule_lines(conn, lines, errors):
    out = []
    for n, l in enumerate(lines or []):
        pid, rid = l.get('product_id'), l.get('recipe_id')
        try:
            q = float(l.get('quantity'))
        except (TypeError, ValueError):
            errors.append(f'Line {n + 1}: quantity is missing'); continue
        uid = l.get('unit_id')
        if l.get('unresolved') and (l.get('note') or '').strip():
            # an imported line nobody has fixed yet: kept exactly as it was, with its note
            out.append({'p': n, 'pid': int(pid) if pid else None, 'rid': int(rid) if rid else None, 'q': q,
                        'u': uid, 'bq': None, 'bu': None, 'note': l['note'].strip()})
            continue
        try:
            if pid and rid:
                raise LineError(f'Line {n + 1}: a product or a recipe, not both')
            if pid:
                bq, bu = check_product_line(conn, int(pid), q, uid)
                out.append({'p': n, 'pid': int(pid), 'rid': None, 'q': q, 'u': uid, 'bq': bq, 'bu': bu, 'note': None})
            elif rid:
                check_recipe_line(conn, int(rid), uid)
                out.append({'p': n, 'pid': None, 'rid': int(rid), 'q': q, 'u': uid, 'bq': None, 'bu': None, 'note': None})
            else:
                raise LineError(f'Line {n + 1}: pick a product or a recipe')
        except LineError as e:
            errors.append(str(e))
    return out


def _rule_snapshot(conn, ids):
    return load_rules(conn, 'ru.id = ANY(:ids)', {'ids': list(ids)}) if ids else []


@bp.route('/toast-map/rules', methods=['POST'])
@admin_required
def save_rule():
    data = request.get_json(silent=True) or {}
    guid = data.get('toast_guid')
    applies_to = data.get('applies_to') or 'any'
    ctype = data.get('context_type') or 'default'
    cguid = data.get('context_guid') or None
    no_usage = bool(data.get('no_usage'))
    start = _day(data.get('effective_from'), _today())
    if not guid:
        return jsonify({'error': 'toast_guid is required'}), 400
    if applies_to not in APPLIES or ctype not in CONTEXTS:
        return jsonify({'error': 'applies_to / context_type not recognised'}), 400
    if (ctype == 'default') != (cguid is None):
        return jsonify({'error': 'A context needs its GUID (and default has none)'}), 400
    if start is None:
        return jsonify({'error': 'effective_from must be YYYY-MM-DD'}), 400
    errors = []
    with get_engine().connect() as conn:
        trans = conn.begin()
        lines = _check_rule_lines(conn, data.get('lines'), errors)
        if not no_usage and not lines and not errors:
            errors.append('Add at least one line, or mark it "uses nothing"')
        if errors:
            return jsonify({'error': 'Please fix the lines', 'errors': errors}), 400
        result = {}

        def apply(c):
            replaced, updates, end = place_new(_chain(c, guid, applies_to, ctype, cguid), start)
            result['replaced'] = _rule_snapshot(c, replaced)
            for rid in replaced:
                c.execute(text("DELETE FROM toast_map_rules WHERE id = :id"), {'id': rid})
            for rid, to in updates.items():
                c.execute(text("UPDATE toast_map_rules SET effective_to = :t, updated_by = :w, updated_at = now() "
                               "WHERE id = :id"), {'t': to, 'id': rid, 'w': _who()})
            new_id = c.execute(text("""
                INSERT INTO toast_map_rules (toast_guid, applies_to, context_type, context_guid, no_usage,
                                             effective_from, effective_to, notes, created_by, updated_by)
                VALUES (CAST(:g AS uuid), :a, :ct, CAST(:cg AS uuid), :nu, :f, :t, :notes, :w, :w) RETURNING id
            """), {'g': guid, 'a': applies_to, 'ct': ctype, 'cg': cguid, 'nu': no_usage, 'f': start, 't': end,
                   'notes': data.get('notes'), 'w': _who()}).scalar()
            for l in ([] if no_usage else lines):
                c.execute(text("""
                    INSERT INTO toast_map_rule_lines (rule_id, position, product_id, recipe_id, entered_quantity,
                                                      entered_unit_id, base_quantity, base_unit_id, note)
                    VALUES (:r, :p, :pid, :rid, :q, :u, :bq, :bu, :note)
                """), {**l, 'r': new_id})
            result.update({'id': new_id, 'effective_from': start, 'effective_to': end,
                           'ended': {k: str(v) for k, v in updates.items()}})
            kind = 'correction' if replaced else ('backdated' if start < _today() else 'change')
            result['kind'] = kind
            log(c, _who(), 'map_rule', new_id, 'saved',
                f"Mapping saved for {data.get('toast_name') or guid} from {start} ({kind})",
                {'toast_guid': guid, 'applies_to': applies_to, 'context_type': ctype, 'context_guid': cguid,
                 'replaced': result['replaced'], 'ended': result['ended'],
                 'lines': lines, 'no_usage': no_usage})

        if data.get('preview'):
            try:
                res = compare_runs(conn, data, apply_change=apply)
            except InputError as e:
                return jsonify({'error': str(e)}), 400
            trans.rollback()
            return jsonify({'preview': True, **res, 'would': {k: v for k, v in result.items() if k != 'id'}})
        apply(conn)
        trans.commit()
    _clear_queue_cache()
    return jsonify({'ok': True, **result})


@bp.route('/toast-map/rules/<int:rule_id>/dates', methods=['PUT'])
@admin_required
def change_rule_dates(rule_id):
    data = request.get_json(silent=True) or {}
    start = _day(data.get('effective_from'))
    if start is None:
        return jsonify({'error': 'effective_from must be YYYY-MM-DD'}), 400
    with get_engine().connect() as conn:
        trans = conn.begin()
        r = conn.execute(text("""
            SELECT id, toast_guid::text AS g, applies_to, context_type, context_guid::text AS cg, effective_from
            FROM toast_map_rules WHERE id = :id
        """), {'id': rule_id}).fetchone()
        if not r:
            return jsonify({'error': 'Rule not found'}), 404
        try:
            updates = move_start(_chain(conn, r.g, r.applies_to, r.context_type, r.cg), r.id, start)
        except DateError as e:
            return jsonify({'error': str(e)}), 400
        lo, hi = min(r.effective_from, start), max(r.effective_from, start) - ONE_DAY

        def apply(c):
            c.execute(text("UPDATE toast_map_rules SET effective_from = :f, updated_by = :w, updated_at = now() "
                           "WHERE id = :id"), {'f': start, 'id': r.id, 'w': _who()})
            for rid, to in updates.items():
                c.execute(text("UPDATE toast_map_rules SET effective_to = :t WHERE id = :id"), {'t': to, 'id': rid})
            log(c, _who(), 'map_rule', r.id, 'dates_changed', f'Start moved from {r.effective_from} to {start}',
                {'ended': {k: str(v) for k, v in updates.items()}})

        if data.get('preview'):
            body = {**data, 'first_day': str(lo), 'last_day': str(min(hi, lo + timedelta(days=91)))}
            try:
                res = compare_runs(conn, body, apply_change=apply)
            except InputError as e:
                return jsonify({'error': str(e)}), 400
            trans.rollback()
            return jsonify({'preview': True, **res})
        apply(conn)
        trans.commit()
    _clear_queue_cache()
    return jsonify({'ok': True, 'affected_days': {'first_day': lo, 'last_day': hi}})


@bp.route('/toast-map/rules/<int:rule_id>/end', methods=['POST'])
@admin_required
def end_rule(rule_id):
    data = request.get_json(silent=True) or {}
    last = _day(data.get('last_day'), _today() - ONE_DAY)
    with get_engine().begin() as conn:
        r = conn.execute(text("SELECT id, effective_from, effective_to FROM toast_map_rules WHERE id = :id"),
                         {'id': rule_id}).fetchone()
        if not r:
            return jsonify({'error': 'Rule not found'}), 404
        if last is None or last < r.effective_from:
            return jsonify({'error': f'The last day must be on or after {r.effective_from}'}), 400
        conn.execute(text("UPDATE toast_map_rules SET effective_to = :t, updated_by = :w, updated_at = now() "
                          "WHERE id = :id"), {'t': last, 'id': rule_id, 'w': _who()})
        log(conn, _who(), 'map_rule', rule_id, 'ended', f'Mapping ends after {last}', {'was': r.effective_to})
    _clear_queue_cache()
    return jsonify({'ok': True})


@bp.route('/toast-map/rules/<int:rule_id>', methods=['DELETE'])
@admin_required
def delete_rule(rule_id):
    with get_engine().begin() as conn:
        snap = _rule_snapshot(conn, [rule_id])
        if not snap:
            return jsonify({'error': 'Rule not found'}), 404
        conn.execute(text("DELETE FROM toast_map_rules WHERE id = :id"), {'id': rule_id})
        log(conn, _who(), 'map_rule', rule_id, 'deleted', f"Deleted the mapping for {snap[0].get('toast_name')}",
            {'rule': snap[0]})
    _clear_queue_cache()
    return jsonify({'ok': True})


@bp.route('/toast-map/queue', methods=['GET'])
@admin_required
def get_mapping_queue():
    """What sold without a rule in the last N days (default 7, all stores), most sold first,
    with suggestions: rules on other GUIDs with the same name."""
    t0 = time.perf_counter()
    try:
        days = max(1, min(int(request.args.get('days') or 7), 92))
    except ValueError:
        days = 7
    stores = request.args.get('stores')
    key = (days, stores or 'all')
    if request.args.get('fresh') != '1':
        with _queue_lock:
            hit = _queue_cache.get(key)
        if hit and time.time() - hit[0] < QUEUE_CACHE_SECONDS:
            return jsonify({**hit[1], 'cached': True, 'saved_seconds_ago': round(time.time() - hit[0])})
    body = {'stores': stores.split(',') if stores else 'all'}
    with get_engine().connect() as conn:
        try:
            stores, first, last, _ = sales_period(conn, body, default_days=days)
        except InputError as e:
            return jsonify({'error': str(e)}), 400
        tr = Translation(Catalog(conn), names=menu_names(conn))
        stats, tr_s = {}, 0.0
        for batch in iter_sales(conn, stores, first, last, stats=stats):
            t = time.perf_counter()
            tr.add(batch)
            tr_s += time.perf_counter() - t
        t = time.perf_counter()
        res = tr.result()
        tr_s += time.perf_counter() - t
        queue = res['unmapped']
        lower = list({(u['name'] or '').lower() for u in queue})
        sugg = {}
        if lower:
            for r in conn.execute(text("""
                    SELECT DISTINCT lower(e.name) AS n, ru.id, ru.toast_guid::text AS g
                    FROM toast_menu_entities e JOIN toast_map_rules ru ON ru.toast_guid = e.guid
                    WHERE lower(e.name) = ANY(:names) AND (ru.effective_to IS NULL OR ru.effective_to >= CURRENT_DATE)
                """), {'names': lower}).fetchall():
                sugg.setdefault(r.n, []).append({'rule_id': r.id, 'toast_guid': r.g})
        for u in queue:
            u['suggestions'] = [s for s in sugg.get((u['name'] or '').lower(), []) if s['toast_guid'] != u['toast_guid']][:3]
        never = conn.execute(text("""
            SELECT count(*) FROM toast_menu_entities e
            WHERE e.kind = 'item' AND e.on_menu
              AND NOT EXISTS (SELECT 1 FROM toast_map_rules ru WHERE ru.toast_guid = e.guid)
        """)).scalar()
    answer = {'period': {'first_day': first, 'last_day': last, 'stores': len(stores)},
              'coverage': res['coverage'], 'queue': queue,
              'items_on_menu_without_rule': never,
              'timing': timing_summary(stats, tr_s, time.perf_counter() - t0)}
    with _queue_lock:
        _queue_cache[key] = (time.time(), answer)
    return jsonify({**answer, 'cached': False, 'saved_seconds_ago': 0})
