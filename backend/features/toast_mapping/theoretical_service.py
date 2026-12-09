# =============================================================================
# backend/features/toast_mapping/theoretical_service.py
# =============================================================================
# The translator: things sold -> mapping rules -> recipes -> product amounts.
# Calculated LIVE every time (nothing is stored). Input is either Toast sales
# (stores + business dates) or a hand-built order ("what would I need").
#
#   iter_sales(conn, stores, first_day, last_day, dining_options=None, stats=None)
#                                        -> batches of [selection]; stats gets the seconds spent
#                                           reading orders / checks / sale lines and building rows
#                                        (whole orders per batch, so memory stays small)
#   load_sales(...)                      -> [selection] (all batches; small periods)
#   menu_names(conn)                     -> {guid: name} for labels
#   build_order_selections(items, day)                                -> [selection]
#   Catalog(conn, use_drafts=False, draft_ids=None)   recipes, rules, products, conversions
#   Translation(catalog, level, by_day, names).add(batch)... .result()  -> result dict
#   run(catalog, selections, level='store', by_day=False)            -> the same for one list
#
# A selection is one line of Toast's order_selections tree: an item (depth 0)
# or an option under it. Rules (from the sales data, never guessed):
#   * a modifier's quantity already includes its parent's quantity, so
#     quantities are never multiplied down the tree
#   * a voided line and everything under it uses nothing
#   * comped / discounted lines DO use product (the food was made)
#   * special requests (free text) and gift cards use nothing
#
# Which rule applies to a selection (toast_map_rules), on its business date:
#   same GUID, applies_to 'any' or the selection's role (item at depth 0,
#   option below), and the most specific context that matches:
#     parent        the selection's direct parent is context_guid
#     item          the top-level item of the sale is context_guid
#     option_group  the selection was picked in modifier group context_guid
#     menu_group    the top-level item was sold from menu group context_guid
#     default       anywhere
#   No rule -> "unmapped" (listed with what was sold). no_usage -> uses nothing.
#
# A rule line is + or - an amount of a product (in the product's base unit)
# or of a recipe. A recipe line is a product or a sub-recipe. A recipe is
# measured by its yield (or one of its alternate yields): a line asking for
# 6 oz of a recipe that yields 2 gallon = 256 fl oz = 270 oz uses 6/270 of a
# batch. Units convert only by ONE direct unit_conversions row (the app rule,
# core/units.py); a line that cannot convert is reported, never guessed.
#
# Versions: each date uses the recipe version published for that date
# (effective_from .. effective_to). use_drafts=True uses a recipe's draft
# where it has one (what-if runs and the publish preview).
#
# Levels:
#   store       products as a store uses them: stops at products the
#               commissary makes (M-CHICKEN in its own unit)
#   commissary  a product that a recipe makes is broken down through that
#               recipe into what the commissary uses to make it
#
# Safety floor: within one sold item (the item and all its options), a
# product's total never goes below zero ("No beans" when the beans came from a
# choice that was not picked). Each clamp is counted in the result.
# =============================================================================

import time
from collections import defaultdict
from datetime import date

from sqlalchemy import text

PRECEDENCE = ('parent', 'item', 'option_group', 'menu_group', 'default')
SKIP_TYPES = {'SPECIAL_REQUEST', 'TOAST_CARD_SELL', 'TOAST_CARD_RELOAD'}
MAX_DEPTH = 12
ORDER_CHUNK = 2000


def int_day(d):
    return d.year * 10000 + d.month * 100 + d.day


def day_from_int(n):
    s = str(n)
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


# ── Input: Toast sales ─────────────────────────────────────────────────────────

