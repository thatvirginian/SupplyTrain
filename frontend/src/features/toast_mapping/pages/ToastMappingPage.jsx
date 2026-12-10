// =============================================================================
// features/toast_mapping/pages/ToastMappingPage.jsx      URL: /mapping   (admins)
// =============================================================================
// First page of the recipe / Toast mapping feature: a place to SEE the live
// translator work before the editing pages are built. Three tabs:
//
//   Theoretical  pick stores + business days -> what the sales used, per
//                product (store view stops at M- products; commissary view
//                breaks them down). Click a product: which items used it.
//                Also: what sold with no mapping, and lines that couldn't be
//                used (no unit conversion, product missing ...).
//   To map       what on the menu has no mapping rule (from the menu copy,
//                instant): items grouped by menu › group, options with how
//                many places they are missing. "Add sales counts" reads one
//                store's sales (~2 s a week) to sort by what sold, and lists
//                what sold without a rule but is not on the menu copy.
//                (runs on Load only; the result stays while switching tabs)
//   Mapping      "Map" / "Edit" on Item build (the item and each option) and a
//                click on an option in To map open MappingEditor: what it uses
//                each time it is sold, everywhere (components/MappingEditor.jsx)
//   Item build   search a Toast item: its own lines, then every modifier group
//                and option with what it uses. Tick options at any depth (an
//                option's own choices open once it is ticked; pick-one groups
//                swap) and "Build one" to see the total for one plate.
//                "Found in" (right) lists every menu › group the item is on;
//                Build one uses the highlighted one.
//
// "Refresh menu from Toast" (header) reads every store's menu (~15 s) and
// updates SupplyTrain's copy of it: names, groups, options. Never recipes or
// mappings. Same as tools/sync_toast_menu.py.
//
// Both sales tabs show a timing line: seconds spent reading orders, checks
// and sale lines, building rows, translating, and other.
//
// Days are BUSINESS days. Counts are at night after close, so to match a
// count window use (start count day + 1) .. end count day.
// Data: POST /api/theoretical/run, GET /api/toast-menu/unmapped, GET /api/toast-map/queue,
//       GET /api/toast-menu/search, GET /api/toast-menu/items/<guid>/build,
//       POST /api/toast-menu/refresh
// =============================================================================
import { useState, useEffect, Fragment } from 'react'
import axios from 'axios'
import { useDebounce } from '../../../core/hooks/useDebounce.js'
import '../../../core/styles/shared-ui.css'
import './ToastMappingPage.css'
import MappingEditor from '../components/MappingEditor.jsx'

