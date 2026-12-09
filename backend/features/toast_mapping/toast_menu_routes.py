# =============================================================================
# backend/features/toast_mapping/toast_menu_routes.py
# =============================================================================
# The Toast menu as SupplyTrain sees it (toast_menu_entities / toast_menu_links,
# refreshed from Toast) and the "whole build" of an item: its own lines, then
# each modifier group with its options and what each option uses there.
# Admins only.
#
# Endpoints in this file:
#   GET  /api/toast-menu/search                  search_menu        ?q= &kind=item|option &mapped=yes|no &all=1
#   GET  /api/toast-menu/items/<guid>/build      get_item_build     ?day=YYYY-MM-DD (default today)
#   GET  /api/toast-menu/entities/<guid>/where   get_entity_places  every place a GUID is on the menu
#   GET  /api/toast-menu/unmapped                get_menu_unmapped  what on the menu has no rule (today),
#                                                                   from the menu copy only (no sales read)
#   POST /api/toast-menu/refresh                 refresh_menu       read every store's menu from Toast
# =============================================================================

import json
from collections import Counter, defaultdict
import logging
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request, g
from sqlalchemy import text

from core.auth import admin_required
from core.database import get_engine
from features.recipes.recipe_service import log
from features.toast_mapping.theoretical_service import Catalog
from features.toast_mapping.toast_menu_service import parse_menus, write_menu, fetch_menus

logger = logging.getLogger(__name__)

bp = Blueprint('toast_menu_routes', __name__, url_prefix='/api')

STORE_TZ = os.environ.get('STORE_TIMEZONE', 'America/New_York')
MAX_NEST = 4


def _today():
    return datetime.now(ZoneInfo(STORE_TZ)).date()


@bp.route('/toast-menu/search', methods=['GET'])
@admin_required
def search_menu():
    q = (request.args.get('q') or '').strip().lower()
    kind = request.args.get('kind') or 'item'
    mapped = request.args.get('mapped')
    where = ['e.kind = :kind']
    params = {'kind': kind, 'limit': min(int(request.args.get('limit') or 200), 1000)}
    if request.args.get('all') != '1':
        where.append('e.on_menu')
    if q:
        where.append('lower(e.name) LIKE :q')
        params['q'] = f'%{q}%'
    has_rule = """EXISTS (SELECT 1 FROM toast_map_rules ru WHERE ru.toast_guid = e.guid
                  AND ru.effective_from <= CURRENT_DATE AND (ru.effective_to IS NULL OR ru.effective_to >= CURRENT_DATE))"""
    if mapped == 'yes':
        where.append(has_rule)
    elif mapped == 'no':
        where.append('NOT ' + has_rule)
    with get_engine().connect() as conn:
        rows = conn.execute(text(f"""
            SELECT e.guid::text AS guid, e.kind, e.name, e.on_menu, e.location_count, e.multi_location_id,
                   {has_rule} AS mapped,
                   (SELECT string_agg(DISTINCT p.name, ' | ') FROM toast_menu_links l
                      JOIN toast_menu_entities p ON p.guid = l.parent_guid AND p.kind IN ('group', 'modifier_group')
                     WHERE l.child_guid = e.guid AND l.on_menu) AS found_in
            FROM toast_menu_entities e
            WHERE {' AND '.join(where)}
            ORDER BY lower(e.name) LIMIT :limit
        """), params).mappings().all()
    return jsonify({'results': [dict(r) for r in rows]})


def _describe_rule(cat, ru):
    if not ru:
        return None
    lines = []
    for l in ru['lines']:
        if l['product_id']:
            p = cat.products.get(l['product_id'], {})
            lines.append({'product_id': l['product_id'], 'name': p.get('name'), 'quantity': l['entered_quantity'],
                          'unit': cat.unit_name(l['entered_unit_id']), 'base_quantity': l['base_quantity'],
                          'base_unit': cat.unit_name(p.get('base_unit_id')), 'note': l['note']})
        elif l['sub_id']:
            lines.append({'recipe_id': l['sub_id'], 'name': cat.recipes.get(l['sub_id'], {}).get('name'),
                          'quantity': l['entered_quantity'], 'unit': cat.unit_name(l['entered_unit_id']),
                          'note': l['note']})
        else:
            lines.append({'note': l['note'], 'quantity': l['entered_quantity']})
    return {'rule_id': ru['id'], 'context_type': ru['context_type'], 'context_guid': ru['context_guid'],
            'applies_to': ru['applies_to'], 'no_usage': ru['no_usage'], 'effective_from': ru['from'],
            'effective_to': ru['to'], 'lines': lines}


def _other_contexts(cat, guid, role, day, chosen):
    """Rules for this GUID that apply in other places (menu groups, other parents ...)."""
    out = []
    for ru in cat.rules.get(guid, ()):
        if ru['applies_to'] not in ('any', role) or ru is chosen or ru['context_type'] == 'default':
            continue
        if ru['from'] > day or (ru['to'] is not None and day > ru['to']):
            continue
        out.append(_describe_rule(cat, ru))
    return out


