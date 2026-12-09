#!/usr/bin/env python3
# =============================================================================
# backend/tools/import_recipes_and_mappings.py
# =============================================================================
# ONE-TIME import of the MarginEdge recipes and Toast mappings into the new
# recipe tables (2026-12-07_recipes_and_toast_mapping.sql must have run).
#
#   cd backend
#   python tools/sync_toast_menu.py                       # first: the menu
#   python tools/import_recipes_and_mappings.py --dry-run # check, write nothing
#   python tools/import_recipes_and_mappings.py           # import
#
# Reads tools/data/recipe_import_2026-12-07.json, which was built from the
# MarginEdge exports with the decisions already applied:
#   - MarginEdge recipe types are not kept (the type becomes a tag)
#   - a commissary recipe that matches a product "makes" it; lines that used
#     the recipe use the product instead (store view stops at M- products)
#   - one-line wrapper recipes used by mappings (Oz-M-Chicken, 1 Whole Egg ...)
#     are not recipes any more: the mapping line points straight at the
#     product, amount x the old scale
#   - old mapping keys became rules by GUID (sizes: on the size option, in
#     the context of the item; chips sizes per menu group; nested modifiers:
#     in the context of the parent)
#
# Everything starts as version 1 / rules effective from --effective-from
# (default: the first business date in the Toast sales, else 2025-01-01).
# Known fixes afterwards are CORRECTIONS to version 1 (same start date).
#
# Products and units are matched against THIS database:
#   - a product that is not in products  -> the line is kept with a note
#     (no product), so nothing is lost; it shows as "can't use" in reports
#   - a unit SupplyTrain does not have   -> the same, with a note
#   - no direct conversion to the product's base unit -> the line is kept,
#     base quantity empty, flagged (reports refuse it, never guess)
# Every such line is listed in import_review.csv (written next to this file).
#
# Refuses to run when recipes or rules already exist.
# =============================================================================
import argparse, csv, json, os, sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from sqlalchemy import text                                   # noqa: E402
from core.database import engine                              # noqa: E402
from core.units import load_base_units, load_conversion_map, base_factor  # noqa: E402