def iter_sales(conn, stores, first_day, last_day, dining_options=None, stats=None):
    """The selections of the good orders / checks of these stores and business days, in
    batches of whole orders (a sold item never spans two batches), so a long period never
    sits in memory at once. Voided lines are included: their whole subtree is skipped later.
    Three simple reads instead of one join: the sales tables are foreign tables, and a
    filter on one table is sent to the sales server while a join across them is not
    (tested: 11 s as a join, 0.07 s like this)."""
    params = {'stores': [str(s) for s in stores], 'd1': int_day(first_day), 'd2': int_day(last_day)}
    sql = """
        SELECT order_guid, business_date, location_id
        FROM toast_orders_head
        WHERE location_id = ANY(:stores) AND business_date BETWEEN :d1 AND :d2
          AND voided IS NOT TRUE AND deleted IS NOT TRUE AND created_in_test_mode IS NOT TRUE
    """
    if dining_options:
        sql += " AND dining_option_guid = ANY(:dos)"
        params['dos'] = [str(d) for d in dining_options]
    st = stats if stats is not None else {}
    for k in ('orders_s', 'checks_s', 'lines_s', 'build_s', 'orders', 'lines', 'batches'):
        st.setdefault(k, 0)
    t = time.perf_counter()
    orders = {r.order_guid: (int(r.business_date), r.location_id) for r in conn.execute(text(sql), params).fetchall()}
    st['orders_s'] += time.perf_counter() - t
    st['orders'] += len(orders)
    ids = sorted(orders)
    for i in range(0, len(ids), ORDER_CHUNK):
        part = ids[i:i + ORDER_CHUNK]
        t = time.perf_counter()
        bad_checks = {r.check_guid for r in conn.execute(text("""
            SELECT check_guid FROM toast_order_checks
            WHERE order_guid = ANY(:ids) AND (voided IS TRUE OR deleted IS TRUE)
        """), {'ids': part}).fetchall()}
        st['checks_s'] += time.perf_counter() - t
        t = time.perf_counter()
        rows = conn.execute(text("""
                SELECT selection_guid, parent_guid, check_guid, order_guid, depth, item_guid, item_group_guid,
                       option_group_guid, pre_modifier_guid, display_name, selection_type, quantity, voided
                FROM toast_order_selections
                WHERE order_guid = ANY(:ids)
            """), {'ids': part}).fetchall()
        st['lines_s'] += time.perf_counter() - t
        st['lines'] += len(rows)
        st['batches'] += 1
        t = time.perf_counter()
        batch = []
        for r in rows:
            if r.check_guid in bad_checks:
                continue
            bd, loc = orders[r.order_guid]
            batch.append({
                'selection_guid': r.selection_guid, 'parent_guid': r.parent_guid, 'check_guid': r.check_guid,
                'depth': r.depth or 0, 'item_guid': r.item_guid, 'item_group_guid': r.item_group_guid,
                'option_group_guid': r.option_group_guid, 'pre_modifier_guid': r.pre_modifier_guid,
                'display_name': r.display_name, 'selection_type': r.selection_type,
                'quantity': float(r.quantity or 0), 'voided': bool(r.voided),
                'business_date': bd, 'location_id': loc,
            })
        st['build_s'] += time.perf_counter() - t
        yield batch


def load_sales(conn, stores, first_day, last_day, dining_options=None):
    """All batches as one list (small periods, tests)."""
    out = []
    for b in iter_sales(conn, stores, first_day, last_day, dining_options):
        out.extend(b)
    return out


def menu_names(conn):
    """{guid: name} for every menu entity (labels in results)."""
    return {r.g: r.name for r in conn.execute(text("""
        SELECT DISTINCT ON (guid) guid::text AS g, name FROM toast_menu_entities ORDER BY guid, on_menu DESC
    """)).fetchall()}


# ── Input: a hand-built order ("what would I need") ───────────────────────────