@bp.route('/toast-menu/items/<guid>/build', methods=['GET'])
@admin_required
def get_item_build(guid):
    try:
        day = date.fromisoformat(request.args['day']) if request.args.get('day') else _today()
    except ValueError:
        return jsonify({'error': 'day must be YYYY-MM-DD'}), 400
    with get_engine().connect() as conn:
        item = conn.execute(text("""
            SELECT guid::text AS guid, name, on_menu, location_count, multi_location_id
            FROM toast_menu_entities WHERE guid = CAST(:g AS uuid) AND kind = 'item'
        """), {'g': guid}).mappings().fetchone()
        if not item:
            return jsonify({'error': 'Item not found on the menu'}), 404
        ents = {(r.guid, r.kind): r for r in conn.execute(text("""
            SELECT guid::text AS guid, kind, name, on_menu, min_selections, max_selections FROM toast_menu_entities
        """)).fetchall()}
        kids = {}
        for r in conn.execute(text("""
                SELECT parent_guid::text AS p, child_guid::text AS c, sort_order FROM toast_menu_links
                WHERE on_menu ORDER BY parent_guid, sort_order
            """)).fetchall():
            kids.setdefault(r.p, []).append(r.c)
        groups = [dict(r) for r in conn.execute(text("""
            SELECT gr.guid::text AS guid, gr.name,
                   (SELECT string_agg(m.name, ' | ') FROM toast_menu_links lm
                      JOIN toast_menu_entities m ON m.guid = lm.parent_guid AND m.kind IN ('menu', 'group')
                     WHERE lm.child_guid = gr.guid) AS under
            FROM toast_menu_links l
            JOIN toast_menu_entities gr ON gr.guid = l.parent_guid AND gr.kind = 'group'
            WHERE l.child_guid = CAST(:g AS uuid) AND l.on_menu ORDER BY gr.name
        """), {'g': guid}).mappings().all()]
        cat = Catalog(conn)

    def name(g_, kind):
        e = ents.get((g_, kind))
        return e.name if e else None

    def option_node(opt, parent_guid, group_guid, depth):
        ctx = {'parent': parent_guid, 'item': guid, 'option_group': group_guid, 'menu_group': None}
        ru = cat.rule_for(opt, 'option', day, ctx)
        node = {'guid': opt, 'name': name(opt, 'option'), 'rule': _describe_rule(cat, ru),
                'other_places': _other_contexts(cat, opt, 'option', day, ru), 'groups': []}
        if depth < MAX_NEST:
            node['groups'] = [group_node(mg, opt, depth + 1) for mg in kids.get(opt, []) if (mg, 'modifier_group') in ents]
        return node

    def group_node(mg, parent_guid, depth):
        e = ents.get((mg, 'modifier_group'))
        return {'guid': mg, 'name': e.name if e else None,
                'min_selections': e.min_selections if e else None, 'max_selections': e.max_selections if e else None,
                'options': [option_node(o, parent_guid, mg, depth) for o in kids.get(mg, []) if (o, 'option') in ents]}

    item_rule = cat.rule_for(guid, 'item', day, {'parent': None, 'item': None, 'option_group': None, 'menu_group': None})
    out = {**dict(item), 'day': day, 'menu_groups': groups,
           'rule': _describe_rule(cat, item_rule),
           'other_places': _other_contexts(cat, guid, 'item', day, item_rule),
           'modifier_groups': [group_node(mg, guid, 1) for mg in kids.get(guid, []) if (mg, 'modifier_group') in ents]}
    return jsonify(out)


@bp.route('/toast-menu/entities/<guid>/where', methods=['GET'])
@admin_required
def get_entity_places(guid):
    """Every path from a menu down to this GUID: what an "everywhere" change reaches."""
    with get_engine().connect() as conn:
        names = {}
        for r in conn.execute(text("SELECT guid::text AS g, kind, name FROM toast_menu_entities")).fetchall():
            names.setdefault(r.g, (r.kind, r.name))
        parents = {}
        for r in conn.execute(text("""
                SELECT parent_guid::text AS p, child_guid::text AS c FROM toast_menu_links WHERE on_menu
            """)).fetchall():
            parents.setdefault(r.c, []).append(r.p)
    if guid not in names:
        return jsonify({'error': 'Not on the menu'}), 404
    paths = []

    def up(g_, trail):
        if len(paths) >= 200 or len(trail) > 12:
            return
        ps = parents.get(g_, [])
        if not ps:
            paths.append([{'guid': x, 'kind': names.get(x, ('?', None))[0], 'name': names.get(x, ('?', None))[1]}
                          for x in reversed(trail)])
            return
        for p in ps:
            if p not in trail:
                up(p, trail + [p])

    up(guid, [guid])
    return jsonify({'guid': guid, 'name': names[guid][1], 'paths': paths, 'count': len(paths)})


