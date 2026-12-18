import { useState, useEffect, useCallback, useMemo } from 'react'
import { useNavigate, useSearchParams, useLocation } from 'react-router-dom'
import axios from 'axios'
import { formatDateShort } from '../../../core/utils/dateUtils.js'
import { useAuth } from '../../../core/auth/AuthContext.js'
import { orderReasonLabel, orderStatusLabel, orderName, vendorNote, orderKindLabel, LAST_INCOMING } from '../orderConstants.js'
import { useOperator } from '../../../core/operators/OperatorContext.jsx'
import { useConfirm } from '../../../core/components/useConfirm.jsx'
import '../../../core/styles/shared-ui.css'
import './PurchaseOrderHistoryPage.css'

// =============================================================================
// features/purchase_orders/pages/PurchaseOrderHistoryPage.jsx
// =============================================================================
// The order list (Dec 17 design, canvas "Order history redesign").
//   /orders/history    Order History: admins all, stores their own
//   /orders/incoming   Incoming Orders (commissary): the store orders it fills
//   /orders/ours       Order History of the login's own location (the
//                      commissary's own PFG / Leonard orders)
// Day bar (‹ Today ›, Delivery / Ordered, Pick dates), status chips with counts,
// search (store, order name, #number), one Filters button whose choices show as
// removable chips. A table on wide screens, cards when narrow or upright.
// Opened with no filters: today's orders by delivery date. Filters live in the
// address so a link (e.g. from the commissary dashboard) opens the list filtered.
// Incoming Orders, commissary staff and admins (Dec 18): picked commissary orders
// get a checkbox; select the orders on one truck and "Ship N" ships them together
// (POST /purchase-orders/ship, one PIN for all). The pick screen comes back here
// (the last Incoming Orders address, filters kept: LAST_INCOMING).
// =============================================================================

const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const localDate = (n = 0) => { const d = new Date(); d.setDate(d.getDate() + n); return ymd(d) }
const shift = (iso, n) => { const d = new Date(iso + 'T12:00:00'); d.setDate(d.getDate() + n); return ymd(d) }
const dayName = (iso) => {
  if (iso === localDate(0))  return 'Today'
  if (iso === localDate(1))  return 'Tomorrow'
  if (iso === localDate(-1)) return 'Yesterday'
  return new Date(iso + 'T12:00:00').toLocaleDateString([], { weekday: 'long' })
}
const listDate = (iso) => {
  if (!iso) return '—'
  const d = new Date(String(iso).slice(0, 10) + 'T12:00:00')
  return d.getFullYear() === new Date().getFullYear()
    ? d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })
    : formatDateShort(iso)
}
const shortDate = (iso) => new Date(iso + 'T12:00:00').toLocaleDateString([], { month: 'short', day: 'numeric' })

// Status chips per list; "fulfilled" reads as Received
const STATUS_ORDER = ['open', 'accepted', 'picking', 'picked', 'shipped', 'delivered', 'fulfilled', 'cancelled']
const DOT = { open: '#ea580c', accepted: '#4f46e5', picking: '#2563eb', picked: '#2563eb', shipped: '#2563eb',
              delivered: '#d97706', fulfilled: '#16a34a', cancelled: '#dc2626' }
const statusName = (s) => s === 'fulfilled' ? 'Received' : (orderStatusLabel(s) || s)