def build_order_selections(items, day):
    """items: [{item_guid, menu_group_guid?, quantity, name?,
                options: [{guid, option_group_guid?, quantity?, name?, options: [...]}]}]
    Quantities are per plate (2 tacos with 1 queso each: item 2, option 1); they are turned
    into Toast's way (the option's quantity includes the parent's)."""
    out, n = [], [0]
    bd = int_day(day)

    def sid():
        n[0] += 1
        return f'hand-{n[0]}'

    def add_options(parent_sid, parent_qty, options, depth):
        for o in options or []:
            q = parent_qty * float(o.get('quantity') or 1)
            s = sid()
            out.append({'selection_guid': s, 'parent_guid': parent_sid, 'check_guid': 'hand', 'depth': depth,
                        'item_guid': o.get('guid'), 'item_group_guid': None,
                        'option_group_guid': o.get('option_group_guid'), 'pre_modifier_guid': None,
                        'display_name': o.get('name'), 'selection_type': 'NONE', 'quantity': q,
                        'voided': False, 'business_date': bd, 'location_id': None})
            add_options(s, q, o.get('options'), depth + 1)

    for it in items or []:
        q = float(it.get('quantity') or 0)
        if q <= 0:
            continue
        s = sid()
        out.append({'selection_guid': s, 'parent_guid': None, 'check_guid': 'hand', 'depth': 0,
                    'item_guid': it.get('item_guid'), 'item_group_guid': it.get('menu_group_guid'),
                    'option_group_guid': None, 'pre_modifier_guid': None, 'display_name': it.get('name'),
                    'selection_type': 'NONE', 'quantity': q, 'voided': False, 'business_date': bd,
                    'location_id': None})
        add_options(s, q, it.get('options'), 1)
    return out


# ── Everything the translator needs, loaded once per run ──────────────────────

