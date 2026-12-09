# =============================================================================
# backend/features/recipes/recipe_service.py
# =============================================================================
# Shared rules for recipes and mapping rules: checking lines, dated versions,
# the change log. Used by recipe_routes.py and toast_mapping/mapping_rule_routes.py.
#
# LINES
#   check_product_line(conn, product_id, qty, unit_id) -> (base_qty, base_unit_id) or raises LineError
#       one direct conversion to the product's base unit (core/units.py), else refused
#   check_recipe_line(conn, recipe_id, unit_id, day=None)          -> None or raises LineError
#       the unit must be one of the recipe's yield units, or convert to one by ONE
#       global conversion
#
# DATES ("a chain" = the published versions of one recipe, or the rules of one
# Toast GUID + applies_to + context). Exactly one member applies on any date.
#   place_new(chain, start)        -> (replaced ids, {id: new effective_to}, end of the new one)
#       a new member starting on `start`: the one before it ends the day before;
#       a member starting the SAME day is replaced (a correction); the new one
#       ends the day before the next member, or stays open
#   move_start(chain, member_id, start) -> {id: new effective_to} (raises DateError)
#       backdating / moving a start; the neighbour before follows so nothing
#       overlaps and no gap opens
#
# log(conn, who, object_type, object_id, action, summary, details)
# =============================================================================

import json
from datetime import timedelta

from sqlalchemy import text

from core.units import load_base_units, load_conversion_map, base_factor

ONE_DAY = timedelta(days=1)


class LineError(Exception):
    pass


class DateError(Exception):
    pass


def unit_name(conn, unit_id):
    return conn.execute(text("SELECT name FROM units WHERE id = :u"), {'u': unit_id}).scalar() or f'unit {unit_id}'


def check_product_line(conn, product_id, qty, unit_id):
    p = conn.execute(text("SELECT id, name, base_unit_id FROM products WHERE id = :p"), {'p': product_id}).fetchone()
    if not p:
        raise LineError(f'Product {product_id} does not exist')
    if unit_id is None:
        raise LineError(f'{p.name}: pick a unit')
    conv = load_conversion_map(conn, [p.id], [unit_id], [p.base_unit_id])
    f = base_factor(conv, unit_id, p.base_unit_id, p.id)
    if f is None:
        raise LineError(f"{p.name}: no conversion from {unit_name(conn, unit_id)} to its base unit "
                        f"({unit_name(conn, p.base_unit_id)}). Add one on the product page first.")
    return float(qty) * f, p.base_unit_id


def recipe_yields(conn, recipe_id, use_draft=False):
    """Yield units of the recipe's current published version (or its draft)."""
    v = conn.execute(text("""
        SELECT id, yield_qty, yield_unit_id FROM recipe_versions
        WHERE recipe_id = :r AND (
              (:d AND status = 'draft')
           OR (status = 'published' AND effective_from <= CURRENT_DATE
               AND (effective_to IS NULL OR effective_to >= CURRENT_DATE)))
        ORDER BY (status = 'draft') DESC LIMIT 1
    """), {'r': recipe_id, 'd': bool(use_draft)}).fetchone()
    if not v:
        return []
    ys = [(float(v.yield_qty), v.yield_unit_id)]
    ys += [(float(r.qty), r.unit_id) for r in conn.execute(text(
        "SELECT qty, unit_id FROM recipe_yields WHERE version_id = :v"), {'v': v.id}).fetchall()]
    return ys


def check_recipe_line(conn, recipe_id, unit_id):
    r = conn.execute(text("SELECT id, name FROM recipes WHERE id = :r"), {'r': recipe_id}).fetchone()
    if not r:
        raise LineError(f'Recipe {recipe_id} does not exist')
    if unit_id is None:
        raise LineError(f'{r.name}: pick a unit')
    ys = recipe_yields(conn, recipe_id) or recipe_yields(conn, recipe_id, use_draft=True)
    if not ys:
        raise LineError(f'{r.name} has no version yet')
    yunits = [u for _, u in ys]
    if unit_id in yunits:
        return
    conv = load_conversion_map(conn, [0], [unit_id], yunits)
    for yu in yunits:
        if base_factor(conv, unit_id, yu, None) is not None:
            return
    names = ', '.join(unit_name(conn, u) for u in yunits)
    raise LineError(f"{r.name} is measured in {names}; {unit_name(conn, unit_id)} doesn't convert to any of them. "
                    f"Use one of those units or add an alternate yield to {r.name}.")


def uses_recipe(conn, recipe_id, target_id, seen=None):
    """True when recipe_id (any current or draft version) uses target_id, directly or deeper."""
    seen = seen or set()
    if recipe_id in seen:
        return False
    seen.add(recipe_id)
    subs = [r[0] for r in conn.execute(text("""
        SELECT DISTINCT l.sub_recipe_id FROM recipe_lines l JOIN recipe_versions v ON v.id = l.version_id
        WHERE v.recipe_id = :r AND v.status IN ('draft', 'published') AND l.sub_recipe_id IS NOT NULL
    """), {'r': recipe_id}).fetchall()]
    return target_id in subs or any(uses_recipe(conn, s, target_id, seen) for s in subs)


# ── dated chains ──────────────────────────────────────────────────────────────

def place_new(chain, start):
    """chain: [{'id', 'from', 'to'}]. See the header."""
    chain = sorted(chain, key=lambda m: m['from'])
    replaced = [m['id'] for m in chain if m['from'] == start]
    before = [m for m in chain if m['from'] < start]
    after = [m for m in chain if m['from'] > start]
    updates = {}
    if before:
        prev = before[-1]
        if prev['to'] is None or prev['to'] >= start:
            updates[prev['id']] = start - ONE_DAY
    new_end = after[0]['from'] - ONE_DAY if after else None
    if replaced and not after:
        same = [m for m in chain if m['id'] in replaced]
        if same and same[0]['to'] is not None:
            new_end = same[0]['to']        # a correction keeps the replaced one's end
    return replaced, updates, new_end


def move_start(chain, member_id, start):
    chain = sorted(chain, key=lambda m: m['from'])
    idx = next((i for i, m in enumerate(chain) if m['id'] == member_id), None)
    if idx is None:
        raise DateError('Not found')
    me = chain[idx]
    prev = chain[idx - 1] if idx > 0 else None
    if me['to'] is not None and start > me['to']:
        raise DateError(f"It ends on {me['to']}; the start can't be after that")
    if prev and start <= prev['from']:
        raise DateError(f"The one before it starts on {prev['from']}; pick a later day, or change that one "
                        f"(or publish a correction) instead")
    updates = {}
    if prev and (prev['to'] is None or prev['to'] >= me['from'] - ONE_DAY):
        updates[prev['id']] = start - ONE_DAY
    return updates


def log(conn, who, object_type, object_id, action, summary, details=None):
    conn.execute(text("""
        INSERT INTO recipe_change_log (changed_by, object_type, object_id, action, summary, details)
        VALUES (:w, :t, :i, :a, :s, CAST(:d AS jsonb))
    """), {'w': who, 't': object_type, 'i': object_id, 'a': action, 's': summary,
           'd': json.dumps(details, default=str) if details is not None else None})