const localDay = (offset = 0) => {
  const d = new Date()
  d.setDate(d.getDate() + offset)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
const num = (v, max = 2) => (v === null || v === undefined) ? '—'
  : Number(v).toLocaleString(undefined, { maximumFractionDigits: max })
const errText = (e) => e.response?.data?.error || 'Something went wrong.'

// "orders 0.4s · sale lines 2.1s (75,120) · translating 0.9s · other 0.1s": where a run spent its time
function TimingLine({ t }) {
  if (!t) return null
  const parts = [
    [`reading sales (${num(t.lines, 0)} lines from ${t.stores} store${t.stores === 1 ? '' : 's'}` +
     (t.workers > 1 ? `, ${t.workers} at a time; slowest store ${num(t.slowest_store_s, 1)}s)` : ')'), t.read_s],
    ['translating', t.translate_s], ['other', t.other_s],
  ].filter(([, v]) => v !== undefined)
  return (
    <div className="tm-timing">
      {num(t.total_s, 1)}s: {parts.map(([k, v]) => `${k} ${num(v, 1)}s`).join(' · ')}
    </div>
  )
}

const TABS = [
  { key: 'run',   label: 'Theoretical' },
  { key: 'queue', label: 'To map' },
  { key: 'build', label: 'Item build' },
]

export default function ToastMappingPage() {
  const [tab, setTab] = useState('run')
  const [buildGuid, setBuildGuid] = useState(null)
  const [refresh, setRefresh] = useState({ busy: false, msg: null, error: null })
  const [queue, setQueue] = useState({ view: 'items', search: '', store: null, days: 7, menu: null, sales: null })   // kept while switching tabs
  const [menuKey, setMenuKey] = useState(0)          // re-mounts the tabs after a refresh
  const openItem = (guid) => { setBuildGuid(guid); setTab('build') }

  // Read every store's menu from Toast (about 15 s) and update SupplyTrain's copy.
  const refreshMenu = async () => {
    setRefresh({ busy: true, msg: null, error: null })
    try {
      const { data } = await axios.post('/api/toast-menu/refresh')
      const failed = Object.keys(data.errors || {}).length
      let msg = `Menu refreshed from ${data.stores_read} store${data.stores_read === 1 ? '' : 's'}: ` +
                `${num(data.entities, 0)} menu entries, ${num(data.new_total, 0)} new` +
                (data.new_items?.length && data.new_items.length <= 15 ? ` (new items: ${data.new_items.join(', ')})` : '') +
                `, ${num(data.off_menu_now, 0)} now off the menu.`
      if (failed) msg += ` ${failed} store${failed === 1 ? '' : 's'} could not be read, so nothing was marked off the menu.`
      setRefresh({ busy: false, msg, error: null })
      setMenuKey(k => k + 1)
      setQueue(q => ({ ...q, menu: null, sales: null }))
    } catch (e) {
      setRefresh({ busy: false, msg: null, error: errText(e) })
    }
  }

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Toast Mapping</h1>
          <p className="page-subtitle">Toast sales → mapping rules → recipes → products, calculated live</p>
        </div>
        <button className="btn btn-secondary" onClick={refreshMenu} disabled={refresh.busy}
          title="Read every store's menu from Toast and update SupplyTrain's copy">
          {refresh.busy ? 'Refreshing menu…' : 'Refresh menu from Toast'}
        </button>
      </div>
      {refresh.msg && <div className="tm-notice">{refresh.msg}</div>}
      {refresh.error && <div className="alert alert-error">{refresh.error}</div>}
      <div className="tm-tabs">
        {TABS.map(t => (
          <button key={t.key} className={`tm-tab ${tab === t.key ? 'is-active' : ''}`} onClick={() => setTab(t.key)}>
            {t.label}
          </button>
        ))}
      </div>
      <div key={menuKey}>
        {tab === 'run'   && <TheoreticalTab />}
        {tab === 'queue' && <QueueTab onOpenItem={openItem} state={queue} setState={setQueue} />}
        {tab === 'build' && <BuildTab guid={buildGuid} setGuid={setBuildGuid} />}
      </div>
    </div>
  )
}

// ── Theoretical ──────────────────────────────────────────────────────────────

