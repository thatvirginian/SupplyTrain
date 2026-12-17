// =============================================================================
// features/commissary/pages/CommissaryDashboardPage.jsx   (/commissary-dashboard)
// =============================================================================
// The commissary's home page: where today's store orders stand. Small bits with
// links: orders due today or tomorrow only, a few per card and "+N more" to the
// full list; older orders not yet shipped are one line at the bottom.
//   • Status tiles -> Incoming Orders filtered to that status
//   • Picking now (section by section) -> the pick screen
//   • Ready to go out: Ship right here (PIN, then an in-page confirm)
//   • Waiting to be accepted: Accept right here (in-page confirm)
//   • Coming in for tomorrow, and the commissary's own orders / transfers
// Loads on open, on Refresh, and when the tablet comes back to this page.
// (Production is left off until production planning is fleshed out.)
// =============================================================================
import { useState, useEffect, useCallback } from 'react'
import { useNavigate, Link } from 'react-router-dom'
import axios from 'axios'
import { useOperator } from '../../../core/operators/OperatorContext.jsx'
import { useConfirm } from '../../../core/components/useConfirm.jsx'
import { formatDate } from '../../../core/utils/dateUtils.js'
import { orderReasonLabel, orderStatusLabel, orderName } from '../../purchase_orders/orderConstants.js'
import '../../../core/styles/shared-ui.css'
import './CommissaryDashboardPage.css'

const apiError = (e, fallback) => e?.response?.data?.error || fallback
const ordersUrl = (params) => `/orders/incoming?${new URLSearchParams({ dates: 'all', ...params })}`
const shortDay  = (d) => d ? new Date(`${String(d).slice(0, 10)}T12:00:00`).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }) : '—'

const TILES = [
  { key: 'open',          label: 'To accept',  sub: 'open',          status: 'open',     tone: 'warn' },
  { key: 'accepted',      label: 'Accepted',   sub: 'not started',   status: 'accepted', tone: 'info' },
  { key: 'picking',       label: 'Picking',    sub: 'in progress',   status: 'picking',  tone: 'info' },
  { key: 'picked',        label: 'Picked',     sub: 'ready to ship', status: 'picked',   tone: 'ok' },
  { key: 'shipped_today', label: 'Shipped',    sub: 'today',         status: 'shipped',  tone: 'muted' },
]

// "+3 more →" under a card when it shows only some of its orders
function More({ shown, total, to }) {
  if (total <= shown) return null
  return <Link className="cd-more" to={to}>+{total - shown} more →</Link>
}

// The order's name next to the store (order_names.py): "AR - CM - FOOD 1 - A" (additional),
// or the count sheet's name, so two orders for one store can be told apart
function Tag({ order }) {
  return <span className="cd-oname" title={order.reference || undefined}>{orderName(order)}</span>
}

