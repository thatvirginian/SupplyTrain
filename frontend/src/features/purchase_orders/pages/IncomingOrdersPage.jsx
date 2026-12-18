import { useState, useEffect } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import axios from 'axios'
import { useAuth } from '../../../core/auth/AuthContext.js'
import { useOperator } from '../../../core/operators/OperatorContext.jsx'
import { useConfirm } from '../../../core/components/useConfirm.jsx'
import { orderName, LAST_INCOMING } from '../orderConstants.js'
import { useOrderList, OrderListView, STATUSES_COMMISSARY } from '../components/OrderList.jsx'

// =============================================================================
// features/purchase_orders/pages/IncomingOrdersPage.jsx   (/orders/incoming)
// =============================================================================
// The commissary's view of the store orders it fills (split from Order History
// Dec 18; the list itself is components/OrderList.jsx).
//   • One commissary at a time. Commissary staff: the commissary vendor linked to
//     their location (the server decides). Admins: a selector of the commissary
//     vendors (?commissary_vendor_id, kept in the address), first linked one by
//     default; "All commissaries" to look across them.
//   • Ship a truck: picked orders get a checkbox; "Ship N" ships them together
//     (POST /purchase-orders/ship, one PIN for all; the server keeps a truck to
//     one commissary).
//   • The pick screen returns here, as last filtered (LAST_INCOMING).
// =============================================================================

const ALL = 'all'