@bp.route('/toast-menu/unmapped', methods=['GET'])
@admin_required
def get_menu_unmapped():
    """Every item and option on the menu with no rule that applies today, from SupplyTrain's
    menu copy and the rules only (instant: no sales are read). Checked the way a sale would
    be: an item in each menu group it sits in; an option under each item (and parent option)
    it can be picked on, with that item's menu group. "Partly" = mapped in some places only."""
    day = _today()
    with get_engine().connect() as conn:
        names = {(r.guid, r.kind): r.name for r in conn.execute(text("""
            SELECT guid::text AS guid, kind, name FROM toast_menu_entities WHERE on_menu
        """)).fetchall()}
        kids, parents = defaultdict(list), defaultdict(list)
        for r in conn.execute(text("""
                SELECT parent_guid::text AS p, child_guid::text AS c FROM toast_menu_links
                WHERE on_menu ORDER BY parent_guid, sort_order
            """)).fetchall():
            kids[r.p].append(r.c)
            parents[r.c].append(r.p)
        cat = Catalog(conn)

    def menus_of(g, seen=()):
        """Names of the menus a group sits in (through parent groups)."""
        out = []
        for p in parents.get(g, ()):
            if (p, 'menu') in names:
                out.append(names[(p, 'menu')])
            elif (p, 'group') in names and p not in seen:
                out.extend(menus_of(p, seen + (g,)))
        return out

    place_label = {}

    def label(g):
        if g not in place_label:
            ms = sorted(set(menus_of(g)))
            place_label[g] = f"{' | '.join(ms) or '(no menu)'} › {names.get((g, 'group'), '?')}"
        return place_label[g]

    items = []
    opts = {}            # option guid -> stats

    def walk(item, item_name, group, parent, depth, trail):
        for mg in kids.get(parent, ()):
            if (mg, 'modifier_group') not in names:
                continue
            for o in kids.get(mg, ()):
                if (o, 'option') not in names:
                    continue
                ru = cat.rule_for(o, 'option', day, {'parent': parent, 'item': item,
                                                      'option_group': mg, 'menu_group': group})
                st = opts.setdefault(o, {'toast_guid': o, 'name': names[(o, 'option')], 'role': 'option',
                                         'places_total': 0, 'places_missing': 0, 'under': Counter()})
                st['places_total'] += 1
                if ru is None:
                    st['places_missing'] += 1
                    st['under'][trail] += 1
                if depth < MAX_NEST:
                    walk(item, item_name, group, o, depth + 1, f'{trail} › {names[(o, "option")]}')

    for (g, kind), nm in names.items():
        if kind != 'item':
            continue
        groups = [p for p in parents.get(g, ()) if (p, 'group') in names]
        if not groups:
            continue
        missing = [label(gr) for gr in groups
                   if cat.rule_for(g, 'item', day, {'parent': None, 'item': None,
                                                     'option_group': None, 'menu_group': gr}) is None]
        if missing:
            items.append({'toast_guid': g, 'name': nm, 'role': 'item', 'places_total': len(groups),
                          'missing_places': sorted(set(missing))})
        seen_groups = set()
        for gr in groups:
            if gr in seen_groups:
                continue
            seen_groups.add(gr)
            walk(g, nm, gr, g, 1, nm)

    options = []
    for st in opts.values():
        if st['places_missing']:
            under = st.pop('under')
            st['under'] = [k for k, _ in under.most_common(5)]
            st['under_count'] = len(under)
            options.append(st)
        else:
            st.pop('under')
    items.sort(key=lambda x: (x['missing_places'][0].lower(), (x['name'] or '').lower()))
    options.sort(key=lambda x: (-x['places_missing'], (x['name'] or '').lower()))
    return jsonify({
        'day': day, 'items': items, 'options': options,
        'counts': {
            'items_on_menu': sum(1 for (_, k) in names if k == 'item'),
            'items_unmapped': sum(1 for x in items if len(x['missing_places']) == x['places_total']),
            'items_partly': sum(1 for x in items if len(x['missing_places']) < x['places_total']),
            'options_on_menu': len(opts),
            'options_unmapped': sum(1 for x in options if x['places_missing'] == x['places_total']),
            'options_partly': sum(1 for x in options if x['places_missing'] < x['places_total']),
        },
    })


@bp.route('/toast-menu/refresh', methods=['POST'])
@admin_required
def refresh_menu():
    """Read every store's menu from Toast and update the menu tables. Takes a while (one big
    response per store). Stores that fail are listed; then nothing is marked off the menu."""
    with get_engine().connect() as conn:
        stores = [r[0] for r in conn.execute(text("""
            SELECT store_guid::text FROM locations WHERE store_guid IS NOT NULL AND is_commissary IS NOT TRUE
        """)).fetchall()]
    responses, errors = fetch_menus(stores)
    if not responses:
        return jsonify({'error': 'No store menu could be read from Toast', 'errors': errors}), 502
    snap = parse_menus(responses)
    with get_engine().begin() as conn:
        res = write_menu(conn, snap, full=not errors, today=_today())
        log(conn, g.user.get('email'), 'menu', None, 'refreshed',
            f"Menu refreshed: {res['new_total']} new, {res['off_menu_now']} off the menu",
            {k: v for k, v in res.items() if k != 'new_items'})
    return jsonify({**res, 'stores_read': len(responses), 'errors': errors})