export default function CommissaryDashboardPage() {
  const navigate = useNavigate()
  const { shared, openSignIn } = useOperator()
  const [confirmBox, ask] = useConfirm()

  const [data,  setData]  = useState(null)
  const [error, setError] = useState(null)
  const [msg,   setMsg]   = useState(null)       // {kind, text}
  const [busy,  setBusy]  = useState(null)       // order id being acted on

  const load = useCallback(async () => {
    try {
      const res = await axios.get('/api/commissary-dashboard')
      setData(res.data); setError(null)
    } catch (e) {
      setError(apiError(e, 'Could not load the dashboard.'))
    }
  }, [])

  useEffect(() => { load() }, [load])
  // Back on this page (tablet woke up, switched apps): fresh numbers, no polling
  useEffect(() => {
    const onShow = () => { if (!document.hidden) load() }
    document.addEventListener('visibilitychange', onShow)
    return () => document.removeEventListener('visibilitychange', onShow)
  }, [load])

  const accept = async (o) => {
    if (!(await ask(`Accept ${o.location_name} · ${orderName(o)}? The store can no longer change it.`,
                    { title: 'Accept order', confirmLabel: 'Accept' }))) return
    setBusy(o.id); setMsg(null)
    try {
      await axios.post(`/api/purchase-orders/${o.id}/accept`)
      setMsg({ kind: 'success', text: `${o.location_name} · ${orderName(o)} accepted.` })
    } catch (e) {
      setMsg({ kind: 'error', text: apiError(e, 'Not accepted.') })
    } finally { setBusy(null); load() }
  }

  const ship = async (o) => {
    let who = null
    if (shared) {
      try { who = await openSignIn() } catch { return }      // whoever takes it out
    }
    if (!(await ask(`Ship ${o.location_name} · ${orderName(o)}${who?.name ? ` as ${who.name}` : ''}?`,
                    { title: 'Ship order', confirmLabel: 'Ship' }))) return
    setBusy(o.id); setMsg(null)
    try {
      const res = await axios.post(`/api/purchase-orders/${o.id}/ship`)
      setMsg({ kind: 'success', text: `${o.location_name} · ${orderName(o)} shipped by ${res.data?.shipped_by || 'you'}.` })
    } catch (e) {
      setMsg({ kind: 'error', text: apiError(e, 'Not shipped.') })
    } finally { setBusy(null); load() }
  }

  if (error) return <div className="page"><div className="alert alert-error">{error}</div></div>
  if (!data) return <div className="spinner">Loading…</div>

  const { counts, picking, ready, to_accept, accepted, tomorrow_orders, own, older, undelivered } = data
  // Lists follow the dashboard's window: due today or tomorrow
  const due    = { date_field: 'delivery', date_from: data.today, date_to: data.tomorrow }
  const listOf = (status) => ordersUrl({ status, ...due })

  return (
    <div className="page cd-page">
      {confirmBox}
      <div className="page-header">
        <div>
          <h1 className="page-title">Commissary</h1>
          <p className="page-subtitle">{formatDate(data.today)} · orders due today and {shortDay(data.tomorrow)}</p>
        </div>
        <button className="btn btn-secondary" onClick={load}>↻ Refresh</button>
      </div>

      {msg && (
        <div className={`alert ${msg.kind === 'error' ? 'alert-error' : 'alert-success'} cd-msg`}>
          <span>{msg.text}</span>
          <button className="btn btn-ghost btn-sm" aria-label="Dismiss" onClick={() => setMsg(null)}>✕</button>
        </div>
      )}

      <section className="cd-tiles" aria-label="Orders by status">
        {TILES.map(t => (
          <Link key={t.key} className={`cd-tile tone-${t.tone}`}
            to={t.key === 'shipped_today' ? ordersUrl({ status: 'shipped' }) : listOf(t.status)}>
            <span className="cd-tile-label">{t.label}</span>
            <b className="cd-tile-n">{counts[t.key]}</b>
            <span className="cd-tile-sub">{t.sub}</span>
          </Link>
        ))}
      </section>

      <div className="cd-grid">
        <section className="card cd-card">
          <div className="cd-card-head"><h2>Picking now</h2><span>{data.picking_total} order{data.picking_total === 1 ? '' : 's'}</span></div>
          {picking.length === 0 && <p className="cd-empty">Nothing being picked.</p>}
          {picking.map(o => (
            <div key={o.id} className="cd-row cd-row-wrap">
              <b className="cd-store">{o.location_name} <Tag order={o} /></b>
              <div className="cd-bar" role="img" aria-label={`${o.done} of ${o.sections.length} sections complete`}>
                <div style={{ width: `${o.sections.length ? (o.done / o.sections.length) * 100 : 0}%` }} />
              </div>
              <span className="cd-muted">{o.done} of {o.sections.length} sections</span>
              <button className="btn btn-secondary cd-btn" onClick={() => navigate(`/orders/${o.id}/pick`)}>Open</button>
              <div className="cd-chips">
                {o.sections.map(s => (
                  <span key={s.name} className={`cd-chip chip-${s.state}`}>
                    {s.name} · {s.state === 'complete' ? `done, ${s.who}` : s.state === 'held' ? `${s.who} picking` : 'free'}
                  </span>
                ))}
              </div>
            </div>
          ))}
          <More shown={picking.length} total={data.picking_total} to={listOf('picking')} />
          {accepted.length > 0 && (
            <div className="cd-row cd-row-wrap cd-sub">
              <span className="cd-muted">Accepted, not started:</span>
              {accepted.map(o => (
                <button key={o.id} className="btn btn-ghost btn-sm" onClick={() => navigate(`/orders/${o.id}/pick`)}>
                  {o.location_name} · {orderName(o)}
                </button>
              ))}
              {data.accepted_total > accepted.length && (
                <Link className="cd-muted" to={listOf('accepted')}>+{data.accepted_total - accepted.length} more</Link>
              )}
            </div>
          )}
        </section>

        <section className="card cd-card">
          <div className="cd-card-head"><h2>Ready to go out</h2><span>{data.ready_total} picked</span></div>
          {ready.length === 0 && <p className="cd-empty">Nothing picked and waiting.</p>}
          {ready.map(o => (
            <div key={o.id} className="cd-row">
              <Link className="cd-store cd-grow" to={`/orders/${o.id}`}>{o.location_name} <Tag order={o} /></Link>
              <span className="cd-muted">{o.line_count} lines{o.short_count ? ` · ${o.short_count} short` : ''}</span>
              <button className="btn btn-primary cd-btn" disabled={busy === o.id} onClick={() => ship(o)}>
                {busy === o.id ? 'Shipping…' : shared ? 'Ship (PIN)' : 'Ship'}
              </button>
            </div>
          ))}
          <More shown={ready.length} total={data.ready_total} to={listOf('picked')} />
        </section>

        <section className="card cd-card">
          <div className="cd-card-head"><h2>Waiting to be accepted</h2><span>{data.to_accept_total} open</span></div>
          {to_accept.length === 0 && <p className="cd-empty">No orders waiting.</p>}
          {to_accept.map(o => (
            <div key={o.id} className="cd-row">
              <Link className="cd-store cd-grow" to={`/orders/${o.id}`}>{o.location_name} <Tag order={o} /></Link>
              <span className="cd-muted">{o.order_type === 'unscheduled' ? 'Needed' : 'ETA'} {shortDay(o.expected_date)} · {o.line_count} lines</span>
              <button className="btn btn-secondary cd-btn" disabled={busy === o.id} onClick={() => accept(o)}>
                {busy === o.id ? 'Accepting…' : 'Accept'}
              </button>
            </div>
          ))}
          <More shown={to_accept.length} total={data.to_accept_total} to={listOf('open')} />
        </section>

        <section className="card cd-card">
          <div className="cd-card-head">
            <h2>Coming in for tomorrow</h2>
            <Link to={ordersUrl({ date_field: 'delivery', date_from: data.tomorrow, date_to: data.tomorrow })}>All →</Link>
          </div>
          {tomorrow_orders.length === 0 ? (
            <p className="cd-empty">No orders for {shortDay(data.tomorrow)} yet.</p>
          ) : (
            <div className="cd-row cd-row-wrap">
              <b>{tomorrow_orders.length} store{tomorrow_orders.length === 1 ? '' : 's'}</b>
              <span className="cd-muted">
                {tomorrow_orders.slice(0, 6).map(t => t.location_name).join(', ')}
                {tomorrow_orders.length > 6 ? ` +${tomorrow_orders.length - 6}` : ''}
              </span>
            </div>
          )}
        </section>

        {own && (
          <section className="card cd-card">
            <div className="cd-card-head"><h2>Our own orders</h2><Link to="/count-sheets">Scheduled Order →</Link></div>
            {own.orders.length === 0 && own.transfers.length === 0 && <p className="cd-empty">Nothing on the way to us.</p>}
            {own.orders.map(o => (
              <div key={o.id} className="cd-row">
                <Link className="cd-store cd-grow" to={`/orders/${o.id}`}>{o.vendor_name}</Link>
                <span className="cd-muted">{orderStatusLabel(o.status)}{o.expected_date ? ` · ${shortDay(o.expected_date)}` : ''}</span>
                {o.status === 'shipped' && (
                  <button className="btn btn-secondary cd-btn" onClick={() => navigate(`/orders/${o.id}`)}>Receive</button>
                )}
              </div>
            ))}
            {own.orders_total > own.orders.length && (
              <Link className="cd-more" to="/orders/ours?dates=all">+{own.orders_total - own.orders.length} more →</Link>
            )}
            {own.transfers.map(t => (
              <div key={`t${t.id}`} className="cd-row">
                <Link className="cd-store cd-grow" to={`/transfers/${t.id}`}>Transfer from {t.from_name}</Link>
                <span className="cd-muted">sent {shortDay(t.transfer_date)}</span>
                <button className="btn btn-secondary cd-btn" onClick={() => navigate(`/transfers/${t.id}`)}>Receive</button>
              </div>
            ))}
          </section>
        )}
      </div>

      {older.count > 0 && (
        <Link className="cd-older"
          to={ordersUrl({ status: 'open,accepted,picking,picked', date_field: 'delivery', date_to: older.before })}>
          {older.count} older order{older.count === 1 ? '' : 's'} not shipped yet (due before today) →
        </Link>
      )}
      {undelivered?.count > 0 && (
        <Link className="cd-older"
          to={ordersUrl({ status: 'shipped', date_field: 'delivery', date_to: undelivered.before })}>
          {undelivered.count} shipped order{undelivered.count === 1 ? '' : 's'} never marked delivered (due before today) →
        </Link>
      )}
    </div>
  )
}