export default function IncomingOrdersPage() {
  const location = useLocation()
  const [sp] = useSearchParams()
  const { isAdmin } = useAuth()
  const { shared, openSignIn } = useOperator()
  const [confirmBox, ask] = useConfirm()

  // ── Which commissary (admins choose; staff get theirs from the server) ──────
  const [cmVendors, setCmVendors] = useState([])
  const [cm, setCm] = useState(() => sp.get('commissary_vendor_id') || '')
  useEffect(() => {
    if (!isAdmin) return
    axios.get('/api/vendors', { params: { is_commissary: 'true' } })
      .then(r => {
        const list = (r.data || []).filter(v => v.is_commissary)
        // Linked to a commissary location first
        list.sort((a, b) => (!!b.commissary_location_id - !!a.commissary_location_id) || a.name.localeCompare(b.name))
        setCmVendors(list)
        setCm(cur => cur || (list[0] ? String(list[0].id) : ALL))
      })
      .catch(e => { console.error('Failed to load commissaries', e); setCm(cur => cur || ALL) })
  }, [isAdmin])
  const waiting = isAdmin && !cm               // admins: list waits for the default commissary
  // 'all' goes to the server too (read as none) so the choice stays in the address
  const list = useOrderList({
    scope: 'incoming',
    extra: { commissary_vendor_id: isAdmin ? cm : '' },
    enabled: !waiting,
  })
  const cmName = cmVendors.find(v => String(v.id) === cm)?.name

  // The pick screen returns to this list with the same filters
  useEffect(() => {
    try { sessionStorage.setItem(LAST_INCOMING, location.pathname + location.search) } catch { /* private mode */ }
  }, [location.pathname, location.search])

  // ── Ship a truck ────────────────────────────────────────────────────────────
  const { orders, fetchOrders } = list
  const [selected, setSelected] = useState(() => new Set())
  const [shipping, setShipping] = useState(false)
  const [msg, setMsg] = useState(null)
  const can = (o) => o.is_commissary && o.status === 'picked'
  // Keep only selections still on screen and still picked
  useEffect(() => {
    setSelected(prev => {
      const ok = new Set(orders.filter(can).map(o => o.id))
      const next = new Set([...prev].filter(id => ok.has(id)))
      return next.size === prev.size ? prev : next
    })
  }, [orders])
  // A different commissary: start the truck over
  useEffect(() => { setSelected(new Set()) }, [cm])
  const pickedOnScreen = orders.filter(can)
  const all = pickedOnScreen.length > 0 && pickedOnScreen.every(o => selected.has(o.id))
  const toggle = (id) => setSelected(prev => {
    const next = new Set(prev)
    next.has(id) ? next.delete(id) : next.add(id)
    return next
  })
  const toggleAll = () => setSelected(all ? new Set() : new Set(pickedOnScreen.map(o => o.id)))

  const shipSelected = async () => {
    const chosen = orders.filter(o => selected.has(o.id))
    if (!chosen.length) return
    if (new Set(chosen.map(o => o.vendor_id)).size > 1) {
      setMsg({ kind: 'error', text: 'These orders are from more than one commissary. Choose one commissary at the top and ship its orders.' })
      return
    }
    let who = null
    if (shared) {
      try { who = await openSignIn() } catch { return }     // whoever takes the truck out
    }
    const names = chosen.map(o => `${o.location_name} · ${orderName(o)}`)
    if (!(await ask(`Ship ${chosen.length} order${chosen.length === 1 ? '' : 's'}${who?.name ? ` as ${who.name}` : ''}?\n\n${names.join('\n')}`,
                    { title: 'Ship orders', confirmLabel: `Ship ${chosen.length}` }))) return
    setShipping(true); setMsg(null)
    try {
      const res = await axios.post('/api/purchase-orders/ship', { ids: chosen.map(o => o.id) })
      const { shipped = [], skipped = [], shipped_by } = res.data || {}
      const skippedText = skipped.length
        ? ` Not shipped: ${skipped.map(k => `#${k.id} (${k.reason})`).join(', ')}.` : ''
      setMsg({ kind: skipped.length ? 'error' : 'success',
               text: `Shipped ${shipped.length} order${shipped.length === 1 ? '' : 's'} by ${shipped_by || 'you'}.${skippedText}` })
      setSelected(new Set())
    } catch (e) {
      const d = e.response?.data
      const skippedText = d?.skipped?.length ? ` ${d.skipped.map(k => `#${k.id} (${k.reason})`).join(', ')}.` : ''
      setMsg({ kind: 'error', text: `${d?.error || 'Not shipped.'}${skippedText}` })
    } finally { setShipping(false); fetchOrders() }
  }

  const selector = isAdmin && cmVendors.length > 0 && (
    <label className="oh-cm-select">
      <span>Commissary</span>
      <select className="input" value={cm} onChange={e => setCm(e.target.value)} aria-label="Which commissary">
        {cmVendors.map(v => (
          <option key={v.id} value={String(v.id)}>
            {v.name}{v.commissary_location_name && v.commissary_location_name !== v.name ? ` (${v.commissary_location_name})` : ''}
          </option>
        ))}
        {cmVendors.length > 1 && <option value={ALL}>All commissaries</option>}
      </select>
    </label>
  )

  if (waiting) return <div className="spinner">Loading…</div>

  return (
    <>
      <OrderListView
        list={list}
        title={cmName && cm !== ALL ? `Incoming Orders · ${cmName}` : 'Incoming Orders'}
        headerAction={selector}
        commView
        statusBase={STATUSES_COMMISSARY}
        filters={{ store: true }}
        notice={msg && (
          <div className={`alert ${msg.kind === 'error' ? 'alert-error' : 'alert-success'}`} style={{ marginBottom: '0.75rem' }}>
            <span>{msg.text}</span>
            <button className="btn btn-ghost btn-sm" aria-label="Dismiss" onClick={() => setMsg(null)}>✕</button>
          </div>
        )}
        selection={{ can, selected, toggle, all, toggleAll,
                     label: (o) => `Select ${o.location_name} ${orderName(o)} to ship` }}
        footer={selected.size > 0 && (
          <div className="oh-shipbar" role="region" aria-label="Ship selected orders">
            <span><b>{selected.size}</b> picked order{selected.size === 1 ? '' : 's'} selected</span>
            {!all && (
              <button className="btn btn-ghost" onClick={toggleAll} disabled={shipping}>Select all {pickedOnScreen.length} picked</button>
            )}
            <button className="btn btn-ghost" onClick={() => setSelected(new Set())} disabled={shipping}>Clear</button>
            <button className="btn btn-primary" onClick={shipSelected} disabled={shipping}>
              {shipping ? 'Shipping…' : `Ship ${selected.size}${shared ? ' (PIN)' : ''}`}
            </button>
          </div>
        )}
      />
      {confirmBox}
    </>
  )
}
