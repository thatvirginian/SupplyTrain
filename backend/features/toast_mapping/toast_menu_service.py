# =============================================================================
# backend/features/toast_mapping/toast_menu_service.py
# =============================================================================
# The Toast menu as SupplyTrain sees it: toast_menu_entities + toast_menu_links.
#
# Toast shows each store only the parts of the menu it uses, so the menus of
# every store (GET /menus/v2/menus) are merged by GUID. referenceIds in a
# response are only valid inside that response; everything is keyed by GUID.
#
#   parse_menus({store_guid: response})  -> MenuSnapshot (entities, links)
#   write_menu(conn, snapshot, full)     -> counts (new / updated / gone)
#   fetch_menus(store_guids)             -> {store_guid: response}   (Toast API)
#
# The tree in toast_menu_links:
#   menu > group > (sub group ...) > item > modifier group > option
#   option > modifier group > option ...   (nested modifiers)
#
# Nothing is ever deleted: an entity or link that is no longer on any menu
# gets on_menu = FALSE (old sales keep their names and mappings). full=True
# means every store was read, so anything not seen is really off the menu;
# a partial refresh (some stores) only adds and updates.
# =============================================================================

from datetime import date
from sqlalchemy import text

KINDS = ('menu', 'group', 'item', 'modifier_group', 'option')
CHUNK = 2000


class MenuSnapshot:
    def __init__(self):
        self.entities = {}     # (guid, kind) -> dict
        self.links = {}        # (parent, child) -> sort_order
        self.stores = {}       # (guid, kind) -> set(store guids)

    def add(self, guid, kind, store, name=None, mlid=None, **extra):
        if not guid:
            return
        key = (guid, kind)
        e = self.entities.setdefault(key, {'guid': guid, 'kind': kind, 'name': None, 'multi_location_id': None,
                                           'min_selections': None, 'max_selections': None})
        if name and not e['name']:
            e['name'] = name
        if mlid and not e['multi_location_id']:
            try:
                e['multi_location_id'] = int(mlid)
            except (TypeError, ValueError):
                pass
        for k, v in extra.items():
            if v is not None and e.get(k) is None:
                e[k] = v
        self.stores.setdefault(key, set()).add(store)

    def link(self, parent, child, order):
        if parent and child and (parent, child) not in self.links:
            self.links[(parent, child)] = order


def parse_menus(responses):
    """responses: {store_guid: menus v2 response}. Returns one merged MenuSnapshot."""
    snap = MenuSnapshot()
    for store, data in responses.items():
        if isinstance(data, list):
            data = data[0] if data else {}
        mg_refs = {str(k): v for k, v in (data.get('modifierGroupReferences') or {}).items()}
        mo_refs = {str(k): v for k, v in (data.get('modifierOptionReferences') or {}).items()}

        def add_modifier_groups(parent_guid, refs, depth=0):
            for n, ref in enumerate(refs or []):
                g = mg_refs.get(str(ref))
                if not g or depth > 6:
                    continue
                snap.add(g.get('guid'), 'modifier_group', store, g.get('name'), g.get('multiLocationId'),
                         min_selections=g.get('minSelections'), max_selections=g.get('maxSelections'))
                snap.link(parent_guid, g.get('guid'), n)
                for m, oref in enumerate(g.get('modifierOptionReferences') or []):
                    o = mo_refs.get(str(oref))
                    if not o:
                        continue
                    snap.add(o.get('guid'), 'option', store, o.get('name'), o.get('multiLocationId'))
                    snap.link(g.get('guid'), o.get('guid'), m)
                    add_modifier_groups(o.get('guid'), o.get('modifierGroupReferences'), depth + 1)

        def walk_groups(parent_guid, groups):
            for n, grp in enumerate(groups or []):
                snap.add(grp.get('guid'), 'group', store, grp.get('name'), grp.get('multiLocationId'))
                snap.link(parent_guid, grp.get('guid'), n)
                for m, item in enumerate(grp.get('menuItems') or []):
                    snap.add(item.get('guid'), 'item', store, item.get('name'), item.get('multiLocationId'))
                    snap.link(grp.get('guid'), item.get('guid'), m)
                    add_modifier_groups(item.get('guid'), item.get('modifierGroupReferences'))
                walk_groups(grp.get('guid'), grp.get('menuGroups'))

        for n, menu in enumerate(data.get('menus') or []):
            snap.add(menu.get('guid'), 'menu', store, menu.get('name'), menu.get('multiLocationId'))
            walk_groups(menu.get('guid'), menu.get('menuGroups'))
    return snap


