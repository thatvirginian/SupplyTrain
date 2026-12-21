import { useState, useEffect, useCallback, useMemo } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import axios from 'axios'
import { orderName, vendorNote } from '../orderConstants.js'
import { useOperator } from '../../../core/operators/OperatorContext.jsx'
import { useConfirm } from '../../../core/components/useConfirm.jsx'
import '../../../core/styles/shared-ui.css'
import './ReceiveOrderPage.css'

// =============================================================================
// features/purchase_orders/pages/ReceiveOrderPage.jsx   (/orders/:id/receive)
// =============================================================================
// Drop-off and receiving on the store's tablet (backend receiving_routes.py,
// rules in receiving.py). Built like the pick screen (Dec 16 design, canvas
// "Delivery and receiving screen").
//   • Lines are grouped by the STORE's count-sheet sections (the sheet the order
//     came from; an item in several goes under the first). No sheet: the
//     commissary sections. Sections are a rail on the left in landscape, tabs
//     across the top when the screen is narrow / upright.
//   • DRIVER (commissary order, shipped, signed in under "Commissary staff"):
//     checks off every line: ✓ Dropped = all of it, − / + first for less. Less =
//     the rest isn't dropped off: pick why — Missing (not on the truck: short /
//     picker error) or sent back (Damaged, Wrong item, Quality / expired); it
//     doesn't count as delivered. Temp-check items (a max
//     °F on the product) need a temperature first; above the limit the only way
//     is "Send all back · Too warm" (Dec 21). Delivered unlocks when every sent
//     line is checked; the driver is signed out after.
//   • STORE, order on its way: lines read-only; "Receive whole order" if the
//     driver left without tapping Delivered. The driver gets here from the order
//     page's "Start drop-off (driver)" (one way in: PIN first, then this screen).
//     Back on the order page if the driver is signed out midway (session ends).
//   • STORE, delivered (or an outside vendor's order on its day): everything
//     counts as received; change only what's wrong (Change → − / +, why, None,
//     Save) until the cutoff; Receive order ends it early.
// Lines sent 0 (short to nothing at the commissary) are left out.
// Who is acting = the person signed in by PIN on this device (top bar).
// =============================================================================

const apiError = (e, fallback) => e?.response?.data?.error || fallback
const fmt      = (v) => (v === null || v === undefined ? '' : String(+Number(v).toFixed(4)))
const timeOf   = (ts) => ts ? new Date(ts).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : ''
const untilOf  = (ts) => {
  if (!ts) return ''
  const t = new Date(ts)
  return t.getHours() === 0 && t.getMinutes() === 0 ? 'the end of the day' : timeOf(ts)
}
// What arrived on a line: null = all of it
const gotOf = (l) => l.received_status === 'returned' ? 0 : (l.received_quantity ?? l.sent)
const isChanged = (l) => l.received_status === 'returned' || (l.received_quantity !== null && l.received_quantity !== l.sent)
// Not dropped off at drop-off (Dec 21): missing, or sent back and why. Too warm
// is not a button: the temperature check sets it.
const REASONS = [['missing', 'Missing'], ['damaged', 'Damaged'], ['wrong_item', 'Wrong item'], ['quality', 'Quality / expired']]
const reasonName = (r) => r === 'too_warm' ? 'Too warm' : (REASONS.find(([k]) => k === r) || [null, r])[1]
const backText = (l) => !l.returned_quantity ? ''
  : l.return_reason === 'missing' ? `${fmt(l.returned_quantity)} missing`
  : `${fmt(l.returned_quantity)} sent back · ${reasonName(l.return_reason)}`
const tempText = (l) => l.drop_temp_f != null ? `${fmt(l.drop_temp_f)}°F` : ''

function Stepper({ value, onChange, label }) {
  const n = Number(value) || 0
  return (
    <span className="rcv-stepper">
      <button type="button" aria-label="Less" onClick={() => onChange(Math.max(0, +(n - 1).toFixed(4)))}>−</button>
      <input className="rcv-stepper-input" inputMode="decimal" aria-label={label} value={value}
        onChange={e => onChange(e.target.value.replace(/[^0-9.]/g, ''))} />
      <button type="button" aria-label="More" onClick={() => onChange(+(n + 1).toFixed(4))}>+</button>
    </span>
  )
}