export default function PurchaseOrderHistoryPage({ scope }) {
  const navigate = useNavigate()
  const location = useLocation()
  const { shared, openSignIn } = useOperator()
  const [confirmBox, ask] = useConfirm()
  const { isStoreUser, isCommUser, isAdmin } = useAuth()
  const [sp, setSp] = useSearchParams()

  // Commissary-facing list: no vendor line / Commissary badge (every order is the commissary's)
  const commView = scope === 'incoming' || (isCommUser && !isAdmin && !scope)
  const title = scope === 'incoming' ? 'Incoming Orders' : 'Order History'
  const showLocationFilter = isAdmin || scope === 'incoming' || (isCommUser && !scope)

  // ── Filters (from the address; none = today by delivery date) ──────────────
  const fresh = [...sp.keys()].length === 0
  const allDates = sp.get('dates') === 'all' && !sp.get('date_from') && !sp.get('date_to')
  const [dateField, setDateField] = useState(() => fresh || sp.get('date_field') === 'delivery' ? 'delivery' : 'order')
  const [dateFrom,  setDateFrom]  = useState(() => fresh ? localDate(0) : (allDates ? '' : sp.get('date_from') || ''))
  const [dateTo,    setDateTo]    = useState(() => fresh ? localDate(0) : (allDates ? '' : sp.get('date_to') || ''))
  const [status,    setStatus]    = useState(() => sp.get('status') || '')
  const [locationId, setLocationId] = useState(() => sp.get('location_id') || '')
  const [vendorId,  setVendorId]  = useState(() => sp.get('vendor_id') || '')
  const [isComm,    setIsComm]    = useState(() => scope ? '' : sp.get('is_commissary') || '')
  const [orderType, setOrderType] = useState(() => sp.get('order_type') || '')
  const [q,         setQ]         = useState(() => sp.get('q') || '')
  const [qLive,     setQLive]     = useState(q)
  const [page,      setPage]      = useState(1)
  const [panel,     setPanel]     = useState(null)    // null | 'dates' | 'filters'
  const PER_PAGE = 25

  const [orders, setOrders] = useState([])
  const [counts, setCounts] = useState({})
  const [total,  setTotal]  = useState(0)
  const [loading, setLoading] = useState(true)
  const [locations, setLocations] = useState([])
  const [vendors,   setVendors]   = useState([])
  const [selected,  setSelected]  = useState(() => new Set())   // picked orders to ship together
  const [shipping,  setShipping]  = useState(false)
  const [msg,       setMsg]       = useState(null)

  // Search: wait for a pause in typing
  useEffect(() => { const t = setTimeout(() => setQ(qLive.trim()), 300); return () => clearTimeout(t) }, [qLive])

  const fetchOrders = useCallback(async () => {
    setLoading(true)
    try {
      const params = { page, per_page: PER_PAGE, date_field: dateField }
      if (scope)      params.scope         = scope
      if (status)     params.status        = status
      if (locationId) params.location_id   = locationId
      if (vendorId)   params.vendor_id     = vendorId
      if (isComm)     params.is_commissary = isComm
      if (orderType)  params.order_type    = orderType
      if (q)          params.q             = q
      if (dateFrom)   params.date_from     = dateFrom
      if (dateTo)     params.date_to       = dateTo
      const res = await axios.get('/api/purchase-orders', { params })
      setOrders(res.data.orders || [])
      setTotal(res.data.total || 0)
      setCounts(res.data.status_counts || {})
    } catch (e) {
      console.error('Failed to load orders', e)
    } finally {
      setLoading(false)
    }
  }, [scope, status, locationId, vendorId, isComm, orderType, q, dateField, dateFrom, dateTo, page])

  useEffect(() => {
    Promise.all([axios.get('/api/locations'), axios.get('/api/vendors')])
      .then(([l, v]) => { setLocations(l.data || []); setVendors(v.data || []) })
      .catch(e => console.error('Failed to load filters', e))
  }, [])

  // Keep the address in step (replace: no extra Back steps)
  useEffect(() => {
    const next = new URLSearchParams()
    const put = (k, v) => { if (v) next.set(k, v) }
    if (dateField === 'delivery') next.set('date_field', 'delivery')
    put('date_from', dateFrom); put('date_to', dateTo)
    if (!dateFrom && !dateTo) next.set('dates', 'all')
    put('status', status); put('location_id', locationId); put('vendor_id', vendorId)
    put('is_commissary', isComm); put('order_type', orderType); put('q', q)
    if (next.toString() !== sp.toString()) setSp(next, { replace: true })
  }, [dateField, dateFrom, dateTo, status, locationId, vendorId, isComm, orderType, q])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setPage(1) }, [scope, status, locationId, vendorId, isComm, orderType, q, dateField, dateFrom, dateTo])
  useEffect(() => { fetchOrders() }, [fetchOrders])

  // ── Ship several (Incoming Orders) ─────────────────────────────────────────
  const canShip = scope === 'incoming' && (isAdmin || isCommUser)
  const shippable = (o) => canShip && o.is_commissary && o.status === 'picked'
  const anyShippable = orders.some(shippable)
  // Keep only selections still on screen and still picked
  useEffect(() => {
    setSelected(prev => {
      const ok = new Set(orders.filter(shippable).map(o => o.id))
      const next = new Set([...prev].filter(id => ok.has(id)))
      return next.size === prev.size ? prev : next
    })
  }, [orders])   // eslint-disable-line react-hooks/exhaustive-deps
  // The pick screen returns to this list with the same filters
  useEffect(() => {
    if (scope === 'incoming') {
      try { sessionStorage.setItem(LAST_INCOMING, location.pathname + location.search) } catch { /* private mode */ }
    }
  }, [scope, location.pathname, location.search])
  const toggle = (id) => setSelected(prev => {
    const next = new Set(prev)
    next.has(id) ? next.delete(id) : next.add(id)
    return next
  })
  const pickedOnScreen = orders.filter(shippable)
  const allPicked = pickedOnScreen.length > 0 && pickedOnScreen.every(o => selected.has(o.id))
  const toggleAll = () => setSelected(allPicked ? new Set() : new Set(pickedOnScreen.map(o => o.id)))
  const shipSelected = async () => {
    const chosen = orders.filter(o => selected.has(o.id))
    if (!chosen.length) return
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

  // ── Day bar ────────────────────────────────────────────────────────────────
  const oneDay = dateFrom && dateFrom === dateTo
  const dayLabel = !dateFrom && !dateTo ? { big: 'All dates', small: dateField === 'delivery' ? 'by delivery' : 'by order date' }
    : oneDay ? { big: dayName(dateFrom), small: listDate(dateFrom) }
    : { big: `${dateFrom ? shortDate(dateFrom) : '…'} – ${dateTo ? shortDate(dateTo) : '…'}`, small: 'date range' }
  const step = (n) => {
    if (!dateFrom && !dateTo) { const d = localDate(n); setDateFrom(d); setDateTo(d); return }
    if (dateFrom) setDateFrom(shift(dateFrom, n))
    if (dateTo)   setDateTo(shift(dateTo, n))
  }

  // ── Status chips ───────────────────────────────────────────────────────────
  const statusList = useMemo(() => {
    const base = scope === 'incoming' || commView
      ? ['open', 'accepted', 'picking', 'picked', 'shipped', 'delivered', 'fulfilled']
      : ['open', 'accepted', 'shipped', 'delivered', 'fulfilled']
    return STATUS_ORDER.filter(s => base.includes(s) || counts[s])
  }, [scope, commView, counts])
  const allCount = Object.values(counts).reduce((a, b) => a + b, 0)
  const multiStatus = status.includes(',')

  // ── Filters panel / chips ──────────────────────────────────────────────────
  const locName = (id) => locations.find(l => l.store_guid === id)?.location_name || 'Store'
  const venName = (id) => vendors.find(v => String(v.id) === String(id))?.name || 'Vendor'
  const active = [
    locationId && { k: 'loc', label: `Store: ${locName(locationId)}`, clear: () => setLocationId('') },
    vendorId   && { k: 'ven', label: `Vendor: ${venName(vendorId)}`, clear: () => setVendorId('') },
    isComm     && { k: 'kind', label: isComm === 'true' ? 'Commissary orders' : 'Purchase orders', clear: () => setIsComm('') },
    orderType  && { k: 'type', label: orderType === 'scheduled' ? 'Scheduled' : 'Unscheduled', clear: () => setOrderType('') },
    multiStatus && { k: 'st', label: status === 'open,accepted,picking,picked' ? 'Not shipped yet'
                      : `Status: ${status.split(',').map(statusName).join(', ')}`, clear: () => setStatus('') },
  ].filter(Boolean)
  const filterCount = active.filter(a => a.k !== 'st').length

  // ── Row pieces ─────────────────────────────────────────────────────────────
  // Under the name: the reference note, and the vendor when it isn't the commissary
  const orderSub = (o) => [o.reference, vendorNote(o)].filter(Boolean).join(' · ')
  const typeBadge = (o) => o.order_type === 'unscheduled'
    ? <span className={`oh-badge t-${o.reason || 'other'}`} title={o.reference || 'Unscheduled order'}>{orderReasonLabel(o.reason)}</span>
    : <span className="oh-badge" title="From the store's order sheet">Scheduled</span>
  const kindBadge = (o) => commView ? null
    : <span className={`oh-badge ${o.is_commissary ? 't-commissary' : 't-purchase'}`}
        title={o.is_commissary ? 'Commissary order' : 'Outside vendor order'}>{orderKindLabel(o)}</span>
  const statusBadge = (o) => <span className={`oh-badge s-${o.status}`}>{statusName(o.status)}</span>
  const progress = (o) => o.status === 'picking' && o.sections_total
    ? <span className="oh-progress">{o.sections_done} of {o.sections_total} sections</span> : null
  const open = (o) => navigate(`/orders/${o.id}`)

  const pages = Math.ceil(total / PER_PAGE)
  const subtitle = loading ? 'Loading…'
    : oneDay && dateField === 'delivery' ? `${total} order${total === 1 ? '' : 's'} delivering ${dayName(dateFrom).toLowerCase() === 'today' ? 'today' : listDate(dateFrom)}`
    : `${total} order${total === 1 ? '' : 's'}`

  return (
    <div className="page">
      <div className="oh-head">
        <div className="oh-head-title">
          <h1>{title}</h1>
          <span className="oh-head-sub">{subtitle}</span>
        </div>
        {isStoreUser && scope !== 'incoming' && (
          <button className="btn btn-secondary" onClick={() => navigate('/orders/new')}>+ Unscheduled order</button>
        )}
      </div>

      <div className="oh-bar">
        <div className="oh-seg" role="group" aria-label="Which date">
          <button className={dateField === 'delivery' ? 'is-on' : ''} onClick={() => setDateField('delivery')}>Delivery</button>
          <button className={dateField === 'order' ? 'is-on' : ''} onClick={() => setDateField('order')}>Ordered</button>
        </div>
        <div className="oh-day">
          <button className="oh-step" aria-label="Day before" onClick={() => step(-1)}>‹</button>
          <div className="oh-day-label"><b>{dayLabel.big}</b><span>{dayLabel.small}</span></div>
          <button className="oh-step" aria-label="Day after" onClick={() => step(1)}>›</button>
        </div>
        <button className="oh-link" onClick={() => setPanel(p => p === 'dates' ? null : 'dates')}>Pick dates…</button>
        <label className="oh-search">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true" style={{ color: 'var(--text-muted)' }}>
            <circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" />
          </svg>
          <input aria-label="Search orders" placeholder="Search store, order or #" value={qLive}
                 onChange={e => setQLive(e.target.value)} />
          {qLive && <button className="oh-link" style={{ minHeight: 32, padding: 0 }} aria-label="Clear search" onClick={() => setQLive('')}>✕</button>}
        </label>
        <button className={`oh-filters-btn ${filterCount ? 'is-on' : ''}`} onClick={() => setPanel(p => p === 'filters' ? null : 'filters')}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><path d="M4 6h16M7 12h10M10 18h4" /></svg>
          Filters {filterCount > 0 && <span className="oh-n">{filterCount}</span>}
        </button>
      </div>

      {panel === 'dates' && (
        <div className="oh-panel">
          <label>From<input className="input" type="date" value={dateFrom} onChange={e => setDateFrom(e.target.value)} /></label>
          <label>To<input className="input" type="date" value={dateTo} min={dateFrom || undefined} onChange={e => setDateTo(e.target.value)} /></label>
          <div className="oh-panel-end">
            <button className="btn btn-ghost" onClick={() => { setDateFrom(''); setDateTo(''); setPanel(null) }}>All dates</button>
            <button className="btn btn-ghost" onClick={() => { setDateFrom(localDate(0)); setDateTo(localDate(0)); setPanel(null) }}>Today</button>
            <button className="btn btn-primary" onClick={() => setPanel(null)}>Done</button>
          </div>
        </div>
      )}
      {panel === 'filters' && (
        <div className="oh-panel">
          {showLocationFilter && (
            <label>Store
              <select className="input" value={locationId} onChange={e => setLocationId(e.target.value)}>
                <option value="">All stores</option>
                {locations.map(l => <option key={l.store_guid} value={l.store_guid}>{l.location_name}</option>)}
              </select>
            </label>
          )}
          {scope !== 'incoming' && (
            <label>Vendor
              <select className="input" value={vendorId} onChange={e => setVendorId(e.target.value)}>
                <option value="">All vendors</option>
                {vendors.map(v => <option key={v.id} value={v.id}>{v.name}</option>)}
              </select>
            </label>
          )}
          {!scope && !commView && (
            <label>Kind
              <select className="input" value={isComm} onChange={e => setIsComm(e.target.value)}>
                <option value="">Commissary + purchase</option>
                <option value="true">Commissary orders</option>
                <option value="false">Purchase orders</option>
              </select>
            </label>
          )}
          <label>Type
            <select className="input" value={orderType} onChange={e => setOrderType(e.target.value)}>
              <option value="">Scheduled + unscheduled</option>
              <option value="scheduled">Scheduled (order sheet)</option>
              <option value="unscheduled">Unscheduled (catering etc.)</option>
            </select>
          </label>
          <div className="oh-panel-end">
            {filterCount > 0 && <button className="btn btn-ghost" onClick={() => { setLocationId(''); setVendorId(''); setIsComm(''); setOrderType('') }}>Clear filters</button>}
            <button className="btn btn-primary" onClick={() => setPanel(null)}>Done</button>
          </div>
        </div>
      )}

      {msg && (
        <div className={`alert ${msg.kind === 'error' ? 'alert-error' : 'alert-success'}`} style={{ marginBottom: '0.75rem' }}>
          <span>{msg.text}</span>
          <button className="btn btn-ghost btn-sm" aria-label="Dismiss" onClick={() => setMsg(null)}>✕</button>
        </div>
      )}

      <div className="oh-chips">
        <button className={`oh-chip ${!status ? 'is-on' : ''}`} onClick={() => setStatus('')}>All <b>{allCount}</b></button>
        {statusList.map(s => (
          <button key={s} className={`oh-chip ${status === s ? 'is-on' : ''} ${!counts[s] ? 'is-zero' : ''}`}
            onClick={() => setStatus(status === s ? '' : s)}>
            <span className="oh-dot" style={{ background: DOT[s] }} />{statusName(s)} <b>{counts[s] || 0}</b>
          </button>
        ))}
        {active.length > 0 && <span className="oh-sep" />}
        {active.map(a => (
          <span key={a.k} className="oh-active">{a.label}
            <button aria-label={`Remove ${a.label}`} onClick={a.clear}>✕</button>
          </span>
        ))}
      </div>

      {!loading && orders.length === 0 ? (
        <div className="oh-empty">
          No orders{q ? ` matching "${q}"` : ''}{oneDay ? ` for ${dayName(dateFrom).toLowerCase() === 'today' ? 'today' : listDate(dateFrom)}` : ''}.
          {(oneDay || q || status || filterCount > 0) && (
            <div style={{ marginTop: '0.75rem' }}>
              <button className="btn btn-ghost" onClick={() => { setDateFrom(''); setDateTo(''); setQLive(''); setStatus('') }}>Show all dates</button>
            </div>
          )}
        </div>
      ) : (
        <>
          <table className="oh-table">
            <thead>
              <tr>
                {anyShippable && (
                  <th scope="col" className="oh-check">
                    <input type="checkbox" checked={allPicked} onChange={toggleAll}
                      aria-label="Select all picked orders" title="Select all picked orders" />
                  </th>
                )}
                <th scope="col" style={{ width: '12%' }}>Store</th>
                <th scope="col" style={{ width: commView ? '41%' : '38%' }}>Order</th>
                <th scope="col" style={{ width: '12%' }}>{dateField === 'delivery' ? 'Delivery' : 'Ordered'}</th>
                <th scope="col" style={{ width: commView ? '8%' : '11%' }}>Type</th>
                <th scope="col" style={{ width: '6%', textAlign: 'right' }}>Items</th>
                <th scope="col" style={{ width: '17%' }}>Status</th>
                <th scope="col" style={{ width: '4%' }} aria-label="Open" />
              </tr>
            </thead>
            <tbody>
              {orders.map(o => (
                <tr key={o.id} onClick={() => open(o)} className={selected.has(o.id) ? 'is-selected' : ''}>
                  {anyShippable && (
                    <td className="oh-check" onClick={e => e.stopPropagation()}>
                      {shippable(o) && (
                        <input type="checkbox" checked={selected.has(o.id)} onChange={() => toggle(o.id)}
                          aria-label={`Select ${o.location_name} ${orderName(o)} to ship`} />
                      )}
                    </td>
                  )}
                  <td className="oh-store">{o.location_name}</td>
                  <td className="oh-c-order">
                    <span className="oh-oname">{orderName(o)}</span><span className="oh-ono">#{o.id}</span>
                    {orderSub(o) && <span className="oh-ovendor">{orderSub(o)}</span>}
                  </td>
                  <td>{listDate(dateField === 'delivery' ? o.expected_date : o.order_date)}</td>
                  <td><span style={{ display: 'inline-flex', gap: '0.3rem' }}>{kindBadge(o)}{typeBadge(o)}</span></td>
                  <td className="oh-num">{o.line_item_count}</td>
                  <td>{statusBadge(o)}{progress(o)}</td>
                  <td className="oh-go">›</td>
                </tr>
              ))}
            </tbody>
          </table>

          <div className="oh-cards">
            {orders.map(o => (
              <div key={o.id} className={`oh-card-row ${selected.has(o.id) ? 'is-selected' : ''}`}>
              {anyShippable && (
                <label className="oh-card-check">
                  {shippable(o) && (
                    <input type="checkbox" checked={selected.has(o.id)} onChange={() => toggle(o.id)}
                      aria-label={`Select ${o.location_name} ${orderName(o)} to ship`} />
                  )}
                </label>
              )}
              <button className="oh-card" onClick={() => open(o)}>
                <span className="oh-card-main">
                  <span className="oh-card-l1">
                    <span className="oh-store">{o.location_name}</span>
                    {kindBadge(o)}{typeBadge(o)}
                    <span className="oh-right">{statusBadge(o)}</span>
                  </span>
                  <span className="oh-card-l2">
                    <span className="oh-oname">{orderName(o)}</span>
                    <span className="oh-ono">#{o.id}</span>
                    {o.reference && <span className="oh-oref">{o.reference}</span>}
                    <span className="oh-right">
                      {!oneDay && `${listDate(dateField === 'delivery' ? o.expected_date : o.order_date)} · `}
                      {o.line_item_count} items
                      {o.status === 'picking' && o.sections_total ? ` · ${o.sections_done} of ${o.sections_total} sections` : ''}
                      {vendorNote(o) ? ` · ${vendorNote(o)}` : ''}
                    </span>
                  </span>
                </span>
                <span className="oh-card-go" aria-hidden="true">›</span>
              </button>
              </div>
            ))}
          </div>
        </>
      )}

      {selected.size > 0 && (
        <div className="oh-shipbar" role="region" aria-label="Ship selected orders">
          <span><b>{selected.size}</b> picked order{selected.size === 1 ? '' : 's'} selected</span>
          {!allPicked && (
            <button className="btn btn-ghost" onClick={toggleAll} disabled={shipping}>Select all {pickedOnScreen.length} picked</button>
          )}
          <button className="btn btn-ghost" onClick={() => setSelected(new Set())} disabled={shipping}>Clear</button>
          <button className="btn btn-primary" onClick={shipSelected} disabled={shipping}>
            {shipping ? 'Shipping…' : `Ship ${selected.size}${shared ? ' (PIN)' : ''}`}
          </button>
        </div>
      )}
      {confirmBox}

      {pages > 1 && (
        <div className="pagination">
          <button className="btn btn-ghost" disabled={page === 1} onClick={() => setPage(p => p - 1)}>← Prev</button>
          <span className="pagination-info">Page {page} of {pages}</span>
          <button className="btn btn-ghost" disabled={page === pages} onClick={() => setPage(p => p + 1)}>Next →</button>
        </div>
      )}
    </div>
  )
}