class Catalog:
    def __init__(self, conn, use_drafts=False, draft_ids=None):
        """use_drafts: a recipe's draft is used instead of its published versions (what-if).
        draft_ids: only these recipes' drafts (the publish preview of one recipe)."""
        self.use_drafts = use_drafts or bool(draft_ids)
        self.units = {r.id: r.name for r in conn.execute(text("SELECT id, name FROM units")).fetchall()}
        self.products = {r.id: {'name': r.name, 'base_unit_id': r.base_unit_id}
                         for r in conn.execute(text("SELECT id, name, base_unit_id FROM products")).fetchall()}
        self.conv = {}
        for r in conn.execute(text(
                "SELECT from_unit_id, to_unit_id, conversion, product_id FROM unit_conversions WHERE conversion > 0")).fetchall():
            self.conv[(r.from_unit_id, r.to_unit_id, r.product_id)] = float(r.conversion)
        self.recipes = {r.id: {'name': r.name, 'makes_product_id': r.makes_product_id}
                        for r in conn.execute(text("SELECT id, name, makes_product_id FROM recipes")).fetchall()}
        self.makes = {v['makes_product_id']: k for k, v in self.recipes.items() if v['makes_product_id']}

        versions = {}
        for r in conn.execute(text("""
                SELECT id, recipe_id, status, effective_from, effective_to, yield_qty, yield_unit_id
                FROM recipe_versions WHERE status = 'published' OR (:drafts AND status = 'draft')
            """), {'drafts': self.use_drafts}).fetchall():
            versions[r.id] = {'id': r.id, 'recipe_id': r.recipe_id, 'status': r.status,
                              'from': r.effective_from, 'to': r.effective_to,
                              'yields': [(float(r.yield_qty), r.yield_unit_id)], 'lines': []}
        if versions:
            for r in conn.execute(text("""
                    SELECT version_id, qty, unit_id FROM recipe_yields WHERE version_id = ANY(:ids)
                """), {'ids': list(versions)}).fetchall():
                versions[r.version_id]['yields'].append((float(r.qty), r.unit_id))
            for r in conn.execute(text("""
                    SELECT version_id, position, product_id, sub_recipe_id, entered_quantity, entered_unit_id,
                           base_quantity, note
                    FROM recipe_lines WHERE version_id = ANY(:ids) ORDER BY version_id, position, id
                """), {'ids': list(versions)}).fetchall():
                versions[r.version_id]['lines'].append(_line(r, 'sub_recipe_id'))
        self.published = defaultdict(list)
        self.drafts = {}
        for v in versions.values():
            if v['status'] == 'published':
                self.published[v['recipe_id']].append(v)
            elif not draft_ids or v['recipe_id'] in draft_ids:
                self.drafts[v['recipe_id']] = v
        for lst in self.published.values():
            lst.sort(key=lambda v: v['from'])

        self.rules = defaultdict(list)
        rules = {}
        for r in conn.execute(text("""
                SELECT id, toast_guid::text AS guid, context_type, context_guid::text AS context_guid,
                       applies_to, no_usage, effective_from, effective_to
                FROM toast_map_rules
            """)).fetchall():
            rules[r.id] = {'id': r.id, 'guid': r.guid, 'context_type': r.context_type,
                           'context_guid': r.context_guid, 'applies_to': r.applies_to, 'no_usage': r.no_usage,
                           'from': r.effective_from, 'to': r.effective_to, 'lines': []}
        for r in conn.execute(text("""
                SELECT rule_id, position, product_id, recipe_id, entered_quantity, entered_unit_id, base_quantity, note
                FROM toast_map_rule_lines ORDER BY rule_id, position, id
            """)).fetchall():
            if r.rule_id in rules:
                rules[r.rule_id]['lines'].append(_line(r, 'recipe_id'))
        for ru in rules.values():
            self.rules[ru['guid']].append(ru)

        self._explode_cache = {}

    # -- units -------------------------------------------------------------------
    def factor(self, from_unit, to_unit, product_id=None):
        """1 from_unit = factor to_unit, by ONE conversion row (product-specific, then global)."""
        if from_unit is None or to_unit is None:
            return None
        if from_unit == to_unit:
            return 1.0
        for pid in ((product_id, None) if product_id else (None,)):
            v = self.conv.get((from_unit, to_unit, pid))
            if v:
                return v
            v = self.conv.get((to_unit, from_unit, pid))
            if v:
                return 1.0 / v
        return None

    def to_base(self, product_id, qty, unit_id):
        p = self.products.get(product_id)
        if not p:
            return None
        f = self.factor(unit_id, p['base_unit_id'], product_id)
        return None if f is None else qty * f

    def unit_name(self, uid):
        return self.units.get(uid) or '?'

    # -- versions ----------------------------------------------------------------
    def version_for(self, recipe_id, day):
        if self.use_drafts and recipe_id in self.drafts:
            return self.drafts[recipe_id]
        for v in self.published.get(recipe_id, ()):
            if v['from'] <= day and (v['to'] is None or day <= v['to']):
                return v
        return None

    def batches(self, version, qty, unit_id, product_id=None):
        """How many batches of the version is qty unit_id (None if no yield matches)."""
        for yq, yu in version['yields']:
            f = self.factor(unit_id, yu, product_id)
            if f is not None and yq:
                return qty * f / yq
        return None

    # -- rules -------------------------------------------------------------------
    def rule_for(self, guid, role, day, ctx):
        best, rank = None, None
        for ru in self.rules.get(guid, ()):
            if ru['applies_to'] not in ('any', role):
                continue
            if ru['from'] > day or (ru['to'] is not None and day > ru['to']):
                continue
            ct = ru['context_type']
            if ct != 'default' and ctx.get(ct) != ru['context_guid']:
                continue
            k = PRECEDENCE.index(ct)
            if rank is None or k < rank:
                best, rank = ru, k
        return best

    # -- recipes -----------------------------------------------------------------
    def explode_recipe(self, recipe_id, qty, unit_id, day, level, product_id=None, _stack=()):
        """[(product_id, base_qty, path, problem)] for qty unit_id of a recipe on a day."""
        v = self.version_for(recipe_id, day)
        name = self.recipes.get(recipe_id, {}).get('name') or f'recipe {recipe_id}'
        if v is None:
            return [(None, 0.0, (name,), f'{name}: no version for {day}')]
        if recipe_id in _stack or len(_stack) > MAX_DEPTH:
            return [(None, 0.0, (name,), f'{name}: uses itself')]
        key = (v['id'], unit_id, level, product_id)
        per_unit = self._explode_cache.get(key) if v['status'] == 'published' else None
        if per_unit is None:
            per_unit = []
            b = self.batches(v, 1.0, unit_id, product_id)
            if b is None:
                ys = ', '.join(f'{q:g} {self.unit_name(u)}' for q, u in v['yields'])
                per_unit = [(None, 0.0, (name,), f'{name}: {self.unit_name(unit_id)} is not one of its yields ({ys})')]
            else:
                for ln in v['lines']:
                    per_unit.extend(self.explode_line(ln, b, day, level, (name,), _stack + (recipe_id,)))
            if v['status'] == 'published':
                self._explode_cache[key] = per_unit
        return [(pid, q * qty, path, prob) for pid, q, path, prob in per_unit]

    def explode_line(self, ln, mult, day, level, path, stack=()):
        """A rule or recipe line, times mult -> [(product_id, base_qty, path, problem)]."""
        if ln['product_id']:
            pid = ln['product_id']
            base = ln['base_quantity'] if ln['base_quantity'] is not None else \
                self.to_base(pid, ln['entered_quantity'], ln['entered_unit_id'])
            if base is None:
                pname = self.products.get(pid, {}).get('name') or f'product {pid}'
                return [(None, 0.0, path, f"{pname}: can't convert {self.unit_name(ln['entered_unit_id'])} "
                                          f"to its base unit ({self.unit_name(self.products.get(pid, {}).get('base_unit_id'))})")]
            q = base * mult
            if level == 'commissary' and pid in self.makes and self.makes[pid] not in stack:
                rid = self.makes[pid]
                return self.explode_recipe(rid, q, self.products[pid]['base_unit_id'], day, level,
                                           product_id=pid, _stack=stack + ()) if q else []
            return [(pid, q, path, None)]
        if ln['sub_id']:
            sub = ln['sub_id']
            if ln['entered_unit_id'] is None:
                return [(None, 0.0, path, ln['note'] or 'line has no unit')]
            out = self.explode_recipe(sub, ln['entered_quantity'] * mult, ln['entered_unit_id'], day, level,
                                      _stack=stack)
            return [(pid, q, path + p, prob) for pid, q, p, prob in out]
        return [(None, 0.0, path, ln['note'] or 'line without a product or recipe')]