export default function ReceiveOrderPage() {
  const { id }   = useParams()
  const navigate = useNavigate()
  const { shared, openSignIn, operator: me, refresh: refreshOperator } = useOperator()
  const [confirmBox, ask] = useConfirm()

  const [data,    setData]    = useState(null)
  const [error,   setError]   = useState(null)
  const [msg,     setMsg]     = useState(null)        // { kind, text }
  const [section, setSection] = useState(null)
  const [draft,   setDraft]   = useState({})          // line id → amount typed (driver)
  const [why,     setWhy]     = useState({})          // line id → reason typed (store) / note (driver)
  const [reason,  setReason]  = useState({})          // line id → send-back reason (driver)
  const [temps,   setTemps]   = useState({})          // line id → °F typed (driver)
  const [editing, setEditing] = useState(null)        // store: line id open in Change
  const [busy,    setBusy]    = useState(new Set())
  const [acting,  setActing]  = useState(false)

  const load = useCallback(async () => {
    try {
      const res = await axios.get(`/api/purchase-orders/${id}/receiving`)
      setData(res.data)
      setError(null)
    } catch (e) {
      setError(apiError(e, 'Could not load this order.'))
    }
  }, [id])
  useEffect(() => { load() }, [load])

  const lines = useMemo(() => (data?.lines || []).filter(l => l.sent > 0), [data])
  const notSent = (data?.lines || []).length - lines.length

  // Who is working this screen
  const shipped    = data?.status === 'shipped' && data?.is_commissary
  const driverMode = shipped && (!!me?.from_commissary || (data?.is_admin && !shared))
  const storeMode  = !!data?.receivable && !driverMode && !shipped
  const done       = data?.status === 'fulfilled'

  // Sections with counts
  const sections = useMemo(() => (data?.sections || []).map(name => {
    const ls = lines.filter(l => l.section === name)
    return { name, total: ls.length,
             checked: ls.filter(l => l.dropped_at).length,
             changed: ls.filter(isChanged).length,
             short:   ls.filter(l => l.dropped_at && isChanged(l)).length }
  }).filter(s => s.total > 0), [data, lines])

  useEffect(() => {
    if (!sections.length) return
    if (section && sections.some(s => s.name === section)) return
    const first = driverMode ? sections.find(s => s.checked < s.total) : null
    setSection((first || sections[0]).name)
  }, [sections, section, driverMode])

  const current   = lines.filter(l => l.section === section)
  const checked   = lines.filter(l => l.dropped_at).length
  const left      = lines.length - checked
  const changes   = lines.filter(isChanged).length
  const leftBySec = sections.filter(s => s.checked < s.total).map(s => `${s.name} ${s.total - s.checked}`)

  const setLine = (lid, patch) =>
    setData(d => ({ ...d, lines: d.lines.map(l => l.id === lid ? { ...l, ...patch } : l) }))
  const mark = (lid, on) => setBusy(b => { const n = new Set(b); on ? n.add(lid) : n.delete(lid); return n })

  // ── Driver: check a line off ───────────────────────────────────────────────
  const drop = async (l, undo = false, allBack = null) => {
    const typed = draft[l.id]
    const qty = undo ? null : allBack ? 0
      : (typed === undefined || typed === '' || Number(typed) === l.sent ? null : Number(typed))
    const note = undo ? null : (why[l.id] || null)
    const back = undo ? 0 : l.sent - (qty ?? l.sent)
    const rsn = undo || back <= 0 ? null : (allBack || reason[l.id] || null)
    const temp = undo || temps[l.id] === undefined || temps[l.id] === '' ? null : Number(temps[l.id])
    const before = { ...l }
    setLine(l.id, undo
      ? { dropped_at: null, dropped_by: null, received_status: null, received_quantity: null, received_note: null,
          drop_temp_f: null, returned_quantity: null, return_reason: null }
      : { dropped_at: new Date().toISOString(), dropped_by: me?.name,
          received_status: qty === 0 ? 'returned' : null, received_quantity: qty, received_note: note,
          drop_temp_f: temp, returned_quantity: back > 0 ? back : null, return_reason: rsn })
    mark(l.id, true)
    try {
      await axios.put(`/api/purchase-order-items/${l.id}/drop`, undo ? { undo: true }
        : { quantity: qty, note, temp_f: temp, return_reason: rsn })
      if (!undo) {
        const clear = (d) => { const n = { ...d }; delete n[l.id]; return n }
        setDraft(clear); setReason(clear)
      }
    } catch (e) {
      setLine(l.id, before)
      setMsg({ kind: 'error', text: `${l.name}: ${apiError(e, 'not saved')}` })
    } finally { mark(l.id, false) }
  }

  // ── Store: change what arrived ─────────────────────────────────────────────
  const saveReceived = async (l, qty, note) => {
    const value = qty === null || qty === '' || Number(qty) === l.sent ? null : Number(qty)
    const before = { ...l }
    setLine(l.id, { received_quantity: value === 0 ? 0 : value, received_status: value === 0 ? 'returned' : (value === null ? null : 'received'),
                    received_note: note || null })
    setEditing(null)
    mark(l.id, true)
    try {
      await axios.put(`/api/purchase-order-items/${l.id}/receive`, { received_quantity: value, received_note: note || null })
    } catch (e) {
      setLine(l.id, before)
      if (e.response?.data?.code === 'store_staff_required') { if (!e.signInShown) try { await openSignIn() } catch { /* closed */ } }
      setMsg({ kind: 'error', text: `${l.name}: ${apiError(e, 'not saved')}` })
    } finally { mark(l.id, false) }
  }

  // ── Order actions ──────────────────────────────────────────────────────────
  const delivered = async () => {
    if (!(await ask('Mark this order delivered? You will be signed out after.', { title: 'Delivered', confirmLabel: 'Delivered' }))) return
    setActing(true); setMsg(null)
    try {
      await axios.post(`/api/purchase-orders/${id}/deliver`)
      refreshOperator?.()
      await load()
    } catch (e) { setMsg({ kind: 'error', text: apiError(e, 'Could not mark it delivered.') }) }
    finally { setActing(false) }
  }

  const receiveOrder = async (whole = false) => {
    const text = whole
      ? 'Receive the whole order as sent? Use this only if it was dropped off and the driver did not tap Delivered.'
      : (changes ? `Receive this order? ${changes} change${changes === 1 ? '' : 's'}; everything else counts as received in full.`
                 : 'Receive this order? Everything counts as received in full.')
    if (!(await ask(text, { title: 'Receive order', confirmLabel: 'Receive' }))) return
    setActing(true); setMsg(null)
    try {
      const res = await axios.post(`/api/purchase-orders/${id}/fulfill`, {})
      const missing = res.data?.missing_base || []
      if (missing.length) setMsg({ kind: 'warning', text: `Received. Usage can't count yet (no unit conversion): ${missing.join(', ')}.` })
      await load()
    } catch (e) {
      if (e.response?.data?.code === 'store_staff_required') { if (!e.signInShown) try { await openSignIn() } catch { /* closed */ } }
      setMsg({ kind: 'error', text: apiError(e, 'Could not receive the order.') })
    } finally { setActing(false) }
  }

  if (error) return <div className="page"><div className="alert alert-error">{error}</div></div>
  if (!data)  return <div className="spinner">Loading...</div>

  // Same order name as everywhere (order_names.py)
  const title = `${driverMode ? 'Drop-off' : 'Receiving'} · ${orderName(data)}`
  const sub = [
    data.location_name,
    `#${data.id}`,
    vendorNote(data) || (driverMode ? null : `from ${data.vendor_name}`),
    data.reference,
    data.delivered_at ? `delivered ${timeOf(data.delivered_at)}${data.delivered_by ? ' by ' + data.delivered_by : ''}`
      : data.shipped_at ? `shipped ${timeOf(data.shipped_at)}${data.shipped_by ? ' by ' + data.shipped_by : ''}` : null,
  ].filter(Boolean).join(' · ')

  // ── Rows ───────────────────────────────────────────────────────────────────
  const driverRow = (l) => {
    if (l.dropped_at) {
      const short = isChanged(l)
      const noteText = [tempText(l), short ? (backText(l) || l.received_note || (gotOf(l) === 0 ? 'none dropped' : 'less than sent')) : 'all of it',
                        short && backText(l) && l.received_note ? l.received_note : null].filter(Boolean).join(' · ')
      return (
        <div key={l.id} className={`rcv-row is-done ${short ? 'is-short' : ''}`}>
          <span className="rcv-mark">{short ? '!' : '✓'}</span>
          <span className="rcv-row-name">{l.name}</span>
          <span className="rcv-row-qty">{short ? `${fmt(gotOf(l))} of ${fmt(l.sent)}` : fmt(l.sent)} {l.unit}</span>
          <span className="rcv-row-note">{noteText}</span>
          <button className="rcv-undo" disabled={busy.has(l.id)} onClick={() => drop(l, true)}>Undo</button>
        </div>
      )
    }
    const value = draft[l.id] ?? fmt(l.sent)
    const n = value === '' ? l.sent : Number(value)
    const back = Math.max(0, +(l.sent - n).toFixed(4))
    const over = n > l.sent
    const needsTemp = l.temp_max != null
    const t = temps[l.id] ?? ''
    const tooWarm = needsTemp && t !== '' && Number(t) > l.temp_max
    const rsn = reason[l.id]
    const missing = (needsTemp && n > 0 && t === '') ? 'temp' : (back > 0 && !rsn) ? 'reason' : null
    return (
      <div key={l.id} className={`rcv-row is-open ${tooWarm ? 'is-warm' : ''} ${back > 0 ? 'has-back' : ''}`}>
        <span className="rcv-row-main">
          <span className="rcv-row-title">{l.name}</span>
          <span className="rcv-row-meta">Sent <b>{fmt(l.sent)}</b> {l.unit}{l.is_short ? ` · short at commissary (asked ${fmt(l.asked)})` : ''}</span>
        </span>
        {needsTemp && (
          <label className={`rcv-temp ${tooWarm ? 'is-warm' : ''} ${t === '' ? 'is-empty' : ''}`}>
            <span className="rcv-temp-label">Temp</span>
            <input className="rcv-temp-input" inputMode="decimal" aria-label={`Temperature of ${l.name}, °F`}
              placeholder="°F" value={t}
              onChange={e => setTemps(m => ({ ...m, [l.id]: e.target.value.replace(/[^0-9.-]/g, '') }))} />
            <span className="rcv-temp-max">≤ {fmt(l.temp_max)}°F</span>
          </label>
        )}
        {tooWarm ? (
          <>
            <span className="rcv-warm-msg">Above {fmt(l.temp_max)}°F: it can't be dropped.</span>
            <button className="rcv-back-all" disabled={busy.has(l.id)} onClick={() => drop(l, false, 'too_warm')}>
              Send all back · Too warm
            </button>
          </>
        ) : (
          <>
            <Stepper value={value} label={`Dropped off ${l.name}`} onChange={v => setDraft(d => ({ ...d, [l.id]: v }))} />
            <button className="rcv-go" disabled={busy.has(l.id) || !!missing || over}
              title={missing === 'temp' ? 'Take the temperature first' : missing === 'reason' ? "Pick why it isn't dropped off" : undefined}
              onClick={() => drop(l)}>
              {n === 0 ? (rsn === 'missing' ? '✓ None on truck' : 'Send all back') : '✓ Dropped'}
            </button>
          </>
        )}
        {!tooWarm && back > 0 && (
          <div className="rcv-back">
            <span className="rcv-back-label"><b>{fmt(back)} {l.unit}</b> not dropped off. Why?</span>
            <span className="rcv-reasons" role="group" aria-label={`Why ${l.name} isn't dropped off`}>
              {REASONS.map(([k, label]) => (
                <button key={k} type="button" className={`rcv-reason ${rsn === k ? 'is-on' : ''}`}
                  aria-pressed={rsn === k} onClick={() => setReason(m => ({ ...m, [l.id]: k }))}>{label}</button>
              ))}
            </span>
            <input className="input rcv-why" placeholder="Note (optional)" value={why[l.id] || ''}
                   onChange={e => setWhy(w => ({ ...w, [l.id]: e.target.value }))} />
          </div>
        )}
        {over && <span className="rcv-warm-msg">Only {fmt(l.sent)} were sent.</span>}
      </div>
    )
  }

  const storeRow = (l, canEdit) => {
    if (editing === l.id) {
      const value = draft[l.id] ?? fmt(gotOf(l))
      return (
        <div key={l.id} className="rcv-row is-editing">
          <span className="rcv-row-title">{l.name} <small>· sent {fmt(l.sent)} {l.unit}</small></span>
          <span className="rcv-edit-controls">
            <Stepper value={value} label={`Received ${l.name}`} onChange={v => setDraft(d => ({ ...d, [l.id]: v }))} />
            <label className="rcv-why-label">Why
              <input className="input rcv-why" value={why[l.id] ?? l.received_note ?? ''}
                     onChange={e => setWhy(w => ({ ...w, [l.id]: e.target.value }))} />
            </label>
            <button className="rcv-none" onClick={() => saveReceived(l, 0, why[l.id] ?? l.received_note)}>None</button>
            <button className="rcv-go" onClick={() => saveReceived(l, value, why[l.id] ?? l.received_note)}>Save</button>
            <button className="rcv-undo" onClick={() => setEditing(null)}>Cancel</button>
          </span>
        </div>
      )
    }
    const changed = isChanged(l)
    const none = gotOf(l) === 0
    const byDriver = changed && l.dropped_by && l.received_by === l.dropped_by
    const note = [
      !changed ? '' : (byDriver ? (backText(l) ? `Driver: ${backText(l)}` : `Driver dropped ${fmt(gotOf(l))}`)
                                 : none ? 'Not received' : `Received ${fmt(gotOf(l))}`),
      changed && l.received_note ? l.received_note : '',
      tempText(l) ? `${tempText(l)} at drop-off` : '',
    ].filter(Boolean).join(' · ')
    return (
      <div key={l.id} className={`rcv-row is-store ${changed ? (none ? 'is-none' : 'is-short') : ''}`}>
        <span className="rcv-mark">{!changed ? '✓' : none ? '×' : '!'}</span>
        <span className="rcv-row-main">
          <span className="rcv-row-name">{l.name}</span>
          {note && <span className={`rcv-row-why ${changed ? '' : 'is-muted'}`}>{note}</span>}
        </span>
        <span className="rcv-row-qty">{!changed ? fmt(l.sent) : none ? `none of ${fmt(l.sent)}` : `${fmt(gotOf(l))} of ${fmt(l.sent)}`} {l.unit}</span>
        {busy.has(l.id) && <span className="rcv-saving">saving…</span>}
        {canEdit && (changed && !byDriver
          ? <button className="rcv-change" onClick={() => saveReceived(l, null, null)}>Undo</button>
          : <button className="rcv-change" onClick={() => { setDraft(d => { const n = { ...d }; delete n[l.id]; return n }); setEditing(l.id) }}>Change</button>)}
      </div>
    )
  }

  const readRow = (l) => (
    <div key={l.id} className="rcv-row is-read">
      <span className="rcv-row-name">{l.name}</span>
      {l.is_short && <span className="rcv-flag">short at commissary: asked {fmt(l.asked)}</span>}
      <span className="rcv-row-qty">{fmt(l.sent)} {l.unit}</span>
    </div>
  )

  const secSub = (s) => driverMode
    ? (s.checked === s.total ? (s.short ? `✓ ${s.short} less than sent` : '✓ all checked') : `${s.total - s.checked} to check`)
    : storeMode || done ? (s.changed ? `${s.changed} changed` : 'all received') : `${s.total} lines`
  const secKind = (s) => driverMode ? (s.checked === s.total ? 'done' : '') : (storeMode || done) && s.changed ? 'changed' : ''

  return (
    <div className="page rcv-page">
      {confirmBox}

      <div className="rcv-top">
        <button className="btn btn-ghost rcv-back" onClick={() => navigate(`/orders/${id}`)}>← Back</button>
        <div className="rcv-title">
          <h1>{title}</h1>
          <span>{sub}</span>
        </div>
        {driverMode ? (
          <div className="rcv-progress">
            <span><b>{checked} of {lines.length}</b> lines checked</span>
            <div className="rcv-bar"><div className="rcv-bar-fill" style={{ width: `${lines.length ? Math.round(checked / lines.length * 100) : 0}%` }} /></div>
          </div>
        ) : (
          <span className={`rcv-status is-${data.status}`}>
            {done ? 'RECEIVED' : data.status === 'delivered' ? 'DELIVERED' : shipped ? 'ON ITS WAY' : data.status.toUpperCase()}
          </span>
        )}
      </div>

      {msg && (
        <div className={`alert ${msg.kind === 'error' ? 'alert-error' : 'alert-warning'} rcv-msg`}>
          <span>{msg.text}</span>
          <button className="btn btn-ghost btn-sm" onClick={() => setMsg(null)}>✕</button>
        </div>
      )}

      {shipped && !driverMode && (
        <div className="rcv-banner is-info">
          <div className="rcv-banner-text">
            <strong>On its way · shipped {timeOf(data.shipped_at)}{data.shipped_by ? ` by ${data.shipped_by}` : ''}</strong>
            <span>The driver starts the drop-off from the order page and checks off each line. You can change lines once it's delivered.</span>
          </div>
        </div>
      )}
      {storeMode && (
        <div className="rcv-banner is-ok">
          {data.status === 'delivered'
            ? <span>Everything counts as received. Change only what's wrong, until <strong>{untilOf(data.receive_by)}</strong>; then it's received automatically.</span>
            : <span><strong>Delivery day.</strong> Everything counts as received unless you change it. It's received automatically at the end of the day.</span>}
        </div>
      )}
      {done && (
        <div className="rcv-banner">
          <span>{data.auto_received ? `Received automatically at ${untilOf(data.fulfilled_at)}.` : `Received ${timeOf(data.fulfilled_at)} by ${data.fulfilled_by}.`}
            {' '}Lines nobody changed counted as received in full.</span>
        </div>
      )}
      {!data.receivable && !done && !shipped && (
        <div className="rcv-banner"><span>{data.receive_reason || 'This order cannot be received yet.'}</span></div>
      )}

      <div className="rcv-body">
        <nav className="rcv-rail" aria-label="Sections">
          <span className="rcv-rail-label">{data.location_name}'s sections</span>
          {sections.map(s => (
            <button key={s.name} className={`rcv-rail-item ${s.name === section ? 'is-current' : ''} state-${secKind(s)}`}
              onClick={() => { setSection(s.name); setEditing(null) }}>
              <span className="rcv-rail-text">
                <span className="rcv-rail-name">{s.name}</span>
                <span className="rcv-rail-sub">{secSub(s)}</span>
              </span>
              <span className="rcv-rail-count">{driverMode ? `${s.checked}/${s.total}` : s.total}</span>
            </button>
          ))}
        </nav>

        <div className="rcv-main">
          <div className="rcv-main-head">
            <h2>{section}</h2>
            {driverMode && <span className="rcv-main-left"><b>{current.filter(l => !l.dropped_at).length}</b> left to check</span>}
            {(storeMode || done) && <span className="rcv-main-left"><b>{current.filter(isChanged).length}</b> changed</span>}
          </div>
          <div className="rcv-list">
            {current.map(l => driverMode ? driverRow(l) : storeMode ? storeRow(l, true) : done ? storeRow(l, false) : readRow(l))}
          </div>
          {driverMode && <p className="rcv-hint">✓ Dropped = all of it is here. Less? Set what you're leaving with − / +, then pick Missing (not on the truck) or why it's going back, then ✓. Items with a Temp box need a reading first.</p>}
          {notSent > 0 && <p className="rcv-hint">{notSent} line{notSent === 1 ? '' : 's'} not sent (nothing to check).</p>}
        </div>
      </div>

      {driverMode && (
        <div className="rcv-foot">
          <span>{left ? <><b>{left} line{left === 1 ? '' : 's'}</b> still to check: {leftBySec.join(' · ')}</> : <b>Every line checked.</b>}</span>
          <button className="rcv-big" disabled={!!left || acting} onClick={delivered}>
            {left ? 'Delivered · check every line first' : acting ? 'Saving…' : 'Delivered'}
          </button>
        </div>
      )}
      {storeMode && (
        <div className="rcv-foot">
          <span><b>{changes} change{changes === 1 ? '' : 's'}</b> from what was sent · everything else received in full</span>
          <button className="rcv-big" disabled={acting} onClick={() => receiveOrder(false)}>{acting ? 'Saving…' : 'Receive order'}</button>
        </div>
      )}
      {shipped && !driverMode && data.receivable && (
        <div className="rcv-foot">
          <span className="rcv-muted">Driver left without tapping Delivered?</span>
          <button className="rcv-big is-plain" disabled={acting} onClick={() => receiveOrder(true)}>Receive whole order</button>
        </div>
      )}
    </div>
  )
}