function TheoreticalTab() {
  const [locations, setLocations] = useState([])
  const [store,  setStore]  = useState('all')
  const [first,  setFirst]  = useState(localDay(-7))
  const [last,   setLast]   = useState(localDay(-1))
  const [firstTime, setFirstTime] = useState('')   // '' = from the start of the first day
  const [lastTime,  setLastTime]  = useState('')   // '' = to the end of the last day
  const [level,  setLevel]  = useState('store')
  const [search, setSearch] = useState('')
  const [data,   setData]   = useState(null)
  const [busy,   setBusy]   = useState(false)
  const [error,  setError]  = useState(null)
  const [open,   setOpen]   = useState(null)

  useEffect(() => {
    axios.get('/api/locations').then(r => setLocations(r.data)).catch(() => {})
  }, [])

  const run = async () => {
    setBusy(true); setError(null); setOpen(null)
    try {
      const res = await axios.post('/api/theoretical/run', {
        source: 'sales', stores: store === 'all' ? 'all' : [store], first_day: first, last_day: last,
        first_time: firstTime || null, last_time: lastTime || null, level,
      })
      setData(res.data)
    } catch (e) {
      setError(errText(e)); setData(null)
    } finally {
      setBusy(false)
    }
  }

  const q = search.trim().toLowerCase()
  const products = (data?.products || []).filter(p => !q || (p.name || '').toLowerCase().includes(q))

  return (
    <>
      <div className="filter-bar">
        <select className="input filter-select" value={store} onChange={e => setStore(e.target.value)}>
          <option value="all">All stores</option>
          {locations.map(l => <option key={l.store_guid} value={l.store_guid}>{l.location_name}</option>)}
        </select>
        <div className="tm-when">
          <input className="input tm-date" type="date" value={first} onChange={e => setFirst(e.target.value)} aria-label="First day" />
          <input className="input tm-date" type="time" value={firstTime} onChange={e => setFirstTime(e.target.value)}
                 aria-label="Start time" title="Empty = from the start of the day" />
        </div>
        <span className="tm-to">to</span>
        <div className="tm-when">
          <input className="input tm-date" type="date" value={last} onChange={e => setLast(e.target.value)} aria-label="Last day" />
          <input className="input tm-date" type="time" value={lastTime} onChange={e => setLastTime(e.target.value)}
                 aria-label="End time" title="Empty = to the end of the day" />
        </div>
        <select className="input filter-select" value={level} onChange={e => setLevel(e.target.value)}>
          <option value="store">Store view (stops at M- products)</option>
          <option value="commissary">Commissary view (breaks M- products down)</option>
        </select>
        <button className="btn btn-primary" onClick={run} disabled={busy}>{busy ? 'Running…' : 'Run'}</button>
      </div>
      <p className="tm-hint">By when the food was made (Toast's estimated fulfillment time, not the business date), so catering counts when it goes out. Times are optional: empty means the whole day; the end time is not included. To match a count window, start the day after the first count.</p>
      {error && <div className="alert alert-error">{error}</div>}

      {data && (
        <>
          <div className="tm-summary">
            <span><b>{num(data.coverage.items_pct, 1)}%</b> of items sold mapped</span>
            <span><b>{num(data.coverage.options_pct, 1)}%</b> of options</span>
            <span>{num(data.selections, 0)} sale lines</span>
            {data.floors_applied > 0 && <span title="A product's total for one sold item would have gone below zero (a 'No' line with nothing to take from)">{data.floors_applied} floor{data.floors_applied === 1 ? '' : 's'} applied</span>}
          </div>
          <TimingLine t={data.timing} />

          <div className="filter-bar">
            <input className="input filter-search" placeholder="Find a product…" value={search} onChange={e => setSearch(e.target.value)} />
          </div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Product</th><th className="tm-num">Theoretical</th><th>Unit</th></tr></thead>
              <tbody>
                {products.map(p => (
                  <Fragment key={p.product_id}>
                    <tr className="row-link" onClick={() => setOpen(open === p.product_id ? null : p.product_id)}>
                      <td>
                        <span className="tm-caret">{open === p.product_id ? '▾' : '▸'}</span>{p.name}
                        {p.made_by_recipe_id && level === 'store' && <span className="badge badge-neutral tm-badge">commissary</span>}
                      </td>
                      <td className="tm-num">{num(p.qty ?? p.base_qty)}</td>
                      <td title={p.unit_source ? `Unit: ${p.unit_source}` : undefined}>
                        {p.unit ?? p.base_unit}
                        {p.unit && p.unit !== p.base_unit && (
                          <span className="tm-muted"> · {num(p.base_qty)} {p.base_unit}</span>
                        )}
                      </td>
                    </tr>
                    {open === p.product_id && (
                      <tr className="tm-detail"><td colSpan={3}>
                        <div className="tm-split">
                          <div>
                            <div className="tm-detail-title">Used in (sold items)</div>
                            {p.used_in.slice(0, 25).map(u => (
                              <div key={u.item} className="tm-line">
                                <span>{u.item} <span className="tm-muted">× {num(u.sold, 0)}</span></span>
                                <span className="tm-num">{num(u.qty ?? u.amount)}</span>
                              </div>
                            ))}
                          </div>
                          <div>
                            <div className="tm-detail-title">Through</div>
                            {p.via.slice(0, 25).map(v => (
                              <div key={v.via} className="tm-line">
                                <span>{v.via}</span><span className="tm-num">{num(v.qty ?? v.amount)}</span>
                              </div>
                            ))}
                          </div>
                        </div>
                      </td></tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>

          {data.unmapped.length > 0 && (
            <div className="card tm-card">
              <h2 className="tm-h2">Sold with no mapping ({data.unmapped.length})</h2>
              {data.unmapped.slice(0, 40).map(u => (
                <div key={`${u.toast_guid}:${u.role}`} className="tm-line">
                  <span>{u.name} <span className="badge badge-neutral tm-badge">{u.role}</span>
                    {u.under?.length > 0 && <span className="tm-muted"> under {u.under.map(x => x.item).join(', ')}</span>}</span>
                  <span className="tm-num">{num(u.qty_sold, 0)}</span>
                </div>
              ))}
            </div>
          )}
          {data.problems.length > 0 && (
            <div className="card tm-card">
              <h2 className="tm-h2">Lines that couldn't be used ({data.problems.length})</h2>
              <p className="tm-hint">Counted per sold line. Usually a missing unit conversion: add it on the product page.</p>
              {data.problems.slice(0, 40).map(x => (
                <div key={x.problem} className="tm-line">
                  <span>{x.problem} <span className="tm-muted">e.g. {x.example}</span></span>
                  <span className="tm-num">{num(x.qty_sold, 0)}</span>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </>
  )
}

// ── To map ───────────────────────────────────────────────────────────────────

const LIST_LIMIT = 300

function QueueTab({ onOpenItem, state, setState }) {
  const { view, search, store, days, menu, sales } = state
  const set = (patch) => setState(st => ({ ...st, ...patch }))
  const [locations, setLocations] = useState([])
  const [showAll, setShowAll] = useState(false)
  const [mapping, setMapping] = useState(null)    // {guid, role, name}: the mapping editor is open
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  // The list comes from SupplyTrain's menu copy + the rules: instant, no sales read.
  useEffect(() => {
    if (menu) return
    axios.get('/api/toast-menu/unmapped').then(r => set({ menu: r.data })).catch(e => setError(errText(e)))
  }, [menu])   // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    axios.get('/api/locations').then(r => {
      setLocations(r.data)
      setState(st => st.store ? st : { ...st, store: r.data[0]?.store_guid || 'all' })
    }).catch(() => {})
  }, [setState])

  useEffect(() => { setShowAll(false) }, [view, search])

  // Optional: what sold without a rule at one store (~2 s a week), to sort by what matters.
  const addSales = async (fresh = false) => {
    setBusy(true); setError(null)
    try {
      const r = await axios.get('/api/toast-map/queue', {
        params: { days, ...(store && store !== 'all' ? { stores: store } : {}), ...(fresh ? { fresh: 1 } : {}) },
      })
      set({ sales: r.data })
    } catch (e) {
      setError(errText(e))
    } finally {
      setBusy(false)
    }
  }

  const sold = {}
  for (const u of sales?.queue || []) sold[`${u.toast_guid}:${u.role}`] = u.qty_sold
  const soldOf = (x) => sold[`${x.toast_guid}:${x.role}`]

  const q = (search || '').trim().toLowerCase()
  const rows = (menu ? (view === 'items' ? menu.items : menu.options) : [])
    .filter(x => !q || (x.name || '').toLowerCase().includes(q))
  if (sales) rows.sort((x, y) => (soldOf(y) || 0) - (soldOf(x) || 0))
  const shown = showAll ? rows : rows.slice(0, LIST_LIMIT)

  // Sold without a rule, but not in either list (off the menu copy, an old GUID ...).
  const listed = new Set([...(menu?.items || []), ...(menu?.options || [])].map(x => `${x.toast_guid}:${x.role}`))
  const extra = (sales?.queue || []).filter(u => !listed.has(`${u.toast_guid}:${u.role}`))

  const c = menu?.counts
  const storeName = store === 'all' ? 'all stores' : (locations.find(l => l.store_guid === store)?.location_name || 'this store')

  // Items: grouped under the menu › group where they are missing (sales off) or one list (sales on).
  const itemRows = () => {
    if (sales) return shown.map(x => <ItemRow key={x.toast_guid} x={x} sold={soldOf(x)} onOpen={onOpenItem} withPlace />)
    const out = []
    let last = null
    for (const x of shown) {
      const place = x.missing_places[0]
      if (place !== last) {
        out.push(<tr key={`h:${place}:${x.toast_guid}`} className="tm-place-row"><td colSpan={3}>{place}</td></tr>)
        last = place
      }
      out.push(<ItemRow key={x.toast_guid} x={x} onOpen={onOpenItem} />)
    }
    return out
  }

  return (
    <>
      <div className="filter-bar">
        <div className="tm-seg">
          <button className={`btn btn-sm ${view === 'items' ? 'btn-primary' : 'btn-ghost'}`} onClick={() => set({ view: 'items' })}>
            Items{c ? ` (${num(c.items_unmapped + c.items_partly, 0)})` : ''}
          </button>
          <button className={`btn btn-sm ${view === 'options' ? 'btn-primary' : 'btn-ghost'}`} onClick={() => set({ view: 'options' })}>
            Options{c ? ` (${num(c.options_unmapped + c.options_partly, 0)})` : ''}
          </button>
        </div>
        <input className="input filter-search" placeholder="Filter by name…" value={search || ''} onChange={e => set({ search: e.target.value })} />
      </div>
      {c && (
        <p className="tm-hint">
          From the menu copy, as of today: {num(c.items_unmapped, 0)} of {num(c.items_on_menu, 0)} items have no rule
          {c.items_partly ? ` (${num(c.items_partly, 0)} more are mapped in some places only)` : ''};
          {' '}{num(c.options_unmapped, 0)} of {num(c.options_on_menu, 0)} options
          {c.options_partly ? ` (${num(c.options_partly, 0)} more partly)` : ''}. Click an item to open its build and map it there; click an option to map it.
        </p>
      )}

      <div className="filter-bar tm-sales-bar">
        <span className="tm-muted">Sort by what sold:</span>
        <select className="input filter-select" value={store || ''} onChange={e => set({ store: e.target.value, sales: null })}>
          {locations.map(l => <option key={l.store_guid} value={l.store_guid}>{l.location_name}</option>)}
          <option value="all">All stores (slow, about 30 s a week)</option>
        </select>
        <select className="input filter-select" value={days} onChange={e => set({ days: Number(e.target.value), sales: null })}>
          {[7, 14, 28].map(d => <option key={d} value={d}>Last {d} days</option>)}
        </select>
        <button className="btn btn-secondary" onClick={() => addSales(false)} disabled={busy || !store}>
          {busy ? 'Reading sales…' : 'Add sales counts'}
        </button>
        {sales && <button className="btn btn-ghost btn-sm" onClick={() => set({ sales: null })}>Remove</button>}
      </div>
      {sales && (
        sales.cached
          ? <div className="tm-timing">
              Sales counts for {storeName} from {Math.max(1, Math.round(sales.saved_seconds_ago / 60))} min ago (kept 5 minutes).{' '}
              <button className="btn btn-ghost btn-sm" onClick={() => addSales(true)} disabled={busy}>Read sales again</button>
            </div>
          : <TimingLine t={sales.timing} />
      )}
      {error && <div className="alert alert-error">{error}</div>}
      {!menu && !error && <p className="tm-muted">Loading the menu…</p>}

      {menu && (
        <div className="table-wrap">
          <table>
            <thead>
              {view === 'items'
                ? <tr><th>Item</th><th>Missing a rule in</th>{sales ? <th className="tm-num">Sold</th> : <th />}</tr>
                : <tr><th>Option</th><th>Missing a rule</th><th>Under</th>{sales && <th className="tm-num">Sold</th>}</tr>}
            </thead>
            <tbody>
              {view === 'items' ? itemRows() : shown.map(x => (
                <tr key={x.toast_guid} className="row-link" onClick={() => setMapping({ guid: x.toast_guid, role: 'option', name: x.name })}>
                  <td>{x.name}</td>
                  <td className="tm-muted">
                    {x.places_missing === x.places_total ? 'everywhere' : `${num(x.places_missing, 0)} of ${num(x.places_total, 0)} places`}
                  </td>
                  <td className="tm-muted">{x.under.join(', ')}{x.under_count > x.under.length ? ` + ${num(x.under_count - x.under.length, 0)} more` : ''}</td>
                  {sales && <td className="tm-num">{soldOf(x) ? num(soldOf(x), 0) : ''}</td>}
                </tr>
              ))}
              {rows.length === 0 && <tr><td colSpan={4} className="tm-muted">Nothing here.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > shown.length && (
        <button className="btn btn-ghost btn-sm" onClick={() => setShowAll(true)}>Show all {num(rows.length, 0)}</button>
      )}

      {sales && extra.length > 0 && (
        <>
          <h3 className="tm-h2 tm-extra-title">Sold without a rule, not on the menu copy</h3>
          <p className="tm-hint">Removed from Toast since, or sold under an older GUID. They still count in usage once mapped.</p>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Sold as</th><th>Name</th><th className="tm-num">Sold</th><th>Under</th></tr></thead>
              <tbody>
                {extra.map(u => (
                  <tr key={`${u.toast_guid}:${u.role}`}>
                    <td><span className="badge badge-neutral">{u.role}</span></td>
                    <td>{u.name}</td>
                    <td className="tm-num">{num(u.qty_sold, 0)}</td>
                    <td className="tm-muted">{(u.under || []).map(x => x.item).join(', ')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {mapping && <MappingEditor {...mapping} onClose={() => setMapping(null)}
        onSaved={() => axios.get('/api/toast-menu/unmapped').then(r => set({ menu: r.data })).catch(() => {})} />}
    </>
  )
}

function ItemRow({ x, sold, onOpen, withPlace }) {
  const partly = x.missing_places.length < x.places_total
  return (
    <tr className="row-link" onClick={() => onOpen(x.toast_guid)}>
      <td>{x.name}{partly && <span className="tm-muted"> · mapped in {x.places_total - x.missing_places.length} of {x.places_total} places</span>}</td>
      <td className="tm-muted">{withPlace ? x.missing_places.join(' · ') : (x.missing_places.length > 1 ? `also ${x.missing_places.slice(1).join(' · ')}` : '')}</td>
      <td className="tm-num">{sold ? num(sold, 0) : ''}</td>
    </tr>
  )
}

// ── Item build ───────────────────────────────────────────────────────────────

function RuleLines({ rule }) {
  if (!rule) return <span className="tm-unmapped">no mapping</span>
  if (rule.no_usage) return <span className="tm-muted">uses nothing</span>
  return (
    <span>
      {rule.lines.map((l, i) => (
        <span key={i} className={`tm-chip ${l.quantity < 0 ? 'is-minus' : ''}`} title={l.note || ''}>
          {l.quantity > 0 ? '+' : ''}{num(l.quantity)} {l.unit} {l.name || '(missing)'}{l.recipe_id ? ' (recipe)' : ''}
        </span>
      ))}
      {rule.context_type !== 'default' && <span className="tm-muted"> · {rule.context_type.replace('_', ' ')}</span>}
    </span>
  )
}

// A pick is keyed by its path (parent path / group : option), because the same option
// (Small, Coke ...) sits under several parents and each one is a separate choice.
const ROOT = 'root'
const pickKey = (parentKey, groupGuid, optGuid) => `${parentKey}/${groupGuid}:${optGuid}`

// One row per menu › group the item sits in (a group on two menus gives two rows).
function placesOf(build) {
  const out = []
  for (const g of build.menu_groups || []) {
    const menus = (g.under || '').split(' | ').filter(Boolean)
    if (!menus.length) out.push({ key: g.guid, group_guid: g.guid, menu: '', group: g.name })
    for (const m of menus) out.push({ key: `${g.guid}|${m}`, group_guid: g.guid, menu: m, group: g.name })
  }
  // the same menu › group names can come from more than one store's menu: show each once
  const seen = new Set()
  return out.filter(p => { const k = `${p.menu}|${p.group}`; if (seen.has(k)) return false; seen.add(k); return true })
    .sort((a, b) => (a.menu + a.group).localeCompare(b.menu + b.group))
}

function BuildTab({ guid, setGuid }) {
  const [search, setSearch] = useState('')
  const debounced = useDebounce(search, 300)
  const [results, setResults] = useState([])
  const [build, setBuild] = useState(null)
  const [picked, setPicked] = useState({})        // pick key -> true
  const [placeKey, setPlaceKey] = useState(null)
  const [plate, setPlate] = useState(null)
  const [mapping, setMapping] = useState(null)    // {guid, role, name}: the mapping editor is open
  const [error, setError] = useState(null)

  useEffect(() => {
    if (!debounced.trim()) { setResults([]); return }
    axios.get('/api/toast-menu/search', { params: { q: debounced, kind: 'item' } })
      .then(r => setResults(r.data.results)).catch(() => setResults([]))
  }, [debounced])

  useEffect(() => {
    setBuild(null); setPicked({}); setPlate(null); setError(null); setPlaceKey(null)
    if (!guid) return
    axios.get(`/api/toast-menu/items/${guid}/build`).then(r => setBuild(r.data)).catch(e => setError(errText(e)))
  }, [guid])

  useEffect(() => { setPlate(null) }, [picked, placeKey])

  // After a mapping is saved: reload the build, keeping the ticked options.
  const refreshBuild = () => {
    if (guid) axios.get(`/api/toast-menu/items/${guid}/build`).then(r => { setBuild(r.data); setPlate(null) }).catch(() => {})
  }
  const mapBtn = (g, role, name, rule) => (
    <button type="button" className="btn btn-ghost btn-sm tm-map-btn"
      onClick={e => { e.preventDefault(); e.stopPropagation(); setMapping({ guid: g, role, name }) }}>
      {rule ? 'Edit' : 'Map'}
    </button>
  )

  const places = build ? placesOf(build) : []
  const place = places.find(p => p.key === placeKey) || places[0]

  // Tick / untick. Unticking drops everything picked under it. A pick-one group swaps
  // the choice; a group that allows several stops at its maximum.
  const toggle = (parentKey, group, opt) => setPicked(prev => {
    const key = pickKey(parentKey, group.guid, opt.guid)
    const n = { ...prev }
    const drop = (k) => { for (const x of Object.keys(n)) if (x === k || x.startsWith(k + '/')) delete n[x] }
    if (n[key]) { drop(key); return n }
    const max = group.max_selections || null
    const siblings = group.options.map(o => pickKey(parentKey, group.guid, o.guid)).filter(k => n[k])
    if (max === 1) siblings.forEach(drop)
    else if (max && siblings.length >= max) return prev
    n[key] = true
    return n
  })

  // The picks as the nested order Build one sends.
  const collect = (groups, parentKey) => {
    const out = []
    for (const g of groups || []) for (const o of g.options) {
      const k = pickKey(parentKey, g.guid, o.guid)
      if (picked[k]) out.push({ guid: o.guid, option_group_guid: g.guid, name: o.name, options: collect(o.groups, k) })
    }
    return out
  }

  // Required groups (on the item or under a picked option) that are still short.
  const missing = (groups, parentKey, trail) => (groups || []).flatMap(g => {
    const chosen = g.options.filter(o => picked[pickKey(parentKey, g.guid, o.guid)])
    const here = (g.min_selections || 0) > chosen.length ? [`${trail}${g.name}`] : []
    return here.concat(chosen.flatMap(o => missing(o.groups, pickKey(parentKey, g.guid, o.guid), `${trail}${o.name} › `)))
  })
  const short = build ? missing(build.modifier_groups, ROOT, '') : []
  const pickCount = Object.keys(picked).length

  const buildOne = async () => {
    try {
      const res = await axios.post('/api/theoretical/run', {
        source: 'order',
        items: [{ item_guid: build.guid, menu_group_guid: place?.group_guid, quantity: 1, name: build.name,
                  options: collect(build.modifier_groups, ROOT) }],
      })
      setPlate(res.data)
    } catch (e) { setError(errText(e)) }
  }

  const renderGroups = (groups, parentKey, depth) => groups.map(g => {
    const keys = g.options.map(o => pickKey(parentKey, g.guid, o.guid))
    const count = keys.filter(k => picked[k]).length
    const max = g.max_selections || null
    const isShort = (g.min_selections || 0) > count
    return (
      <div key={`${parentKey}/${g.guid}`} className="tm-group" style={{ marginLeft: depth ? 22 : 0 }}>
        <div className="tm-group-name">{g.name}
          <span className={isShort ? 'tm-short' : 'tm-muted'}> · pick {g.min_selections ?? 0}–{max ?? 'any'}</span>
        </div>
        {g.options.map((o, i) => {
          const k = keys[i]
          const on = !!picked[k]
          const full = !on && max > 1 && count >= max
          return (
            <div key={k}>
              <label className={`tm-option ${full ? 'is-disabled' : ''}`}>
                <input type="checkbox" checked={on} disabled={full} onChange={() => toggle(parentKey, g, o)} />
                <span className="tm-option-name">{o.name}</span>
                <RuleLines rule={o.rule} />
                {mapBtn(o.guid, 'option', o.name, o.rule)}
                {o.other_places?.length > 0 && <span className="tm-muted"> · {o.other_places.length} other place{o.other_places.length === 1 ? '' : 's'}</span>}
                {!on && o.groups?.length > 0 && <span className="tm-muted"> · {o.groups.length} more choice{o.groups.length === 1 ? '' : 's'} when picked</span>}
              </label>
              {on && o.groups?.length > 0 && renderGroups(o.groups, k, depth + 1)}
            </div>
          )
        })}
      </div>
    )
  })

  return (
    <>
      <div className="filter-bar">
        <input className="input filter-search" placeholder="Find a Toast item…" value={search} onChange={e => setSearch(e.target.value)} />
      </div>
      {results.length > 0 && !build && (
        <div className="card tm-card">
          {results.map(r => (
            <div key={r.guid} className="tm-line row-link" onClick={() => { setGuid(r.guid); setSearch('') }}>
              <span>{r.name} <span className="tm-muted">{r.found_in}</span></span>
              <span>{r.mapped ? <span className="badge badge-neutral">mapped</span> : <span className="tm-unmapped">not mapped</span>}</span>
            </div>
          ))}
        </div>
      )}
      {error && <div className="alert alert-error">{error}</div>}
      {build && (
        <div className="card tm-card">
          <div className="tm-build-head">
            <h2 className="tm-h2">{build.name}</h2>
            <button className="btn btn-ghost btn-sm" onClick={() => setGuid(null)}>✕</button>
          </div>
          <div className="tm-build-grid">
            <div className="tm-build-main">
              <div className="tm-item-rule"><b>Always:</b> <RuleLines rule={build.rule} /> {mapBtn(build.guid, 'item', build.name, build.rule)}</div>
              {renderGroups(build.modifier_groups, ROOT, 0)}
              <div className="tm-build-actions">
                <button className="btn btn-primary" onClick={buildOne}>Build one ({pickCount} option{pickCount === 1 ? '' : 's'})</button>
                {short.length > 0 && (
                  <div className="tm-warn">Still needs a pick: {short.join(', ')}. Build one will leave {short.length === 1 ? 'it' : 'them'} off the plate.</div>
                )}
              </div>
              {plate && (
                <div className="tm-plate">
                  <div className="tm-detail-title">One plate uses</div>
                  {plate.products.map(p => (
                    <div key={p.product_id} className="tm-line"><span>{p.name}</span><span className="tm-num">{num(p.base_qty, 3)} {p.base_unit}</span></div>
                  ))}
                  {plate.unmapped.map(u => <div key={`${u.toast_guid}:${u.role}`} className="tm-line tm-unmapped"><span>{u.name}: no mapping</span></div>)}
                  {plate.problems.map(x => <div key={x.problem} className="tm-line tm-unmapped"><span>{x.problem}</span></div>)}
                </div>
              )}
            </div>
            <aside className="tm-found">
              <div className="tm-detail-title">Found in</div>
              {places.length === 0 && <div className="tm-muted">Not on any menu right now.</div>}
              {places.map(p => (
                <button key={p.key} type="button" className={`tm-place ${p.key === place?.key ? 'is-on' : ''}`}
                        onClick={() => setPlaceKey(p.key)}>
                  <span>{p.menu || '(no menu)'}</span>
                  <span className="tm-muted">› {p.group}</span>
                </button>
              ))}
              {places.length > 1 && <div className="tm-muted tm-found-note">Build one uses the highlighted place.</div>}
              {build.location_count > 0 && (
                <div className="tm-muted tm-found-note">On {build.location_count} store menu{build.location_count === 1 ? '' : 's'}.</div>
              )}
            </aside>
          </div>
        </div>
      )}
      {mapping && <MappingEditor {...mapping} onClose={() => setMapping(null)} onSaved={refreshBuild} />}
    </>
  )
}