DATA = os.path.join(HERE, 'data', 'recipe_import_2026-12-07.json')
WHO = 'import 2026-12-07'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default=DATA)
    ap.add_argument('--effective-from', help='YYYY-MM-DD (default: first Toast business date)')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    with open(a.data, encoding='utf-8') as f:
        data = json.load(f)

    if a.effective_from:
        start = date.fromisoformat(a.effective_from)
    else:
        with engine.connect() as c:   # its own connection: a failed read must not spoil the import's transaction
            start = first_sales_day(c)
    print(f'Everything starts on {start}.')

    with engine.connect() as conn:
        trans = conn.begin()          # one transaction: committed at the end, or rolled back (dry run / error)
        n = conn.execute(text("SELECT (SELECT count(*) FROM recipes) + (SELECT count(*) FROM toast_map_rules)")).scalar()
        if n:
            sys.exit('Recipes or mapping rules already exist; this import only runs on empty tables.')

        units = {r.name: r.id for r in conn.execute(text(
            "SELECT id, name FROM units WHERE product_id IS NULL AND active")).fetchall()}
        pids = {l.get('product_id') for r in data['recipes'] for l in r['lines']} | \
               {l.get('product_id') for r in data['rules'] for l in r['lines']} | \
               {r.get('makes_product_id') for r in data['recipes']}
        pids.discard(None)
        products = {r.id: r.name for r in conn.execute(text(
            "SELECT id, name FROM products WHERE id = ANY(:ids)"), {'ids': list(pids)}).fetchall()}
        base = load_base_units(conn, list(products))
        conv = load_conversion_map(conn, list(products), list(units.values()), list(set(base.values())))
        review = []

        def product_line(l, where):
            """-> (product_id, qty, unit_id, base_qty, base_unit_id, note)"""
            pid, q, u = l.get('product_id'), l['qty'], l.get('unit')
            uid = units.get(u) if u else None
            if pid not in products:
                note = f"product {pid} {l.get('product_name')} is not in SupplyTrain"
                review.append({**where, 'line': f"{q} {u or '?'} {l.get('product_name')}", 'problem': note})
                return None, q, uid, None, None, note
            if uid is None:
                note = l.get('note') or f'unit {u} is not in SupplyTrain'
                review.append({**where, 'line': f"{q} ? {products[pid]}", 'problem': note})
                return pid, q, None, None, None, note
            f = base_factor(conv, uid, base.get(pid), pid)
            if f is None:
                note = f"no {u} conversion to this product's base unit"
                review.append({**where, 'line': f"{q} {u} {products[pid]}", 'problem': note})
                return pid, q, uid, None, None, note
            return pid, q, uid, q * f, base[pid], None

        # recipes ---------------------------------------------------------------
        rid = {}
        claimed = set()
        for r in data['recipes']:
            makes = r.get('makes_product_id')
            note = r.get('notes')
            if makes and (makes not in products or makes in claimed):
                note = (note + '; ' if note else '') + f'makes product {makes} not set (missing or already made by another recipe)'
                makes = None
            if makes:
                claimed.add(makes)
            rid[r['ref']] = conn.execute(text("""
                INSERT INTO recipes (name, makes_product_id, tags, notes, source_ref, created_by)
                VALUES (:n, :m, CAST(:t AS text[]), :notes, :ref, :who) RETURNING id
            """), {'n': r['name'], 'm': makes, 't': r['tags'], 'notes': note, 'ref': r['ref'], 'who': WHO}).scalar()
        for r in data['recipes']:
            y = r['yield']
            yu = units.get(y['unit'])
            if yu is None:
                sys.exit(f"Recipe {r['name']}: yield unit {y['unit']} is not in SupplyTrain")
            vid = conn.execute(text("""
                INSERT INTO recipe_versions (recipe_id, version_no, status, effective_from, yield_qty, yield_unit_id,
                                             created_by, published_by, published_at)
                VALUES (:r, 1, 'published', :d, :q, :u, :who, :who, now()) RETURNING id
            """), {'r': rid[r['ref']], 'd': start, 'q': y['qty'], 'u': yu, 'who': WHO}).scalar()
            for ay in r['alt_yields']:
                if units.get(ay['unit']) and units[ay['unit']] != yu:
                    conn.execute(text("""
                        INSERT INTO recipe_yields (version_id, qty, unit_id) VALUES (:v, :q, :u)
                        ON CONFLICT (version_id, unit_id) DO NOTHING
                    """), {'v': vid, 'q': ay['qty'], 'u': units[ay['unit']]})
            for l in r['lines']:
                where = {'kind': 'recipe', 'name': r['name']}
                if l.get('recipe_ref') or (not l.get('product_id') and l.get('note')):
                    sub = rid.get(l.get('recipe_ref'))
                    uid = units.get(l.get('unit')) if l.get('unit') else None
                    note = l.get('note') if (sub is None or uid is None) else None
                    if note:
                        review.append({**where, 'line': f"{l['qty']} {l.get('unit') or '?'} {l.get('recipe_name') or ''}", 'problem': note})
                    conn.execute(text("""
                        INSERT INTO recipe_lines (version_id, position, sub_recipe_id, entered_quantity, entered_unit_id, note)
                        VALUES (:v, :p, :s, :q, :u, :note)
                    """), {'v': vid, 'p': l['pos'], 's': sub, 'q': l['qty'], 'u': uid,
                           'note': note or (None if sub else 'sub-recipe missing')})
                else:
                    pid, q, uid, bq, bu, note = product_line(l, where)
                    conn.execute(text("""
                        INSERT INTO recipe_lines (version_id, position, product_id, entered_quantity, entered_unit_id,
                                                  base_quantity, base_unit_id, note)
                        VALUES (:v, :p, :pid, :q, :u, :bq, :bu, :note)
                    """), {'v': vid, 'p': l['pos'], 'pid': pid, 'q': q, 'u': uid, 'bq': bq, 'bu': bu,
                           'note': note if (pid is None or uid is None) else None})

        # rules -----------------------------------------------------------------
        for r in data['rules']:
            rule_id = conn.execute(text("""
                INSERT INTO toast_map_rules (toast_guid, context_type, context_guid, applies_to, no_usage,
                                             effective_from, notes, source_ref, created_by, updated_by)
                VALUES (CAST(:g AS uuid), :ct, CAST(:cg AS uuid), :ap, :nu, :d, :notes, :src, :who, :who)
                RETURNING id
            """), {'g': r['toast_guid'], 'ct': r['context_type'], 'cg': r['context_guid'], 'ap': r['applies_to'],
                   'nu': r['no_usage'], 'd': start, 'notes': r.get('notes'), 'src': r.get('source_ref'),
                   'who': WHO}).scalar()
            for n, l in enumerate(r['lines']):
                where = {'kind': 'mapping', 'name': r.get('source_ref') or r['toast_guid']}
                if l.get('check'):
                    review.append({**where, 'line': f"{l['qty']} {l.get('unit')} {l.get('product_name') or l.get('recipe_name')}",
                                   'problem': l['check']})
                if l.get('recipe_ref'):
                    sub = rid.get(l['recipe_ref']); uid = units.get(l.get('unit'))
                    conn.execute(text("""
                        INSERT INTO toast_map_rule_lines (rule_id, position, recipe_id, entered_quantity, entered_unit_id, note)
                        VALUES (:r, :p, :s, :q, :u, :note)
                    """), {'r': rule_id, 'p': n, 's': sub, 'q': l['qty'], 'u': uid,
                           'note': None if (sub and uid) else (l.get('note') or 'recipe or unit missing')})
                else:
                    pid, q, uid, bq, bu, note = product_line(l, where)
                    conn.execute(text("""
                        INSERT INTO toast_map_rule_lines (rule_id, position, product_id, entered_quantity, entered_unit_id,
                                                          base_quantity, base_unit_id, note)
                        VALUES (:r, :p, :pid, :q, :u, :bq, :bu, :note)
                    """), {'r': rule_id, 'p': n, 'pid': pid, 'q': q, 'u': uid, 'bq': bq, 'bu': bu,
                           'note': note if pid is None or uid is None else None})

        conn.execute(text("""
            INSERT INTO recipe_change_log (changed_by, object_type, action, summary, details)
            VALUES (:who, 'import', 'imported', :s, CAST(:d AS jsonb))
        """), {'who': WHO, 's': f"{len(data['recipes'])} recipes, {len(data['rules'])} mapping rules from MarginEdge",
               'd': json.dumps({'effective_from': start.isoformat(), 'report': data.get('report')})})

        out = os.path.join(HERE, 'import_review.csv')
        with open(out, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=['kind', 'name', 'line', 'problem'])
            w.writeheader(); w.writerows(review)
        counts = {}
        for x in review:
            k = x['problem'].split(' is not')[0] if 'is not in SupplyTrain' in x['problem'] and x['problem'].startswith('product') \
                else x['problem']
            k = 'product not in SupplyTrain' if k.startswith('product ') else k
            counts[k] = counts.get(k, 0) + 1
        if a.dry_run:
            trans.rollback()
        else:
            trans.commit()
        print(f"{len(data['recipes'])} recipes, {len(data['rules'])} rules"
              f"{' (dry run: nothing saved)' if a.dry_run else ''}. To review ({out}):")
        for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
            print(f'  {v:5}  {k}')


def first_sales_day(conn):
    try:
        d = conn.execute(text("SELECT min(business_date) FROM toast_orders_head WHERE business_date > 20000000")).scalar()
        if d:
            s = str(d)
            return date(int(s[:4]), int(s[4:6]), int(s[6:]))
    except Exception as e:                       # sales database not reachable
        print(f'(could not read the first sales day: {e})')
    return date(2025, 1, 1)


if __name__ == '__main__':
    main()
