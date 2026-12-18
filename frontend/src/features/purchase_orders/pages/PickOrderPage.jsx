// =============================================================================
// features/purchase_orders/pages/PickOrderPage.jsx   (/orders/:id/pick)
// =============================================================================
// Picking a commissary order, several pickers at once (backend order_pick_routes.py).
//   • Each picker CLAIMS a section; only they mark its lines.
//   • Marking a line = the amount actually picked (less = short). ✓ = all of it.
//   • SAVE releases the section with its marks kept; COMPLETE needs every line
//     marked. The last section completed makes the order Picked.
//   • Once picked, whoever takes it out ships it with their PIN.
//   • Storage areas: when the commissary vendor is linked to its commissary, each
//     line says where it comes FROM (the store's Pick from, else Main). "Change"
//     opens the areas: put the amount under one area, or split it across several.
//     Each area shows its estimated stock for the line ("~12 on hand", "not
//     counted"); amber when below what was asked.
//   • A pick may not take a SITE below zero: the server refuses it and this page
//     offers its split instead (what the site has + the rest from Main, or all
//     from Main when the site has none). Main is never stopped.
//   • Lines the store asked NONE of are hidden ("3 lines with nothing asked ·
//     Show"), can't be marked and don't count; Complete doesn't wait on them.
//   • Layout (Dec 16 redesign): sections in a rail on the left, the chosen
//     section's lines on the right, Save & release / Complete in a bar pinned to
//     the bottom. Lines come in the commissary template's order (server).
//   • Rapid picks: a line turns green the moment Picked is tapped and saves in
//     the background (reverted with a note if the save fails). Picked lines STAY
//     IN PLACE, so nothing moves under the finger; they gather into "Done" when
//     the section is opened again, on Refresh or on "Tidy up". − / + only change
//     the number on screen; nothing is sent until Picked.
//   • The freezer stop is checked here first from the stock estimate, so the
//     split is offered before marking; the server still has the final say.
// Nothing polls: the screen loads on open, after each action, and on Refresh.
// Who is acting = the person signed in by PIN on this device (top bar).
// =============================================================================
import { useState, useEffect, useCallback } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { LAST_INCOMING } from '../orderConstants.js'
import axios from 'axios'
import { NumericInput } from '../../../core/components/NumericInput.jsx'
import { useConfirm } from '../../../core/components/useConfirm.jsx'
import { useOperator } from '../../../core/operators/OperatorContext.jsx'
import { formatDate } from '../../../core/utils/dateUtils.js'
import { orderStatusBadge, orderStatusLabel, orderReasonLabel, orderName, vendorNote } from '../orderConstants.js'
import '../../../core/styles/shared-ui.css'
import './PickOrderPage.css'

const apiError = (e, fallback) => e?.response?.data?.error || fallback
const num      = (v) => (v === null || v === undefined || v === '' ? null : parseFloat(v))
const fmt      = (v) => { const n = num(v); return n === null ? '' : String(+n.toFixed(4)) }
const storeAsked = (i) => num(i.original_quantity ?? i.order_quantity)
// What the line should get: what the store asked; for a line the store asked
// none of that has an amount on the order (set before the 0-line rule, or an
// old edit), that amount
const asked    = (i) => storeAsked(i) > 0 ? storeAsked(i) : num(i.order_quantity)
const timeOf   = (ts) => ts ? new Date(ts).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : ''