def write_menu(conn, snap, full, today=None):
    """Upsert the snapshot. Returns {'new_items': [...], 'new_options': [...], counts...}."""
    today = today or date.today()
    existing = {(str(r.guid), r.kind) for r in conn.execute(text(
        "SELECT guid, kind FROM toast_menu_entities")).fetchall()}
    ents = list(snap.entities.items())
    for i in range(0, len(ents), CHUNK):
        part = ents[i:i + CHUNK]
        conn.execute(text("""
            INSERT INTO toast_menu_entities AS t
                (guid, kind, multi_location_id, name, on_menu, location_count,
                 min_selections, max_selections, first_seen, last_seen)
            SELECT g, k, m, n, TRUE, lc, mn, mx, CAST(:today AS date), CAST(:today AS date)
            FROM unnest(CAST(:guids AS uuid[]), CAST(:kinds AS text[]), CAST(:mlids AS bigint[]),
                        CAST(:names AS text[]), CAST(:lcs AS int[]), CAST(:mins AS int[]), CAST(:maxs AS int[]))
                 AS x(g, k, m, n, lc, mn, mx)
            ON CONFLICT (guid, kind) DO UPDATE SET
                name              = COALESCE(NULLIF(EXCLUDED.name, ''), t.name),
                multi_location_id = COALESCE(EXCLUDED.multi_location_id, t.multi_location_id),
                on_menu           = TRUE,
                location_count    = EXCLUDED.location_count,
                min_selections    = EXCLUDED.min_selections,
                max_selections    = EXCLUDED.max_selections,
                last_seen         = EXCLUDED.last_seen
        """), {
            'today': today,
            'guids': [e['guid'] for _, e in part],
            'kinds': [e['kind'] for _, e in part],
            'mlids': [e['multi_location_id'] for _, e in part],
            'names': [e['name'] for _, e in part],
            'lcs':   [len(snap.stores.get(k, ())) for k, _ in part],
            'mins':  [e['min_selections'] for _, e in part],
            'maxs':  [e['max_selections'] for _, e in part],
        })
    links = list(snap.links.items())
    for i in range(0, len(links), CHUNK):
        part = links[i:i + CHUNK]
        conn.execute(text("""
            INSERT INTO toast_menu_links AS l (parent_guid, child_guid, sort_order, on_menu, last_seen)
            SELECT p, c, o, TRUE, CAST(:today AS date)
            FROM unnest(CAST(:ps AS uuid[]), CAST(:cs AS uuid[]), CAST(:os AS int[])) AS x(p, c, o)
            ON CONFLICT (parent_guid, child_guid) DO UPDATE SET
                sort_order = EXCLUDED.sort_order, on_menu = TRUE, last_seen = EXCLUDED.last_seen
        """), {'today': today, 'ps': [p for (p, _), _ in part], 'cs': [c for (_, c), _ in part],
               'os': [o for _, o in part]})
    gone_entities = gone_links = 0
    if full:
        gone_entities = conn.execute(text("""
            UPDATE toast_menu_entities SET on_menu = FALSE WHERE on_menu AND last_seen < :today
        """), {'today': today}).rowcount
        gone_links = conn.execute(text("""
            UPDATE toast_menu_links SET on_menu = FALSE WHERE on_menu AND last_seen < :today
        """), {'today': today}).rowcount
    new = [k for k in snap.entities if k not in existing]
    return {
        'entities':      len(snap.entities),
        'links':         len(snap.links),
        'new_items':     sorted(snap.entities[k]['name'] or k[0] for k in new if k[1] == 'item'),
        'new_options':   len([k for k in new if k[1] == 'option']),
        'new_total':     len(new),
        'off_menu_now':  gone_entities,
        'links_off_now': gone_links,
    }


def fetch_menus(store_guids):
    """Read every store's menus from Toast. Returns ({store: response}, {store: error})."""
    from core import toast_api
    out, errors = {}, {}
    for s in store_guids:
        try:
            out[str(s)] = toast_api.get_menus(str(s))
        except toast_api.ToastError as e:
            errors[str(s)] = str(e)
    return out, errors
