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
// Nothing polls: the screen loads on open, after each action, and on Refresh.
// Who is acting = the person signed in by PIN on this device (top bar).
// =============================================================================
import { useState, useEffect, useCallback } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import axios from 'axios'
import { NumericInput } from '../../../core/components/NumericInput.jsx'
import { useConfirm } from '../../../core/components/useConfirm.jsx'
import { useOperator } from '../../../core/operators/OperatorContext.jsx'
import { formatDate } from '../../../core/utils/dateUtils.js'
import { orderStatusBadge, orderStatusLabel, orderReasonLabel } from '../orderConstants.js'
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
  const { shared, openSignIn } = useOperator()

  const [data,     setData]     = useState(null)
  const [error,    setError]    = useState(null)      // load error
  const [msg,      setMsg]      = useState(null)      // {kind, text}
  const [busy,     setBusy]     = useState(null)      // what is being sent
  const [open,     setOpen]     = useState({})        // section id -> expanded
  const [drafts,   setDrafts]   = useState({})        // item id -> typed amount
  const [savingIt, setSavingIt] = useState({})        // item id -> true
  const [splitFor, setSplitFor] = useState(null)      // item id whose areas are open
  const [splitQty, setSplitQty] = useState({})        // area id -> typed amount
  const [confirmBox, ask]       = useConfirm()        // in-page "are you sure" (iPad-safe)
  const [showZero, setShowZero] = useState({})        // section id -> show the lines asked 0

  const load = useCallback(async () => {
    try {
      const res = await axios.get(`/api/purchase-orders/${id}/pick`)
      setData(res.data)
      setError(null)
      // keep my own section open
      setOpen(prev => {
        const next = { ...prev }
        for (const s of res.data.sections) if (s.state === 'mine' && next[s.id] === undefined) next[s.id] = true
        return next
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
                          .then(ok => ok && setOpen(o => ({ ...o, [s.id]: true })))
  const save     = (s) => act(`release-${s.id}`, () => axios.post(sectionUrl(s, 'release')),
                          `${s.name} saved and released. Anyone can pick up the rest.`)
  const release  = async (s) => {
    if (!(await ask(`Release ${s.name} from ${s.claimed_by}? Their marks stay.`, { confirmLabel: 'Release' }))) return
    act(`release-${s.id}`, () => axios.post(sectionUrl(s, 'release')), `${s.name} released.`)
  }
  const complete = (s) => act(`complete-${s.id}`, () => axios.post(sectionUrl(s, 'complete')),
                          `${s.name} complete.`)
                          .then(ok => ok && setOpen(o => ({ ...o, [s.id]: false })))   // fold it away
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
      .then(ok => ok && navigate(`/orders/${id}`))
  }

  // Mark one line: amount picked (null clears)
  // splits: [{storage_area_id, quantity}] = where it came from (the amount is their total)
  const mark = async (item, value, splits = null) => {
    const v = splits ? splits.reduce((t, x) => t + (parseFloat(x.quantity) || 0), 0)
                     : (value === '' || value === null ? null : parseFloat(value))
    if (v !== null && (isNaN(v) || v < 0)) return
    setSavingIt(p => ({ ...p, [item.id]: true })); setMsg(null)
    try {
      const res = await axios.put(`/api/purchase-order-items/${item.id}/pick`,
        splits ? { splits } : { picked_quantity: v })
      setData(d => ({ ...d, items: d.items.map(i => i.id !== item.id ? i : {
        ...i,
        order_quantity:    res.data.order_quantity,
        original_quantity: i.original_quantity ?? (v !== null && v !== num(i.order_quantity) ? i.order_quantity : i.original_quantity),
        is_short:          res.data.is_short,
        picked_by:         res.data.picked_by,
        picked_at:         v === null ? null : new Date().toISOString(),
        picks:             res.data.picks || [],
      }) }))
      setDrafts(p => { const n = { ...p }; delete n[item.id]; return n })
      if (splits) setSplitFor(null)
    } catch (e) {
      const d = e?.response?.data
      if (d?.code === 'area_short') {
        // A site doesn't have that much: offer the split the server suggests
        setSavingIt(p => { const n = { ...p }; delete n[item.id]; return n })
        if (await askShort(item, d)) return mark(item, null, d.suggestion)
        return
      }
      setMsg({ kind: 'error', text: `${item.product_name}: ${apiError(e, 'not saved')}` })
      if (e?.response?.status === 409) load()
    } finally {
      setSavingIt(p => { const n = { ...p }; delete n[item.id]; return n })
    }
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
      <button className="btn btn-secondary" onClick={() => navigate(`/orders/${id}`)}>← Back to order</button></div>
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

  const stateChip = (s) => {
    if (s.state === 'complete') return <span className="pick-chip pick-chip-done">Complete · {s.completed_by} {timeOf(s.completed_at)}</span>
    if (s.state === 'mine')     return <span className="pick-chip pick-chip-mine">Yours</span>
    if (s.state === 'held')     return <span className="pick-chip pick-chip-held">{s.claimed_by} has it · since {timeOf(s.claimed_at)}</span>
    return <span className="pick-chip">Free</span>
  }

  const areaName = (aid) => areas.find(x => x.id === aid)?.name || '?'
  // Where a line comes from: what was picked (per area), else its default area
  const fromText = (item) => {
    if (!areas.length) return null
    if (item.picked_at && item.picks?.length)
      return item.picks.length === 1
        ? `from ${item.picks[0].area_name}`
        : 'from ' + item.picks.map(p => `${fmt(p.quantity)} ${p.area_name}`).join(' + ')
    return `from ${areaName(item.default_area_id)}`
  }
  // Estimated on hand in an area (last count + made − picked since; this order's
  // own picks not taken off), in the line's unit. Shown only, nothing is stopped.
  const stockOf = (item, aid) => {
    const e = item.stock?.[aid]
    if (!e) return null
    if (!e.counted) return { text: 'not counted', cls: 'pick-stock-none' }
    if (e.quantity == null) return { text: 'stock ? (no unit conversion)', cls: 'pick-stock-none' }
    const q = num(e.quantity)
    return {
      text: q < 0 ? `est. ${fmt(q)} (below zero)` : `~${fmt(q)} on hand`,
      cls:  q < 0 || q < num(asked(item)) ? 'pick-stock-low' : 'pick-stock-ok',
      title: `Estimated: count of ${e.count_date} + made − picked since`,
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
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSplitFor(null)}>Cancel</button>
          <button type="button" className="btn btn-primary btn-sm" disabled={savingIt[item.id]}
            onClick={() => mark(item, null, areas
              .filter(ar => parseFloat(splitQty[ar.id]) > 0)
              .map(ar => ({ storage_area_id: ar.id, quantity: parseFloat(splitQty[ar.id]) })))}>
            Save
          </button>
        </div>
      </div>
    )
  }

  const renderLine = (item, editable) => {
    const a       = asked(item)
    const marked  = !!item.picked_at
    const draft   = drafts[item.id]
    const value   = draft !== undefined ? draft : (marked ? fmt(item.order_quantity) : '')
    const from    = fromText(item)
    return (
      <div key={item.id} className={`pick-line ${marked ? 'is-marked' : ''} ${item.is_short ? 'is-short' : ''}`}>
        <div className="pick-line-name">
          <span className="pick-line-product">{item.product_name}</span>
          <span className="pick-line-meta">
            {storeAsked(item) > 0 ? <>Asked {fmt(a)} {item.order_unit || ''}</>
              : <>Store asked none · {fmt(a)} {item.order_unit || ''} on the order</>}
            {marked && <> · {item.is_short ? `short ${fmt(a - num(item.order_quantity))}` : 'picked'} by {item.picked_by}</>}
            {savingIt[item.id] && ' · saving…'}
          </span>
          {from && (
            <span className="pick-line-from">
              {from}
              {!marked && splitFor !== item.id && stockTag(item, item.default_area_id)}
              {editable && splitFor !== item.id && (
                <button type="button" className="pick-link" onClick={() => openSplit(item)}
                  aria-label={`Change where ${item.product_name} comes from`}>Change</button>
              )}
            </span>
          )}
        </div>
        {editable && splitFor === item.id ? renderSplit(item) : null}
        {editable && splitFor === item.id ? null : editable ? (
          <div className="pick-line-controls">
            <NumericInput className="input pick-qty" placeholder={fmt(a)} value={value}
              aria-label={`Amount picked of ${item.product_name}`}
              onChange={e => setDrafts(p => ({ ...p, [item.id]: e.target.value }))}
              onBlur={e => { if (draft !== undefined && e.target.value !== (marked ? fmt(item.order_quantity) : '')) mark(item, e.target.value) }}
              onKeyDown={e => e.key === 'Enter' && e.target.blur()} />
            <span className="pick-unit">{item.order_unit || ''}</span>
            <button type="button" className={`btn btn-sm ${marked && !item.is_short ? 'btn-primary' : 'btn-secondary'} pick-all`}
              title="Picked all of it" aria-label={`Picked all of ${item.product_name}`}
              disabled={savingIt[item.id]} onClick={() => mark(item, a)}>✓ All</button>
            {marked && (
              <button type="button" className="btn btn-ghost btn-sm" title="Clear the mark"
                aria-label={`Clear the mark on ${item.product_name}`}
                disabled={savingIt[item.id]} onClick={() => mark(item, null)}>✕</button>
            )}
          </div>
        ) : (
          <div className="pick-line-readonly">
            {marked ? <>{fmt(item.order_quantity)} {item.order_unit || ''}</> : <span className="pick-muted">not marked</span>}
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="page pick-page">
      {confirmBox}
      <div className="page-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
          <button className="btn btn-ghost" onClick={() => navigate(`/orders/${id}`)}>← Order</button>
          <div>
            <h1 className="page-title">Pick: {order.location_name}</h1>
            <p className="page-subtitle">
              {order.vendor_name} · {order.order_type === 'unscheduled' ? 'Needed by' : 'ETA'} {order.expected_date ? formatDate(order.expected_date) : '—'}
              {order.order_type === 'unscheduled' && <> · Unscheduled ({orderReasonLabel(order.reason)})</>}
            </p>
          </div>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <span className={`badge ${orderStatusBadge(order.status)}`}>{orderStatusLabel(order.status)}</span>
          <button className="btn btn-secondary" disabled={!!busy} onClick={load}>↻ Refresh</button>
        </div>
      </div>

      {msg && (
        <div className={`alert ${msg.kind === 'error' ? 'alert-error' : 'alert-success'} pick-msg`}>
          <span>{msg.text}</span>
          <button className="btn btn-ghost btn-sm" aria-label="Dismiss" onClick={() => setMsg(null)}>✕</button>
        </div>
      )}

      <div className="card pick-progress">
        <div className="pick-progress-text">
          <b>{doneCount} of {shownSecs.length}</b> sections complete · <b>{markedAll} of {realItems.length}</b> lines marked
        </div>
        <div className="pick-bar" role="img" aria-label={`${doneCount} of ${shownSecs.length} sections complete`}>
          <div className="pick-bar-fill" style={{ width: `${shownSecs.length ? (doneCount / shownSecs.length) * 100 : 0}%` }} />
        </div>
        {order.status === 'accepted' && <p className="pick-hint">Claim a section to start picking.</p>}
        {canPick && <p className="pick-hint">A section nobody has touched for {claim_idle_minutes} minutes is free again; its marks stay.</p>}
        {isPicked && (
          <div className="pick-ready">
            <span>Every section is complete. Ready to go out.</span>
            <button className="btn btn-primary" disabled={!!busy} onClick={ship}>
              {busy === 'ship' ? 'Shipping…' : 'Ship (enter PIN)'}
            </button>
          </div>
        )}
        {!canPick && !isPicked && <p className="pick-hint">This order is {orderStatusLabel(order.status).toLowerCase()}; there is nothing to pick.</p>}
      </div>

      <div className="pick-sections">
        {shownSecs.map(s => {
          const lines    = itemsOf(s)
          const zeros    = zerosOf(s)
          const expanded = !!open[s.id]
          const mine     = s.state === 'mine'
          return (
            <div key={s.id} className={`card pick-section state-${s.state} ${expanded ? 'is-open' : ''}`}>
              <div className="pick-section-head">
                <button type="button" className="pick-section-toggle" aria-expanded={expanded}
                  onClick={() => setOpen(o => ({ ...o, [s.id]: !expanded }))}>
                  <span className="pick-caret" aria-hidden="true">{expanded ? '▾' : '▸'}</span>
                  <span className="pick-section-name">{s.name}</span>
                  <span className="pick-section-count">
                    {lines.filter(i => i.picked_at).length}/{lines.length} marked
                    {lines.some(i => i.is_short) ? ` · ${lines.filter(i => i.is_short).length} short` : ''}
                  </span>
                </button>
                <div className="pick-section-actions">
                  {mine && expanded && lines.some(i => !i.picked_at) && (
                    <span className="pick-foot-hint">{lines.filter(i => !i.picked_at).length} left to mark</span>
                  )}
                  {mine ? <>
                    <button className="btn btn-secondary btn-sm pick-head-btn" disabled={!!busy} onClick={() => save(s)}>
                      {busy === `release-${s.id}` ? 'Saving…' : 'Save & release'}
                    </button>
                    <button className="btn btn-primary btn-sm pick-head-btn" disabled={!!busy || lines.some(i => !i.picked_at)}
                      title={lines.some(i => !i.picked_at) ? 'Mark every line first' : undefined}
                      onClick={() => complete(s)}>
                      {busy === `complete-${s.id}` ? 'Completing…' : 'Complete'}
                    </button>
                  </> : stateChip(s)}
                  {canPick && s.state === 'free' && (
                    <button className="btn btn-primary btn-sm" disabled={!!busy} onClick={() => claim(s)}>
                      {busy === `claim-${s.id}` ? 'Claiming…' : 'Claim'}
                    </button>
                  )}
                  {can_manage && s.state === 'held' && (
                    <button className="btn btn-secondary btn-sm" disabled={!!busy} onClick={() => release(s)}>Release</button>
                  )}
                  {can_manage && s.state === 'complete' && ['picking', 'picked'].includes(order.status) && (
                    <button className="btn btn-secondary btn-sm" disabled={!!busy} onClick={() => reopen(s)}>Reopen</button>
                  )}
                </div>
              </div>

              {expanded && (
                <div className="pick-lines">
                  {lines.map(i => renderLine(i, mine && order.status === 'picking'))}
                  {zeros.length > 0 && (
                    <div className="pick-zero-toggle">
                      <span>{zeros.length} line{zeros.length === 1 ? '' : 's'} with nothing asked</span>
                      <button type="button" className="pick-link"
                        onClick={() => setShowZero(z => ({ ...z, [s.id]: !z[s.id] }))}>
                        {showZero[s.id] ? 'Hide' : 'Show'}
                      </button>
                    </div>
                  )}
                  {showZero[s.id] && zeros.map(i => (
                    <div key={i.id} className="pick-line is-zero">
                      <div className="pick-line-name">
                        <span className="pick-line-product">{i.product_name}</span>
                        <span className="pick-line-meta">Store asked for none · not picked</span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