export default function PickOrderPage() {
  const { id }   = useParams()
  const navigate = useNavigate()
  // Leaving the pick screen (Back, or after Mark shipped) goes to Incoming Orders,
  // as last filtered, to choose the next pick or ship several. replace: Back from
  // the list doesn't return to this pick screen.
  const toOrders = () => {
    let to = '/orders/incoming'
    try { to = sessionStorage.getItem(LAST_INCOMING) || to } catch { /* private mode */ }
    navigate(to, { replace: true })
  }
  const { shared, openSignIn, operator: me } = useOperator()

  const [data,     setData]     = useState(null)
  const [error,    setError]    = useState(null)      // load error
  const [msg,      setMsg]      = useState(null)      // {kind, text}
  const [busy,     setBusy]     = useState(null)      // what is being sent
  const [drafts,   setDrafts]   = useState({})        // item id -> typed amount
  const [savingIt, setSavingIt] = useState({})        // item id -> true
  const [splitFor, setSplitFor] = useState(null)      // item id whose areas are open
  const [splitQty, setSplitQty] = useState({})        // area id -> typed amount
  const [confirmBox, ask]       = useConfirm()        // in-page "are you sure" (iPad-safe)
  const [showZero, setShowZero] = useState({})        // section id -> show the lines asked 0
  const [selected, setSelected] = useState(null)      // section shown on the right
  const [settled,  setSettled]  = useState(new Set()) // picked line ids gathered into Done

  const load = useCallback(async () => {
    try {
      const res = await axios.get(`/api/purchase-orders/${id}/pick`)
      setData(res.data)
      setError(null)
      // Lines already picked gather into Done (only on load: never mid-run)
      setSettled(new Set(res.data.items.filter(i => i.picked_at).map(i => i.id)))
      setSelected(prev => {
        if (prev && res.data.sections.some(s => s.id === prev)) return prev
        const mine = res.data.sections.find(s => s.state === 'mine')
        const todo = res.data.sections.find(s => s.state !== 'complete')
        return (mine || todo || res.data.sections[0] || {}).id ?? null
      })
    } catch (e) {
      setError(apiError(e, 'Could not load the order.'))
    }
  }, [id])

  useEffect(() => { load() }, [load])

  // A section action, then reload. 409 = someone else got there first.
  const act = async (key, fn, okText) => {
    setBusy(key); setMsg(null)
    try {
      await fn()
      if (okText) setMsg({ kind: 'success', text: okText })
      return true
    } catch (e) {
      setMsg({ kind: 'error', text: apiError(e, 'That did not go through.') })
      return false
    } finally {
      setBusy(null)
      load()
    }
  }

  const sectionUrl = (s, what) => `/api/purchase-orders/${id}/sections/${s.id}/${what}`
  const claim    = (s) => act(`claim-${s.id}`, () => axios.post(sectionUrl(s, 'claim')))
                          .then(ok => ok && setSelected(s.id))
  const save     = (s) => act(`release-${s.id}`, () => axios.post(sectionUrl(s, 'release')),
                          `${s.name} saved and released. Anyone can pick up the rest.`)
  const release  = async (s) => {
    if (!(await ask(`Release ${s.name} from ${s.claimed_by}? Their marks stay.`, { confirmLabel: 'Release' }))) return
    act(`release-${s.id}`, () => axios.post(sectionUrl(s, 'release')), `${s.name} released.`)
  }
  const complete = (s) => act(`complete-${s.id}`, () => axios.post(sectionUrl(s, 'complete')),
                          `${s.name} complete.`)
                          .then(ok => ok && setSelected(null))     // on to the next section

  const reopen   = async (s) => {
    if (!(await ask(`Reopen ${s.name}? It will need to be completed again.`, { confirmLabel: 'Reopen' }))) return
    act(`reopen-${s.id}`, () => axios.post(sectionUrl(s, 'reopen')), `${s.name} reopened.`)
  }

  const ship = async () => {
    if (shared) {
      // Whoever takes it out signs in with their PIN (may be someone else)
      try { await openSignIn() } catch { return }
    }
    if (!(await ask('Mark this order shipped?', { confirmLabel: 'Shipped' }))) return
    act('ship', () => axios.post(`/api/purchase-orders/${id}/ship`), null)
      .then(ok => ok && toOrders())
  }

  // Mark one line: amount picked (null clears)
  // splits: [{storage_area_id, quantity}] = where it came from (the amount is their total)
  // The line changes on screen at once; the save runs behind it. A failed save
  // puts the line back as it was, with a note.
  const mark = async (item, value, splits = null) => {
    if (savingIt[item.id]) return                       // a second tap while saving
    const v = splits ? splits.reduce((t, x) => t + (parseFloat(x.quantity) || 0), 0)
                     : (value === '' || value === null ? null : parseFloat(value))
    if (v !== null && (isNaN(v) || v < 0)) return
    // Freezer stop, checked here first so the split is offered before marking
    if (v !== null && !splits) {
      const short = localShort(item, v)
      if (short) {
        if (await askShort(item, short)) return mark(item, null, short.suggestion)
        return
      }
    }
    const before = item
    setSavingIt(p => ({ ...p, [item.id]: true })); setMsg(null)
    setDrafts(p => { const n = { ...p }; delete n[item.id]; return n })
    if (splits) setSplitFor(null)
    const patch = (fields) => setData(d => ({ ...d, items: d.items.map(i => i.id !== item.id ? i : { ...i, ...fields }) }))
    patch(v === null
      ? { picked_at: null, picked_by: null, is_short: false, order_quantity: asked(item) }
      : { picked_at: new Date().toISOString(), picked_by: me?.name || 'you', order_quantity: v,
          is_short: v < asked(item), picks: splits ? splits.map(x => ({ ...x, area_name: areaNameOf(x.storage_area_id) })) : item.picks })
    try {
      const res = await axios.put(`/api/purchase-order-items/${item.id}/pick`,
        splits ? { splits } : { picked_quantity: v })
      patch({
        order_quantity:    res.data.order_quantity,
        original_quantity: before.original_quantity ?? (v !== null && v !== num(before.order_quantity) ? before.order_quantity : before.original_quantity),
        is_short:          res.data.is_short,
        picked_by:         res.data.picked_by,
        picks:             res.data.picks || [],
      })
    } catch (e) {
      patch(before)                                      // put it back
      const d = e?.response?.data
      if (d?.code === 'area_short') {
        // Server knows better (someone else just took from that area)
        setSavingIt(p => { const n = { ...p }; delete n[item.id]; return n })
        if (await askShort(item, d)) return mark(item, null, d.suggestion)
        return
      }
      setMsg({ kind: 'error', text: `${item.product_name}: ${apiError(e, 'not saved')}. It is unmarked again.` })
      if (e?.response?.status === 409) load()
    } finally {
      setSavingIt(p => { const n = { ...p }; delete n[item.id]; return n })
    }
  }

  const areaNameOf = (aid) => (data?.areas || []).find(a => a.id === aid)?.name || '?'

  // Same rule as the server (order_pick_routes._check_site_stock), from the
  // estimate on screen: more from a SITE than it has -> the split to offer.
  // Main never; a site not counted or without a conversion: nothing to check.
  const localShort = (item, v) => {
    const areas = data?.areas || []
    const main  = areas.find(a => a.kind === 'main')
    const site  = areas.find(a => a.id === item.default_area_id && a.kind !== 'main')
    if (!main || !site || !(v > 0)) return null
    const e = item.stock?.[site.id]
    if (!e || !e.counted || e.quantity == null) return null
    const avail = Math.max(0, Math.floor(num(e.quantity) * 100 + 1e-6) / 100)
    if (v <= avail + 1e-6) return null
    const suggestion = []
    if (avail > 0) suggestion.push({ storage_area_id: site.id, quantity: avail })
    suggestion.push({ storage_area_id: main.id, quantity: +(v - avail).toFixed(4) })
    return { short: [{ storage_area_id: site.id, area_name: site.name, wanted: v, available: avail }],
             main_area_id: main.id, main_area_name: main.name, suggestion }
  }

  // "CM-VN-FZR-1 only has 1 bag. Pick 1 from there and 1 from Main?"
  const askShort = (item, d) => {
    const u = item.order_unit || ''
    const fromMain = (d.suggestion.find(x => x.storage_area_id === d.main_area_id) || {}).quantity || 0
    const lines = d.short.map(x => x.available > 0
      ? `${x.area_name} only has ${fmt(x.available)} ${u} (estimated).`
      : `${x.area_name} has none left (estimated).`)
    const allMain = d.short.every(x => x.available <= 0) && d.suggestion.length === 1
    const plan = allMain
      ? `Pick all ${fmt(fromMain)} ${u} from ${d.main_area_name} instead?`
      : 'Pick ' + d.suggestion.map(x => {
          const nm = x.storage_area_id === d.main_area_id ? d.main_area_name
                   : (d.short.find(s => s.storage_area_id === x.storage_area_id)?.area_name || (data?.areas || []).find(a => a.id === x.storage_area_id)?.name || '?')
          return `${fmt(x.quantity)} from ${nm}`
        }).join(' and ') + '?'
    return ask(<>{lines.join(' ')}<br /><br /><strong>{plan}</strong></>, {
      title: `${item.product_name}: not enough`,
      confirmLabel: allMain ? `Pick from ${d.main_area_name}` : 'Split it',
    })
  }


  if (error) return (
    <div className="page"><div className="alert alert-error">{error}</div>
      <button className="btn btn-secondary" onClick={toOrders}>← Incoming orders</button></div>
  )
  if (!data) return <div className="spinner">Loading…</div>

  const { order, sections, items, can_manage, claim_idle_minutes } = data
  const areas = data.areas || []
  // Lines the store asked none of are not picked: hidden (Show per section),
  // never marked, not counted. A section with only such lines isn't shown.
  const isZero     = (i) => !(asked(i) > 0)
  const realItems  = items.filter(i => !isZero(i))
  const itemsOf    = (s) => realItems.filter(i => i.comm_section_id === s.id)
  const zerosOf    = (s) => items.filter(i => i.comm_section_id === s.id && isZero(i))
  const shownSecs  = sections.filter(s => itemsOf(s).length > 0)
  const doneCount  = shownSecs.filter(s => s.state === 'complete').length
  const markedAll  = realItems.filter(i => i.picked_at).length
  const canPick    = ['accepted', 'picking'].includes(order.status)
  const isPicked   = order.status === 'picked'
  const cur        = shownSecs.find(s => s.id === selected)
                  || shownSecs.find(s => s.state === 'mine')
                  || shownSecs.find(s => s.state !== 'complete')
                  || shownSecs[0]
  const mine       = cur?.state === 'mine'
  const editable   = mine && order.status === 'picking'

  // Open a section: what is picked so far gathers into Done
  const choose = (s) => {
    setSelected(s.id); setSplitFor(null)
    setSettled(new Set(items.filter(i => i.picked_at).map(i => i.id)))
  }
  const tidy = () => setSettled(new Set(items.filter(i => i.picked_at).map(i => i.id)))

  const railSub = (s) => {
    if (s.state === 'complete') return { text: `Done · ${s.completed_by || ''}`, cls: 'is-done' }
    if (s.state === 'mine')     return { text: 'You', cls: 'is-mine' }
    if (s.state === 'held')     return { text: `${s.claimed_by} has it`, cls: 'is-held' }
    return { text: 'Free', cls: '' }
  }

  // Where a line comes from: what was picked (per area), else its default area
  const fromText = (item) => {
    if (!areas.length) return null
    if (item.picked_at && item.picks?.length)
      return item.picks.length === 1
        ? item.picks[0].area_name
        : item.picks.map(p => `${fmt(p.quantity)} ${p.area_name}`).join(' + ')
    return areaNameOf(item.default_area_id)
  }
  // Estimated on hand in an area (last count + made − picked since; this order's
  // own picks not taken off), in the line's unit.
  const stockOf = (item, aid) => {
    const e = item.stock?.[aid]
    if (!e) return null
    if (!e.counted) return { text: 'not counted', cls: 'pick-stock-none' }
    if (e.quantity == null) return { text: 'stock ? (no unit conversion)', cls: 'pick-stock-none' }
    const q = num(e.quantity)
    const low = q < 0 || q < num(asked(item))
    return {
      text: q < 0 ? `est. ${fmt(q)} (below zero)` : low ? `only ~${fmt(q)} on hand` : `~${fmt(q)} on hand`,
      cls:  low ? 'pick-stock-low' : 'pick-stock-ok',
      low,
      title: `Estimated: count of ${e.count_date}${e.counted_at
        ? ` (${new Date(e.counted_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })})` : ''} + made − picked since`,
    }
  }
  const stockTag = (item, aid) => {
    const st = stockOf(item, aid)
    return st ? <span className={`pick-stock ${st.cls}`} title={st.title}>{st.text}</span> : null
  }

  const openSplit = (item) => {
    const start = {}
    if (item.picked_at && item.picks?.length) item.picks.forEach(p => { start[p.storage_area_id] = fmt(p.quantity) })
    else start[item.default_area_id] = fmt(drafts[item.id] ?? asked(item))
    setSplitQty(start); setSplitFor(item.id)
  }

  const renderSplit = (item) => {
    const total = areas.reduce((t, ar) => t + (parseFloat(splitQty[ar.id]) || 0), 0)
    return (
      <div className="pick-split" role="group" aria-label={`Where ${item.product_name} came from`}>
        {areas.map(ar => (
          <label key={ar.id} className="pick-split-row">
            <span>{ar.name}{ar.id === item.default_area_id ? ' (usual)' : ''} {stockTag(item, ar.id)}</span>
            <NumericInput className="input pick-qty" placeholder="0" value={splitQty[ar.id] ?? ''}
              aria-label={`${item.product_name} from ${ar.name}`}
              onChange={e => setSplitQty(q => ({ ...q, [ar.id]: e.target.value }))} />
            <span className="pick-unit">{item.order_unit || ''}</span>
          </label>
        ))}
        <div className="pick-split-foot">
          <span className="pick-muted">Total {fmt(total)} of {fmt(asked(item))} asked</span>
          <button type="button" className="btn btn-secondary pick-btn" onClick={() => setSplitFor(null)}>Cancel</button>
          <button type="button" className="btn btn-primary pick-btn" disabled={savingIt[item.id]}
            onClick={() => mark(item, null, areas
              .filter(ar => parseFloat(splitQty[ar.id]) > 0)
              .map(ar => ({ storage_area_id: ar.id, quantity: parseFloat(splitQty[ar.id]) })))}>
            Picked
          </button>
        </div>
      </div>
    )
  }

  // − / + change the number on screen only
  const step = (item, by) => setDrafts(p => {
    const now = num(p[item.id] ?? asked(item)) || 0
    return { ...p, [item.id]: fmt(Math.max(0, now + by)) }
  })

  const unitOf = (item) => item.order_unit || ''

  // A line to pick, or a picked line (slim, green, in place until tidied)
  const renderLine = (item) => {
    const a      = asked(item)
    const marked = !!item.picked_at
    const saving = !!savingIt[item.id]
    const from   = fromText(item)
    if (marked) return (
      <div key={item.id} className={`pick-row is-marked ${item.is_short ? 'is-short' : ''} ${settled.has(item.id) ? '' : 'is-fresh'}`}>
        <span className="pick-check" aria-hidden="true">✓</span>
        <span className="pick-row-name">{item.product_name}</span>
        <span className="pick-row-qty">
          {fmt(item.order_quantity)} {unitOf(item)}
          {item.is_short && <span className="pick-short"> · short {fmt(a - num(item.order_quantity))}</span>}
          {from && <span className="pick-row-from"> · {from}</span>}
        </span>
        <span className="pick-row-by">{saving ? <span className="pick-saving">saving…</span> : <>{item.picked_by} · {timeOf(item.picked_at)}</>}</span>
        {editable && <button type="button" className="pick-undo" disabled={saving}
          aria-label={`Undo ${item.product_name}`} onClick={() => mark(item, null)}>Undo</button>}
      </div>
    )
    const st    = stockOf(item, item.default_area_id)
    const draft = drafts[item.id]
    return (
      <div key={item.id} className={`pick-row is-open ${st?.low ? 'is-low' : ''}`}>
        <div className="pick-row-main">
          <span className="pick-row-title">{item.product_name}</span>
          <span className="pick-row-meta">
            {storeAsked(item) <= 0 && <span className="pick-note">Store asked none · on the order</span>}
            {from && <span className="pick-area">{from}</span>}
            {st && <span className={`pick-stock ${st.cls}`} title={st.title}>{st.text}</span>}
            {editable && areas.length > 0 && splitFor !== item.id && (
              <button type="button" className="pick-link" onClick={() => openSplit(item)}
                aria-label={`Change where ${item.product_name} comes from`}>Change</button>
            )}
          </span>
        </div>
        {editable && splitFor === item.id ? renderSplit(item) : <>
          <div className="pick-asked">
            <span className="pick-asked-label">Asked</span>
            <span className="pick-asked-qty">{fmt(a)} <small>{unitOf(item)}</small></span>
          </div>
          {editable ? <>
            <div className="pick-stepper">
              <button type="button" aria-label={`One less ${item.product_name}`} onClick={() => step(item, -1)}>−</button>
              <NumericInput className="pick-stepper-input" value={draft ?? fmt(a)}
                aria-label={`Amount picked of ${item.product_name}`}
                onChange={e => setDrafts(p => ({ ...p, [item.id]: e.target.value }))}
                onKeyDown={e => e.key === 'Enter' && mark(item, draft ?? a)} />
              <button type="button" aria-label={`One more ${item.product_name}`} onClick={() => step(item, 1)}>+</button>
            </div>
            <button type="button" className="pick-go" disabled={saving}
              aria-label={`Picked ${draft ?? fmt(a)} ${unitOf(item)} of ${item.product_name}`}
              onClick={() => mark(item, draft ?? a)}>
              <span aria-hidden="true">✓</span> Picked
            </button>
          </> : <span className="pick-muted pick-notyet">not picked yet</span>}
        </>}
      </div>
    )
  }

  const lines   = cur ? itemsOf(cur) : []
  const zeros   = cur ? zerosOf(cur) : []
  const working = lines.filter(i => !(i.picked_at && settled.has(i.id)))   // picked ones stay in place
  const done    = lines.filter(i => i.picked_at && settled.has(i.id))
  const left    = lines.filter(i => !i.picked_at).length
  const unsettledPicked = lines.some(i => i.picked_at && !settled.has(i.id))

  return (
    <div className="page pick-page">
      {confirmBox}
      <div className="pick-top">
        <button className="btn btn-ghost pick-back" onClick={toOrders}>← Orders</button>
        <div className="pick-title">
          <h1>{orderName(order)}</h1>
          <span>
            {order.location_name} · {order.order_type === 'unscheduled' ? 'Needed by' : 'Due'} {order.expected_date ? formatDate(order.expected_date) : '—'} · #{order.id}
            {vendorNote(order) && <> · {vendorNote(order)}</>}
          </span>
          {order.reference && <span className="pick-title-ref">{order.reference}</span>}
        </div>
        <div className="pick-progress">
          <span><b>{doneCount} of {shownSecs.length}</b> sections · <b>{markedAll} of {realItems.length}</b> lines</span>
          <div className="pick-bar" role="img" aria-label={`${markedAll} of ${realItems.length} lines picked`}>
            <div className="pick-bar-fill" style={{ width: `${realItems.length ? (markedAll / realItems.length) * 100 : 0}%` }} />
          </div>
        </div>
        <span className={`badge ${orderStatusBadge(order.status)}`}>{orderStatusLabel(order.status)}</span>
        <button className="btn btn-secondary pick-btn" disabled={!!busy} onClick={load}>↻ Refresh</button>
      </div>

      {msg && (
        <div className={`alert ${msg.kind === 'error' ? 'alert-error' : 'alert-success'} pick-msg`}>
          <span>{msg.text}</span>
          <button className="btn btn-ghost btn-sm" aria-label="Dismiss" onClick={() => setMsg(null)}>✕</button>
        </div>
      )}
      {isPicked && (
        <div className="pick-ready">
          <span>Every section is complete. Ready to go out.</span>
          <button className="btn btn-primary pick-btn" disabled={!!busy} onClick={ship}>
            {busy === 'ship' ? 'Shipping…' : 'Ship (enter PIN)'}
          </button>
        </div>
      )}
      {!canPick && !isPicked && <p className="pick-hint">This order is {orderStatusLabel(order.status).toLowerCase()}; there is nothing to pick.</p>}

      <div className="pick-body">
        <nav className="pick-rail" aria-label="Sections">
          <span className="pick-rail-label">Sections</span>
          {shownSecs.map(s => {
            const ls = itemsOf(s), sub = railSub(s)
            return (
              <button key={s.id} type="button" aria-current={cur?.id === s.id ? 'true' : undefined}
                className={`pick-rail-item ${cur?.id === s.id ? 'is-current' : ''} state-${s.state}`}
                onClick={() => choose(s)}>
                <span className="pick-rail-text">
                  <span className="pick-rail-name">{s.name}</span>
                  <span className={`pick-rail-sub ${sub.cls}`}>{sub.text}</span>
                </span>
                <span className="pick-rail-count">{ls.filter(i => i.picked_at).length}/{ls.length}</span>
              </button>
            )
          })}
          {canPick && <p className="pick-hint">A section nobody touches for {claim_idle_minutes} minutes is free again; its marks stay.</p>}
        </nav>

        {cur && (
          <section className="pick-main" aria-label={cur.name}>
            <div className="pick-main-head">
              <h2>{cur.name}</h2>
              {mine && <span className="pick-chip pick-chip-mine">You're picking</span>}
              {cur.state === 'held' && <span className="pick-chip pick-chip-held">{cur.claimed_by} has it · since {timeOf(cur.claimed_at)}</span>}
              {cur.state === 'complete' && <span className="pick-chip pick-chip-done">Complete · {cur.completed_by} {timeOf(cur.completed_at)}</span>}
              <span className="pick-main-left"><b>{left}</b> left of {lines.length}</span>
              {canPick && cur.state === 'free' && (
                <button className="btn btn-primary pick-btn" disabled={!!busy} onClick={() => claim(cur)}>
                  {busy === `claim-${cur.id}` ? 'Claiming…' : 'Claim this section'}
                </button>
              )}
              {can_manage && cur.state === 'held' && (
                <button className="btn btn-secondary pick-btn" disabled={!!busy} onClick={() => release(cur)}>Release</button>
              )}
              {can_manage && cur.state === 'complete' && ['picking', 'picked'].includes(order.status) && (
                <button className="btn btn-secondary pick-btn" disabled={!!busy} onClick={() => reopen(cur)}>Reopen</button>
              )}
            </div>

            <div className="pick-list">
              {working.map(renderLine)}
              {(done.length > 0 || unsettledPicked) && (
                <div className="pick-done-head">
                  <span>Done · {lines.filter(i => i.picked_at).length}</span>
                  <span className="pick-done-rule" />
                  {unsettledPicked && <button type="button" className="pick-link" onClick={tidy}>Tidy up</button>}
                </div>
              )}
              {done.map(renderLine)}
              {showZero[cur.id] && zeros.map(i => (
                <div key={i.id} className="pick-row is-zero">
                  <span className="pick-row-name">{i.product_name}</span>
                  <span className="pick-row-by">Store asked for none · not picked</span>
                </div>
              ))}
            </div>

            <div className="pick-foot">
              {zeros.length > 0 ? (
                <span className="pick-foot-note">
                  {zeros.length} line{zeros.length === 1 ? '' : 's'} the store asked none of ·{' '}
                  <button type="button" className="pick-link"
                    onClick={() => setShowZero(z => ({ ...z, [cur.id]: !z[cur.id] }))}>
                    {showZero[cur.id] ? 'Hide' : 'Show'}
                  </button>
                </span>
              ) : <span />}
              {mine && <>
                <button className="btn btn-secondary pick-btn" disabled={!!busy} onClick={() => save(cur)}>
                  {busy === `release-${cur.id}` ? 'Saving…' : 'Save & release'}
                </button>
                <button className="btn btn-primary pick-btn" disabled={!!busy || left > 0 || lines.some(i => savingIt[i.id])}
                  title={left > 0 ? 'Mark every line first' : undefined}
                  onClick={() => complete(cur)}>
                  {busy === `complete-${cur.id}` ? 'Completing…' : left > 0 ? `Complete · ${left} left` : 'Complete'}
                </button>
              </>}
            </div>
          </section>
        )}
      </div>
    </div>
  )
}