def _line(r, sub_col):
    return {'product_id': r.product_id, 'sub_id': getattr(r, sub_col),
            'entered_quantity': float(r.entered_quantity), 'entered_unit_id': r.entered_unit_id,
            'base_quantity': None if r.base_quantity is None else float(r.base_quantity), 'note': r.note}


# ── The translation ───────────────────────────────────────────────────────────

class Translation:
    """Feed it batches of selections (add), then read the result. Batches must hold whole
    orders (iter_sales does that)."""

    def __init__(self, cat, level='store', by_day=False, names=None):
        self.cat, self.level, self.by_day, self.names = cat, level, by_day, names or {}
        self.totals = defaultdict(float)
        self.per_day = defaultdict(float)
        self.used_in = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))  # pid -> root name -> [amount, sold]
        self.via = defaultdict(lambda: defaultdict(float))                   # pid -> "selection > recipe" -> amount
        self.unmapped = {}
        self.problems = defaultdict(lambda: {'qty_sold': 0.0, 'example': None})
        self.cover = {'items_sold': 0.0, 'items_mapped': 0.0, 'options_sold': 0.0, 'options_mapped': 0.0}
        self.skipped = defaultdict(float)
        self.floors = 0
        self.premods = 0.0
        self.count = 0

    def label(self, s):
        return self.names.get(s['item_guid']) or s['display_name'] or s['item_guid'] or '?'

    def add(self, selections):
        cat, level, label = self.cat, self.level, self.label
        totals, per_day, used_in, via = self.totals, self.per_day, self.used_in, self.via
        unmapped, problems, cover, skipped = self.unmapped, self.problems, self.cover, self.skipped
        self.count += len(selections)
        by_sid = {s['selection_guid']: s for s in selections}
        kids = defaultdict(list)
        roots = []
        for s in selections:
            p = s['parent_guid']
            if p and p in by_sid:
                kids[p].append(s)
            else:
                roots.append(s)

        for root in roots:
            if root['voided']:
                continue
            day = day_from_int(root['business_date'])
            tree = defaultdict(float)
            tree_parts = []          # (pid, amount, via label)
            root_label = label(root)
            stack = [(root, None)]
            while stack:
                s, parent = stack.pop()
                if s['voided']:
                    continue                       # voided: nothing under it either
                for k in kids.get(s['selection_guid'], ()):
                    stack.append((k, s))
                if s['selection_type'] in SKIP_TYPES or not s['item_guid']:
                    skipped[s['selection_type'] or 'no item'] += s['quantity']
                    continue
                role = 'item' if parent is None and not s['depth'] else 'option'
                guid = s['item_guid']
                ctx = {'parent': parent['item_guid'] if parent else None,
                       'item': root['item_guid'] if parent is not None else None,
                       'option_group': s['option_group_guid'],
                       'menu_group': root['item_group_guid']}
                cover['items_sold' if role == 'item' else 'options_sold'] += s['quantity']
                rule = cat.rule_for(guid, role, day, ctx)
                if rule is None:
                    u = unmapped.setdefault((guid, role), {
                        'toast_guid': guid, 'role': role, 'name': label(s), 'qty_sold': 0.0,
                        'under': defaultdict(float)})
                    u['qty_sold'] += s['quantity']
                    if parent is not None:
                        u['under'][root_label] += s['quantity']
                    continue
                cover['items_mapped' if role == 'item' else 'options_mapped'] += s['quantity']
                if s['pre_modifier_guid']:
                    self.premods += s['quantity']
                if rule['no_usage']:
                    continue
                seen = set()
                for ln in rule['lines']:
                    for pid, q, path, prob in cat.explode_line(ln, s['quantity'], day, level, (label(s),)):
                        if prob:
                            if prob not in seen:
                                seen.add(prob)
                                pr = problems[prob]
                                pr['qty_sold'] += s['quantity']
                                pr['example'] = pr['example'] or f'{root_label}' + (f' > {label(s)}' if parent else '')
                            continue
                        tree[pid] += q
                        tree_parts.append((pid, q, path))
            # safety floor: a product's total for one sold item never goes below zero
            neg = {pid for pid, v in tree.items() if v < -1e-9}
            self.floors += len(neg)
            for pid, q, path in tree_parts:
                if pid in neg:
                    continue
                totals[pid] += q
                via[pid][path] += q
                used_in[pid][root_label][0] += q
                if self.by_day:
                    per_day[(pid, root['business_date'])] += q
            for pid in tree:
                if pid not in neg and tree[pid] > 0:
                    used_in[pid][root_label][1] += root['quantity']
        return self

    def result(self):
        cat = self.cat
        products = []
        for pid, q in self.totals.items():
            if abs(q) < 1e-9:
                continue
            p = cat.products.get(pid, {})
            products.append({
                'product_id': pid, 'name': p.get('name'), 'base_qty': round(q, 6),
                'base_unit_id': p.get('base_unit_id'), 'base_unit': cat.unit_name(p.get('base_unit_id')),
                'made_by_recipe_id': cat.makes.get(pid),
                'used_in': sorted(({'item': k, 'amount': round(v[0], 6), 'sold': v[1]}
                                   for k, v in self.used_in[pid].items() if abs(v[0]) > 1e-9),
                                  key=lambda x: -abs(x['amount'])),
                'via': sorted(({'via': ' > '.join(k), 'amount': round(v, 6)}
                               for k, v in self.via[pid].items() if abs(v) > 1e-9),
                              key=lambda x: -abs(x['amount'])),
            })
        products.sort(key=lambda x: (x['name'] or '').lower())
        cover = self.cover
        res = {
            'level': self.level,
            'products': products,
            'unmapped': sorted(({**{k: v for k, v in u.items() if k != 'under'},
                                 'under': sorted(({'item': k, 'qty': v} for k, v in u['under'].items()),
                                                 key=lambda x: -x['qty'])[:5]}
                                for u in self.unmapped.values()), key=lambda x: -x['qty_sold']),
            'problems': sorted(({'problem': k, **v} for k, v in self.problems.items()), key=lambda x: -x['qty_sold']),
            'coverage': {**cover,
                         'items_pct': round(100 * cover['items_mapped'] / cover['items_sold'], 1) if cover['items_sold'] else None,
                         'options_pct': round(100 * cover['options_mapped'] / cover['options_sold'], 1) if cover['options_sold'] else None},
            'skipped': dict(self.skipped),
            'floors_applied': self.floors,
            'premodifiers_ignored': self.premods,
            'selections': self.count,
        }
        if self.by_day:
            res['by_day'] = [{'product_id': pid, 'business_date': d, 'base_qty': round(q, 6)}
                             for (pid, d), q in sorted(self.per_day.items())]
        return res


def run(cat, selections, level='store', by_day=False, names=None):
    """Translate one list of selections (a hand-built order, a test)."""
    return Translation(cat, level, by_day, names).add(selections).result()
