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
//   To map       what sold without a mapping rule lately, most sold first
//                (runs on Load only; the result stays while switching tabs)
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
// Data: POST /api/theoretical/run, GET /api/toast-map/queue,
//       GET /api/toast-menu/search, GET /api/toast-menu/items/<guid>/build,
//       POST /api/toast-menu/refresh
// =============================================================================
import { useState, useEffect, Fragment } from 'react'
import axios from 'axios'
import { useDebounce } from '../../../core/hooks/useDebounce.js'
import '../../../core/styles/shared-ui.css'
import './ToastMappingPage.css'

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
  const [queue, setQueue] = useState({ days: 7, data: null })   // kept while switching tabs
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
      setQueue(q => ({ ...q, data: null }))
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
        source: 'sales', stores: store === 'all' ? 'all' : [store], first_day: first, last_day: last, level,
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
        <input className="input tm-date" type="date" value={first} onChange={e => setFirst(e.target.value)} aria-label="First business day" />
        <span className="tm-to">to</span>
        <input className="input tm-date" type="date" value={last} onChange={e => setLast(e.target.value)} aria-label="Last business day" />
        <select className="input filter-select" value={level} onChange={e => setLevel(e.target.value)}>
          <option value="store">Store view (stops at M- products)</option>
          <option value="commissary">Commissary view (breaks M- products down)</option>
        </select>
        <button className="btn btn-primary" onClick={run} disabled={busy}>{busy ? 'Running…' : 'Run'}</button>
      </div>
      <p className="tm-hint">Business days. To match a count window, start the day after the first count.</p>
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
                      <td className="tm-num">{num(p.base_qty)}</td>
                      <td>{p.base_unit}</td>
                    </tr>
                    {open === p.product_id && (
                      <tr className="tm-detail"><td colSpan={3}>
                        <div className="tm-split">
                          <div>
                            <div className="tm-detail-title">Used in (sold items)</div>
                            {p.used_in.slice(0, 25).map(u => (
                              <div key={u.item} className="tm-line">
                                <span>{u.item} <span className="tm-muted">× {num(u.sold, 0)}</span></span>
                                <span className="tm-num">{num(u.amount)}</span>
                              </div>
                            ))}
                          </div>
                          <div>
                            <div className="tm-detail-title">Through</div>
                            {p.via.slice(0, 25).map(v => (
                              <div key={v.via} className="tm-line">
                                <span>{v.via}</span><span className="tm-num">{num(v.amount)}</span>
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

function QueueTab({ onOpenItem, state, setState }) {
  const { days, data } = state
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  // Runs only when asked: it reads every sale of every store for the period.
  const load = async (fresh = false) => {
    setBusy(true); setError(null)
    try {
      const r = await axios.get('/api/toast-map/queue', { params: { days, ...(fresh ? { fresh: 1 } : {}) } })
      setState(st => ({ ...st, data: r.data }))
    } catch (e) {
      setError(errText(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="filter-bar">
        <select className="input filter-select" value={days}
          onChange={e => setState({ days: Number(e.target.value), data: null })}>
          {[7, 14, 28].map(d => <option key={d} value={d}>Last {d} days, all stores</option>)}
        </select>
        <button className="btn btn-primary" onClick={() => load(false)} disabled={busy}>{busy ? 'Loading…' : 'Load'}</button>
        {data && <span className="tm-muted">{num(data.coverage.items_pct, 1)}% of items · {num(data.coverage.options_pct, 1)}% of options mapped · {data.items_on_menu_without_rule} items on the menu have no rule</span>}
      </div>
      <p className="tm-hint">What sold with no mapping rule, most sold first. Reads every sale in the period, so it runs only when you press Load; the answer is kept for 5 minutes.</p>
      {error && <div className="alert alert-error">{error}</div>}
      {data && (
        <>
          {data.cached
            ? <div className="tm-timing">
                Saved result from {Math.max(1, Math.round(data.saved_seconds_ago / 60))} min ago (kept 5 minutes).{' '}
                <button className="btn btn-ghost btn-sm" onClick={() => load(true)} disabled={busy}>Read sales again</button>
              </div>
            : <TimingLine t={data.timing} />}
          <div className="table-wrap">
            <table>
              <thead><tr><th>Sold as</th><th>Name</th><th className="tm-num">Sold</th><th>Under</th><th>Same name, mapped</th></tr></thead>
              <tbody>
                {data.queue.map(u => (
                  <tr key={`${u.toast_guid}:${u.role}`} className={u.role === 'item' ? 'row-link' : ''}
                    onClick={() => u.role === 'item' && onOpenItem(u.toast_guid)}>
                    <td><span className="badge badge-neutral">{u.role}</span></td>
                    <td>{u.name}</td>
                    <td className="tm-num">{num(u.qty_sold, 0)}</td>
                    <td className="tm-muted">{(u.under || []).map(x => x.item).join(', ')}</td>
                    <td className="tm-muted">{u.suggestions?.length ? `${u.suggestions.length} rule${u.suggestions.length === 1 ? '' : 's'}` : ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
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
  return out.sort((a, b) => (a.menu + a.group).localeCompare(b.menu + b.group))
}

function BuildTab({ guid, setGuid }) {
  const [search, setSearch] = useState('')
  const debounced = useDebounce(search, 300)
  const [results, setResults] = useState([])
  const [build, setBuild] = useState(null)
  const [picked, setPicked] = useState({})        // pick key -> true
  const [placeKey, setPlaceKey] = useState(null)
  const [plate, setPlate] = useState(null)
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
              <div className="tm-item-rule"><b>Always:</b> <RuleLines rule={build.rule} /></div>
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
    </>
  )
}
