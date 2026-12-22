import { useState, useEffect, useCallback, useRef } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import axios from 'axios'
import { useAuth } from '../../../core/auth/AuthContext.js'
import { NumericInput } from '../../../core/components/NumericInput.jsx'
import { formatDate, formatDateShort, toDateInputValue } from '../../../core/utils/dateUtils.js'
import { useDebounce } from '../../../core/hooks/useDebounce.js'
import { orderReasonLabel, orderStatusBadge, orderStatusLabel, PICK_STATUSES, orderName, vendorNote, orderKindLabel } from '../orderConstants.js'
import { useOperator } from '../../../core/operators/OperatorContext.jsx'
import '../../../core/styles/shared-ui.css'
import '../../../core/styles/order-and-print.css'
import './PurchaseOrderDetailPage.css'
import '../../catalog/pages/VendorItemsPage.css'   // uses classes defined in this stylesheet

const POLL_INTERVAL = 30000

const apiError = (e, fallback) => e?.response?.data?.error || fallback

// timestamptz -> value for <input type="datetime-local"> in the browser's time zone
const toLocalInput = (ts) => {
  if (!ts) return ''
  const d = new Date(ts)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}

// Admin: correct the order's dates and times (record keeping, demos). Only the
// times the order already has; Received once it is received. Delivered = when it
// arrived (what usage counts); Received = the store's sign-off. Each
// change is logged on the server (old -> new); who did each step is not changed.
const TIME_FIELDS = [
  ['order_date',    'Ordered',   'date'],
  ['expected_date', 'Delivery',  'date'],
  ['accepted_at',   'Accepted',  'time'],
  ['picked_at',     'Picked',    'time'],
  ['shipped_at',    'Shipped',   'time'],
  ['delivered_at',  'Delivered', 'time'],   // when it arrived (usage counts it)
  ['fulfilled_at',  'Received',  'time'],   // the store signed it in
]

function EditTimesPanel({ order, onClose, onSaved }) {
  const fields = TIME_FIELDS.filter(([f, , kind]) =>
    (kind === 'date' || order[f]) && (f !== 'fulfilled_at' || order.status === 'fulfilled'))
  const start = Object.fromEntries(fields.map(([f, , kind]) =>
    [f, kind === 'date' ? toDateInputValue(order[f]) || '' : toLocalInput(order[f])]))
  const [vals, setVals] = useState(start)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const changed = fields.filter(([f]) => vals[f] !== start[f])

  // Steps out of order (a step before the one it follows) get a warning, not a block
  const outOfOrder = () => {
    const seq = fields.filter(([, , k]) => k === 'time').map(([f, label]) => [label, vals[f]]).filter(([, v]) => v)
    const bad = []
    for (let i = 1; i < seq.length; i++) if (seq[i][1] < seq[i - 1][1]) bad.push(`${seq[i][0]} is before ${seq[i - 1][0]}`)
    const ordered = vals.order_date
    if (ordered && seq.length && seq[0][1].slice(0, 10) < ordered) bad.push(`${seq[0][0]} is before the Ordered date`)
    return bad
  }

  const save = async () => {
    const bad = outOfOrder()
    if (bad.length && !confirm(`These times are out of order:\n• ${bad.join('\n• ')}\n\nSave anyway?`)) return
    setSaving(true); setError(null)
    try {
      const body = Object.fromEntries(changed.map(([f, , kind]) =>
        [f, kind === 'date' ? (vals[f] || null) : new Date(vals[f]).toISOString()]))
      await axios.put(`/api/purchase-orders/${order.id}/times`, body)
      onSaved()
    } catch (e) {
      setError(apiError(e, 'Times not saved.'))
      setSaving(false)
    }
  }

  return (
    <div className="modal-overlay" onClick={() => !saving && onClose()}>
      <div className="modal po-times" role="dialog" aria-modal="true" aria-labelledby="po-times-title"
        onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2 className="modal-title" id="po-times-title">Edit times</h2>
            <p className="page-subtitle" style={{ margin: 0 }}>
              {orderName(order)} · #{order.id}. Changes are logged; who did each step stays the same.
            </p>
          </div>
          <button className="btn btn-ghost" aria-label="Close" onClick={onClose} disabled={saving}>✕</button>
        </div>
        <div className="modal-body">
          <div className="po-times-grid">
            {fields.map(([f, label, kind]) => (
              <label key={f} className={vals[f] !== start[f] ? 'is-changed' : ''}>
                <span>{label}</span>
                <input className="input" type={kind === 'date' ? 'date' : 'datetime-local'} value={vals[f]}
                  onChange={e => setVals(v => ({ ...v, [f]: e.target.value }))} />
              </label>
            ))}
          </div>
          {error && <div className="alert alert-error" style={{ marginTop: '0.75rem' }}>{error}</div>}
        </div>
        <div className="modal-footer">
          <button className="btn btn-ghost" onClick={onClose} disabled={saving}>Cancel</button>
          <button className="btn btn-primary" onClick={save} disabled={saving || !changed.length}>
            {saving ? 'Saving…' : changed.length ? `Save ${changed.length} change${changed.length === 1 ? '' : 's'}` : 'Save'}
          </button>
        </div>
      </div>
    </div>
  )
}

// Drop-off notes on a line (Dec 21): what the driver didn't drop off (missing / sent back) and the temperature taken
const BACK_REASONS = { damaged: 'Damaged', too_warm: 'Too warm', wrong_item: 'Wrong item', quality: 'Quality / expired' }
function DropBadges({ item }) {
  return <>
    {item.returned_quantity != null && Number(item.returned_quantity) > 0 && (
      <span className="order-short-badge" title={`${item.return_reason === 'missing' ? 'Not on the truck at drop-off' : 'Sent back on the truck at drop-off'}${item.received_note ? ' · ' + item.received_note : ''}`}>
        {item.return_reason === 'missing' ? `${Number(item.returned_quantity)} missing`
          : `sent back ${Number(item.returned_quantity)} · ${BACK_REASONS[item.return_reason] || item.return_reason}`}
      </span>
    )}
    {item.drop_temp_f != null && (
      <span className="order-edited-badge" title={`Temperature at drop-off${item.drop_temp_max_f != null ? ` (limit ${Number(item.drop_temp_max_f)}°F then)` : ''}`}>{Number(item.drop_temp_f)}°F</span>
    )}
  </>
}

export default function PurchaseOrderDetailPage() {
  const { id }   = useParams()
  const navigate = useNavigate()
  const { isAdmin, isManager, isComm, isCommGM, isCommUser, isStore, isGM } = useAuth()
  const [editTimes, setEditTimes] = useState(false)
  const { shared: operatorShared, openSignIn } = useOperator()

  const [order,   setOrder]   = useState(null)
  const [loading, setLoading] = useState(true)
  const [error,   setError]   = useState(null)
  const [saving,  setSaving]  = useState(false)
  const [saved,   setSaved]   = useState(false)

  // Per-item saving
  const [savingItems,   setSavingItems]   = useState(new Set())
  const [itemSaveError, setItemSaveError] = useState({})

  // Sections (commissary)
  const [collapsedSections, setCollapsedSections] = useState(new Set())

  // Receive mode (delivered / shipped / outside order on its delivery day)
  const [receiveNotes,   setReceiveNotes]   = useState({})  // item.id → note
  // Message from the last action (refused edit, fulfill warning)
  const [actionMsg,      setActionMsg]      = useState(null)   // { kind: 'error' | 'warning', text }

  // Regular PO editing
  const [editingItem, setEditingItem] = useState(null)
  const [editQty,     setEditQty]     = useState('')

  // Add item
  const [showAddItem,   setShowAddItem]   = useState(false)
  const [addSearch,     setAddSearch]     = useState('')
  const [addResults,    setAddResults]    = useState([])
  const [addingProduct, setAddingProduct] = useState(null)
  const [addQty,        setAddQty]        = useState('')
  const [addUnitId,     setAddUnitId]     = useState('')
  const [addUnits,      setAddUnits]      = useState([])
  const [addingSaving,  setAddingSaving]  = useState(false)
  const debouncedAddSearch = useDebounce(addSearch, 300)

  // Polling
  const pollRef    = useRef(null)
  const editingRef = useRef(new Set())

  // ── Fetch ──────────────────────────────────────────────────────────────────
  const fetchOrder = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    setError(null)
    try {
      const res = await axios.get(`/api/purchase-orders/${id}`)
      setOrder(prev => {
        if (!prev) return res.data
        const mergedItems = res.data.items?.map(remoteItem => {
          if (editingRef.current.has(remoteItem.id)) {
            const localItem = prev.items?.find(i => i.id === remoteItem.id)
            return localItem || remoteItem
          }
          return remoteItem
        })
        return { ...res.data, items: mergedItems }
      })
    } catch (e) {
      if (!silent) setError('Order not found.')
    } finally {
      if (!silent) setLoading(false)
    }
  }, [id])

  useEffect(() => { fetchOrder() }, [fetchOrder])

  // ── Polling ────────────────────────────────────────────────────────────────
  const startPolling = useCallback(() => {
    if (pollRef.current) clearInterval(pollRef.current)
    pollRef.current = setInterval(() => fetchOrder(true), POLL_INTERVAL)
  }, [fetchOrder])

  const stopPolling = useCallback(() => {
    if (pollRef.current) { clearInterval(pollRef.current); pollRef.current = null }
  }, [])

  useEffect(() => {
    startPolling()
    const onVisibility = () => {
      if (document.hidden) { stopPolling() }
      else { fetchOrder(true); startPolling() }
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => { stopPolling(); document.removeEventListener('visibilitychange', onVisibility) }
  }, [startPolling, stopPolling, fetchOrder])

  // ── Optimistic item update ─────────────────────────────────────────────────
  const updateItemLocally = (itemId, changes) => {
    setOrder(prev => ({
      ...prev,
      items: prev.items.map(item => item.id === itemId ? { ...item, ...changes } : item)
    }))
  }

  // ── Short toggle ───────────────────────────────────────────────────────────
  const handleToggleShort = async (item) => {
    const newShort = !item.is_short
    updateItemLocally(item.id, { is_short: newShort })
    setSavingItems(prev => new Set(prev).add(item.id))
    try {
      await axios.put(`/api/purchase-order-items/${item.id}`, { is_short: newShort })
    } catch (e) {
      updateItemLocally(item.id, { is_short: item.is_short })
      setItemSaveError(prev => ({ ...prev, [item.id]: 'Failed' }))
      setTimeout(() => setItemSaveError(prev => { const n = {...prev}; delete n[item.id]; return n }), 3000)
    } finally {
      setSavingItems(prev => { const n = new Set(prev); n.delete(item.id); return n })
    }
  }

  // ── Qty blur save ──────────────────────────────────────────────────────────
  const handleQtyBlur = async (item, newQty) => {
    const parsed = parseFloat(newQty)
    if (isNaN(parsed) || parsed === parseFloat(item.order_quantity)) {
      editingRef.current.delete(item.id)
      setEditingItem(null)
      return
    }
    updateItemLocally(item.id, { order_quantity: parsed, edited_by: 'you', edited_at: new Date().toISOString() })
    editingRef.current.delete(item.id)
    setEditingItem(null)
    setSavingItems(prev => new Set(prev).add(item.id))
    try {
      await axios.put(`/api/purchase-order-items/${item.id}`, { order_quantity: parsed })
    } catch (e) {
      updateItemLocally(item.id, { order_quantity: item.order_quantity })
      setActionMsg({ kind: 'error', text: `${item.product_name}: ${apiError(e, 'quantity not saved')}` })
    } finally {
      setSavingItems(prev => { const n = new Set(prev); n.delete(item.id); return n })
    }
  }

  // ── Receiving ──────────────────────────────────────────────────────────────
  // Every line counts as received in full unless changed. received_quantity:
  // null = all of it, 0 = nothing kept (returned), other = what arrived.
  const receiveError = async (e, fallback) => {
    if (e.response?.data?.code === 'store_staff_required') {
      setActionMsg({ kind: 'error', text: e.response.data.error })
      if (!e.signInShown) { try { await openSignIn() } catch { /* closed */ } }
      return
    }
    setActionMsg({ kind: 'error', text: apiError(e, fallback) })
  }

  const handleReceiveItem = async (item, qty, note) => {
    const sent = Number(item.order_quantity)
    const value = (qty === null || qty === '' || Number(qty) === sent) ? null : Number(qty)
    if (value !== null && (isNaN(value) || value < 0)) {
      setActionMsg({ kind: 'error', text: `${item.product_name}: enter the amount that arrived (0 or more)` })
      return
    }
    const before = { received_quantity: item.received_quantity, received_status: item.received_status,
                     received_note: item.received_note }
    const nextNote = note !== undefined ? note : (receiveNotes[item.id] ?? item.received_note ?? null)
    updateItemLocally(item.id, {
      received_quantity: value === 0 ? 0 : value,
      received_status:   value === 0 ? 'returned' : (value === null ? (order.status === 'fulfilled' ? 'received' : null) : 'received'),
      received_note:     nextNote || null,
    })
    setSavingItems(prev => new Set(prev).add(item.id))
    try {
      await axios.put(`/api/purchase-order-items/${item.id}/receive`, {
        received_quantity: value,
        received_note:     nextNote || null,
      })
    } catch (e) {
      updateItemLocally(item.id, before)
      await receiveError(e, `${item.product_name}: not saved`)
    } finally {
      setSavingItems(prev => { const n = new Set(prev); n.delete(item.id); return n })
    }
  }

  // ── Regular PO item save (non-commissary) ──────────────────────────────────
  const handleSaveItem = async (itemId) => {
    try {
      await axios.put(`/api/purchase-order-items/${itemId}`, { order_quantity: parseFloat(editQty) })
      setEditingItem(null)
      fetchOrder()
    } catch (e) { setActionMsg({ kind: 'error', text: apiError(e, 'Quantity not saved.') }) }
  }

  const handleDeleteItem = async (itemId) => {
    if (!confirm('Remove this item?')) return
    try {
      await axios.delete(`/api/purchase-order-items/${itemId}`)
      fetchOrder()
    } catch (e) { console.error('Failed to delete item', e) }
  }

  const handleDeleteOrder = async () => {
    if (!confirm('Delete this order permanently?')) return
    try {
      await axios.delete(`/api/purchase-orders/${id}`)
      navigate('/orders/history')
    } catch (e) { console.error('Failed to delete order', e) }
  }

  const handleStatusChange = async (newStatus) => {
    const messages = {
      accepted:  'Accept this order? Store will no longer be able to edit it.',
      shipped:   'Mark this order as shipped?',
      open:      'Reopen this order? Store will be able to edit it again.',
      cancelled: 'Cancel this order?',
    }
    // Shipping a commissary order is signed: whoever takes it out enters their PIN
    if (newStatus === 'shipped' && order.is_commissary && operatorShared) {
      try { await openSignIn() } catch { return }
    }
    if (!confirm(messages[newStatus] || `Mark as ${newStatus}?`)) return
    setSaving(true)
    try {
      if (newStatus === 'accepted') {
        await axios.post(`/api/purchase-orders/${id}/accept`)
      } else if (newStatus === 'shipped') {
        await axios.post(`/api/purchase-orders/${id}/ship`)
      } else {
        await axios.put(`/api/purchase-orders/${id}`, { status: newStatus })
      }
      setSaved(true)
      setTimeout(() => setSaved(false), 2000)
      fetchOrder()
    } catch (e) { setActionMsg({ kind: 'error', text: apiError(e, 'Status not changed.') }) }
    finally { setSaving(false) }
  }

  const toggleSection = (sectionId) => {
    setCollapsedSections(prev => {
      const next = new Set(prev)
      next.has(sectionId) ? next.delete(sectionId) : next.add(sectionId)
      return next
    })
  }

  // ── Product search for add item ────────────────────────────────────────────
  useEffect(() => {
    if (!debouncedAddSearch || debouncedAddSearch.length < 2) { setAddResults([]); return }
    axios.get('/api/products', { params: { search: debouncedAddSearch, per_page: 8 } })
      .then(res => setAddResults(res.data.products || []))
      .catch(() => setAddResults([]))
  }, [debouncedAddSearch])

  const handleSelectAddProduct = async (product) => {
    setAddingProduct(product)
    setAddSearch('')
    setAddResults([])
    setAddQty('')
    setAddUnitId('')
    try {
      const res = await axios.get(`/api/products/${product.id}`)
      const convUnits = res.data.unit_conversions?.map(u => ({ id: u.from_unit_id, name: u.from_unit })) || []
      const baseUnit  = { id: res.data.base_unit_id, name: res.data.base_unit }
      const seen = new Set()
      const units = [baseUnit, ...convUnits].filter(u => { if (seen.has(u.id)) return false; seen.add(u.id); return true })
      setAddUnits(units)
      setAddUnitId(String(units[0]?.id || ''))
    } catch (e) { setAddUnits([]) }
  }

  const handleAddItem = async () => {
    if (!addingProduct || !addQty) return
    setAddingSaving(true)
    try {
      await axios.post(`/api/purchase-orders/${id}/items`, {
        product_id:     addingProduct.id,
        order_quantity: parseFloat(addQty),
        unit_id:        addUnitId ? parseInt(addUnitId) : null,
      })
      setShowAddItem(false); setAddSearch(''); setAddResults([])
      setAddingProduct(null); setAddQty(''); setAddUnitId(''); setAddUnits([])
      fetchOrder()
    } catch (e) { console.error('Failed to add item', e) }
    finally { setAddingSaving(false) }
  }

  if (loading) return <div className="spinner">Loading order...</div>
  if (error)   return <div className="page"><div className="alert alert-error">{error}</div></div>
  if (!order)  return null

  const isOpen      = order.status === 'open'
  const isAccepted  = order.status === 'accepted'
  const isShipped   = order.status === 'shipped'
  const isDelivered = order.status === 'delivered'
  const isFulfilled = order.status === 'fulfilled'
  const canDelete   = isAdmin
  // Commissary orders from accepted to picked are picked on the pick screen
  const isPickPhase = order.is_commissary && PICK_STATUSES.includes(order.status)
  // Store/GM can edit when open, comm/comm_gm can edit a non-commissary order when
  // accepted (commissary ones are picked on the pick screen), admin always
  // Store-side actions (edit while open, receive, fulfill) belong to the store the
  // order is for. A commissary login with a store role is that store only for the
  // commissary's own orders (own_location comes from the server).
  const isStoreSide = !isAdmin && (isStore || isGM) && order.own_location
  const isEditable  = isAdmin
    || (isOpen && isStoreSide)
    || (isAccepted && (isComm || isCommGM) && !order.is_commissary)
  // Any commissary worker accepts commissary orders (Dec 21; signed by PIN); GM / admin any order
  const canAccept   = isOpen && (isAdmin || isCommGM || (isCommUser && order.is_commissary))
  const canPick     = isPickPhase && isCommUser
  const canShip     = order.is_commissary
    ? (isCommUser && (order.status === 'picked' || (isAdmin && isPickPhase)))
    : (isAccepted && (isCommGM || isAdmin))
  // Receiving (server decides when: order.receivable). Receive mode shows the
  // received amounts: commissary orders shipped / delivered, outside orders on their day.
  const receiveMode = isShipped || isDelivered || (!order.is_commissary && order.receivable)
  const canReceive  = !!order.receivable && (isAdmin || isStoreSide)
  // Lines are checked off / changed on the drop-off & receiving screen (/orders/:id/receive);
  // here they are shown only
  const canEditLines = false
  const canOpenReceiving = receiveMode && (isAdmin || isStoreSide)
  const onTheWay = isShipped && order.is_commissary
  // One way into the drop-off: the driver signs in here (PIN, "Commissary staff"),
  // then lands on the check-off screen. An admin's own login goes straight there.
  const startDropoff = async () => {
    setActionMsg(null)
    if (operatorShared) {
      let who
      try { who = await openSignIn() } catch { return }
      if (!who?.from_commissary) {
        setActionMsg({ kind: 'error', text: 'Drop-off is for the commissary driver: sign in with your name under "Commissary staff".' })
        return
      }
    }
    navigate(`/orders/${id}/receive`)
  }
  const fmtTime = (d) => d ? new Date(d).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : ''
  const fmtWhen = (d) => {
    if (!d) return ''
    const t = new Date(d)
    // midnight = "end of day"
    if (t.getHours() === 0 && t.getMinutes() === 0) return 'the end of the day'
    return fmtTime(d)
  }

  const shortCol = isEditable && !isOpen && !isFulfilled     // short toggle (admin while picking)
  const delCol   = canDelete && !isFulfilled
  const commCols = ['1fr', '80px', '80px', shortCol && '50px', delCol && '70px'].filter(Boolean).join(' ')
  const poCols = isEditable ? '1fr 120px 80px 80px 70px' : '1fr 120px 80px 80px'

  const formatDate2 = (d) => d ? new Date(d).toLocaleDateString('en-US', {
    weekday: 'long', year: 'numeric', month: 'long', day: 'numeric'
  }) : '—'

  // ── Item row renderer ──────────────────────────────────────────────────────
  const renderItemRow = (item, isComm) => {
    const isPicked   = !!item.picked_at
    const isSaving   = savingItems.has(item.id)
    const hasError   = itemSaveError[item.id]
    const isEditingQ = editingItem === item.id

    if (onTheWay) {
      // ── On its way: what's on the truck, nothing to change here ─────────────
      return (
        <div key={item.id} className="order-row" style={{ gridTemplateColumns: '1fr 90px 90px' }}>
          <div className="order-cell order-cell-name">
            <span className="order-product-name">{item.product_name}</span>
            {item.is_short && <span className="order-short-badge" title="The commissary sent less than asked">short</span>}
          </div>
          <div className="order-cell order-cell-qty" style={{ textAlign: 'right', fontWeight: 600 }}>{item.order_quantity}</div>
          <div className="order-cell order-cell-unit">{item.order_unit || '—'}</div>
        </div>
      )
    }

    if (receiveMode) {
      // ── Receive mode: every line is received in full unless changed ────────
      const sent     = Number(item.order_quantity)
      const returned = item.received_status === 'returned'
      const got      = returned ? 0 : (item.received_quantity != null ? Number(item.received_quantity) : sent)
      const changed  = returned || item.received_quantity != null
      return (
        <div key={item.id} className={`order-row receive-row ${changed ? 'is-changed' : ''} ${returned ? 'order-row-short' : ''}`}
          style={{ gridTemplateColumns: '1fr 70px 70px 96px 110px 1fr' }}>
          <div className="order-cell order-cell-name">
            <span className="order-product-name">{item.product_name}</span>
            {item.is_short && <span className="order-short-badge" title="The commissary sent less than asked">short</span>}
            <DropBadges item={item} />
            {isSaving && <span style={{ fontSize: '0.65rem', color: 'var(--text-muted)', marginLeft: '0.3rem' }}>saving…</span>}
          </div>
          <div className="order-cell order-cell-qty" style={{ textAlign: 'right' }} title="Sent">{item.order_quantity}</div>
          <div className="order-cell order-cell-unit">{item.order_unit || '—'}</div>
          <div className="order-cell">
            <NumericInput key={`${item.id}-${got}`} className="input receive-qty-input"
              defaultValue={got} disabled={!canEditLines} aria-label={`Received ${item.product_name}`}
              onBlur={e => { if (Number(e.target.value) !== got) handleReceiveItem(item, e.target.value === '' ? null : e.target.value) }}
              onKeyDown={e => e.key === 'Enter' && e.target.blur()} />
          </div>
          <div className="order-cell receive-state">
            {!changed && <span className="receive-ok">✓ All</span>}
            {changed && !returned && <span className="receive-short">Got {got}</span>}
            {returned && <span className="receive-none">None</span>}
            {canEditLines && (changed
              ? <button className="btn btn-ghost btn-sm" onClick={() => handleReceiveItem(item, null)} title="Back to: all of it arrived">Undo</button>
              : <button className="btn btn-ghost btn-sm" onClick={() => handleReceiveItem(item, 0)} title="Nothing kept (returned / not delivered)">None</button>)}
          </div>
          <div className="order-cell">
            {(canEditLines || item.received_note) && (
              <input className="input" style={{ fontSize: '0.7rem', padding: '0.2rem 0.4rem' }}
                placeholder="Note..." disabled={!canEditLines}
                value={receiveNotes[item.id] ?? item.received_note ?? ''}
                onChange={e => setReceiveNotes(prev => ({ ...prev, [item.id]: e.target.value }))}
                onBlur={e => {
                  if ((e.target.value || null) !== (item.received_note || null))
                    handleReceiveItem(item, item.received_status === 'returned' ? 0 : item.received_quantity, e.target.value)
                }} />
            )}
          </div>
        </div>
      )
    }

    return (
      <div key={item.id}
        className={`order-row ${item.is_short ? 'order-row-short' : ''}`}
        style={{ gridTemplateColumns: isComm ? commCols : poCols }}>

        <div className="order-cell order-cell-name">
          <span className="order-product-name">{item.product_name}</span>
          {item.is_short && <span className="order-short-badge">short</span>}
          {isComm && isPicked && !isShipped && (
            <span className="order-picked-badge"
              title={`Picked by ${item.picked_by || '?'}${item.picked_at ? ' · ' + new Date(item.picked_at).toLocaleString() : ''}`}>
              ✓ {item.picked_by}
            </span>
          )}
          <DropBadges item={item} />
          {isFulfilled && item.received_status === 'returned' && (
            <span className="order-short-badge" title={item.received_note || 'Returned: counted as 0 received'}>returned</span>
          )}
          {isFulfilled && item.received_status === 'received' && item.received_quantity != null && (
            <span className="order-short-badge" title={`${item.received_note ? item.received_note + ' · ' : ''}by ${item.received_by || '?'}`}>
              got {Number(item.received_quantity)}
            </span>
          )}
          {item.edited_by && !item.is_short && (
            <span className="order-edited-badge"
              title={`Edited by ${item.edited_by}${item.edited_at ? ' · ' + new Date(item.edited_at).toLocaleString() : ''}`}>
              edited
            </span>
          )}
          {isSaving && <span style={{ fontSize: '0.65rem', color: 'var(--text-muted)', marginLeft: '0.3rem' }}>saving…</span>}
          {hasError && <span style={{ fontSize: '0.65rem', color: 'var(--error)', marginLeft: '0.3rem' }}>⚠ {hasError}</span>}
        </div>

        {!isComm && <div className="order-cell order-cell-code mono">{item.vendor_code || '—'}</div>}

        <div className="order-cell order-cell-qty">
          {isComm && isEditable && !isFulfilled ? (
            <NumericInput className="input order-qty-input"
              defaultValue={item.order_quantity}
              onFocus={() => { editingRef.current.add(item.id); setEditingItem(item.id) }}
              onBlur={e => handleQtyBlur(item, e.target.value)}
              onKeyDown={e => e.key === 'Enter' && e.target.blur()}
              style={{ opacity: item.is_short ? 0.5 : 1 }} />
          ) : isEditingQ ? (
            <NumericInput className="input order-qty-input" value={editQty} autoFocus
              onChange={e => setEditQty(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter')  handleSaveItem(item.id)
                if (e.key === 'Escape') setEditingItem(null)
              }} />
          ) : (
            <div style={{ textAlign: 'right' }}>
              <span className="order-qty"
                style={{ cursor: isEditable && !isComm ? 'pointer' : 'default' }}
                onClick={() => { if (!isEditable || isComm) return; setEditingItem(item.id); setEditQty(item.order_quantity) }}>
                {item.order_quantity}
              </span>
              {item.original_quantity != null &&
               parseFloat(item.original_quantity) !== parseFloat(item.order_quantity) && (
                <span className="order-original-qty">was {item.original_quantity}</span>
              )}
            </div>
          )}
        </div>

        <div className="order-cell order-cell-unit">{item.order_unit || '—'}</div>

        {/* Short toggle — admin while the order is being picked */}
        {isComm && shortCol && (
          <div className="order-cell order-cell-short no-print">
            <button className={`short-btn ${item.is_short ? 'short-btn-active' : ''}`}
              title={item.is_short ? 'Clear short' : 'Mark short'}
              disabled={isSaving}
              onClick={() => handleToggleShort(item)}>
              {item.is_short ? '⚠' : '○'}
            </button>
          </div>
        )}

        {/* Edit/delete — non-commissary */}
        {isEditable && !isComm && (
          <div className="order-cell order-cell-actions no-print">
            {isEditingQ ? (
              <>
                <button className="btn btn-primary btn-sm" onClick={() => handleSaveItem(item.id)}>✓</button>
                <button className="btn btn-ghost btn-sm" onClick={() => setEditingItem(null)}>✕</button>
              </>
            ) : canDelete ? (
              <button className="btn btn-ghost btn-sm" style={{ color: 'var(--error)' }}
                onClick={() => handleDeleteItem(item.id)}>✕</button>
            ) : null}
          </div>
        )}

        {/* Admin delete on commissary — not on fulfilled */}
        {isComm && canDelete && !isFulfilled && (
          <div className="order-cell order-cell-actions no-print">
            <button className="btn btn-ghost btn-sm" style={{ color: 'var(--error)' }}
              onClick={() => handleDeleteItem(item.id)}>✕</button>
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="page order-detail-page">

      {/* Header */}
      <div className="page-header no-print">
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
          <button className="btn btn-ghost"
            onClick={() => (window.history.state?.idx > 0 ? navigate(-1) : navigate('/orders/history'))}>← Back</button>
          <div>
            {/* The order name is the title (order_names.py): name / store · delivery · # · items [· vendor] / note */}
            <h1 className="page-title po-title">{orderName(order)}</h1>
            <p className="page-subtitle">
              {[
                order.location_name,
                `${order.order_type === 'unscheduled' ? 'Needed by' : 'Delivery'} ${formatDateShort(order.expected_date || order.due_day || order.order_date).replace(`, ${new Date().getFullYear()}`, '')}`,
                `#${order.id}`,
                `${(order.items || []).length} ${(order.items || []).length === 1 ? 'item' : 'items'}`,
                vendorNote(order),
              ].filter(Boolean).join(' · ')}
            </p>
            {order.reference && <p className="po-title-ref">{order.reference}</p>}
          </div>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
          {saved && <span className="save-confirm">Saved ✓</span>}
          <span className={`badge ${orderStatusBadge(order.status)}`}>
            {orderStatusLabel(order.status)}
          </span>
          <span className={`badge ${order.is_commissary ? 'badge-warning' : 'badge-info'}`}>
            {orderKindLabel(order)}
          </span>
          {order.order_type === 'unscheduled' && (
            <span className="badge badge-neutral" title="Placed by hand, not from an order sheet">
              Unscheduled · {orderReasonLabel(order.reason)}
            </span>
          )}
          <button className="btn btn-secondary print-btn" onClick={() => window.open(`/api/purchase-orders/${id}/pdf`, '_blank')}>
            Print PDF
          </button>
          <button className="btn btn-secondary print-btn" onClick={() => window.print()}>Print</button>

          {/* The store can change or cancel an unscheduled order until it is accepted */}
          {order.order_type === 'unscheduled' && isOpen && (isAdmin || isStoreSide) && (
            <button className="btn btn-secondary" title="Change amounts or cancel, until it is accepted"
              onClick={() => navigate(`/orders/${id}/change`)}>Change / cancel</button>
          )}

          {/* Status transitions */}
          {canAccept && (
            <button className="btn btn-primary" disabled={saving}
              onClick={() => handleStatusChange('accepted')}>Accept Order</button>
          )}
          {canPick && (
            <button className="btn btn-primary" onClick={() => navigate(`/orders/${id}/pick`)}>
              {order.status === 'picked' ? 'Pick screen' : 'Pick'}
            </button>
          )}
          {canShip && (
            <button className={`btn ${order.status === 'picked' || !order.is_commissary ? 'btn-primary' : 'btn-secondary'}`}
              disabled={saving}
              title={order.is_commissary && order.status !== 'picked' ? 'Admin: ship before picking is finished' : undefined}
              onClick={() => handleStatusChange('shipped')}>
              {order.is_commissary && operatorShared ? 'Ship (enter PIN)' : 'Mark Shipped'}
            </button>
          )}
          {canOpenReceiving && !onTheWay && (
            <button className="btn btn-primary" onClick={() => navigate(`/orders/${id}/receive`)}>Receive →</button>
          )}
          {!isOpen && isAdmin && (
            <button className="btn btn-secondary" disabled={saving}
              onClick={() => handleStatusChange('open')}>Reopen</button>
          )}
          {canDelete && (
            <button className="btn btn-ghost" style={{ color: 'var(--error)' }}
              onClick={handleDeleteOrder}>Delete</button>
          )}
        </div>
      </div>

      {actionMsg && (
        <div className={`alert ${actionMsg.kind === 'error' ? 'alert-error' : 'alert-warning'} no-print`}
          style={{ marginBottom: '1rem', display: 'flex', justifyContent: 'space-between', gap: '1rem' }}>
          <span>{actionMsg.text}</span>
          <button className="btn btn-ghost btn-sm" onClick={() => setActionMsg(null)}>✕</button>
        </div>
      )}

      {/* On its way: one clear card with the one way into the drop-off */}
      {onTheWay && (
        <div className="ship-card no-print">
          <svg className="ship-card-icon" width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M3 7h11v9H3z" /><path d="M14 10h4l3 3v3h-7z" /><circle cx="7" cy="17.5" r="1.6" /><circle cx="17" cy="17.5" r="1.6" />
          </svg>
          <div className="ship-card-body">
            <h2 className="ship-card-title">On its way to {order.location_name}</h2>
            <p className="ship-card-sub">
              Shipped {order.shipped_at ? new Date(order.shipped_at).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' }) : ''}
              {order.shipped_by ? ` by ${order.shipped_by.split('@')[0]}` : ''}
              {' · '}{order.items?.filter(i => Number(i.order_quantity) > 0).length || 0} lines on the truck
            </p>
            <ol className="ship-card-steps">
              <li>Driver taps <b>Start drop-off</b> and signs in with their PIN</li>
              <li>Checks off each line (less with − / +)</li>
              <li>Taps <b>Delivered</b>; then the store checks it and receives it</li>
            </ol>
          </div>
          {canOpenReceiving && (
            <div className="ship-card-actions">
              <button className="ship-card-go" onClick={startDropoff}>Start drop-off (driver)</button>
              <button className="ship-card-link" onClick={() => navigate(`/orders/${id}/receive`)}>
                Driver already left without tapping Delivered?
              </button>
            </div>
          )}
        </div>
      )}

      {/* Receiving status */}
      {(isDelivered || (order.receivable && !order.is_commissary) || (isFulfilled && order.auto_received)) && (
        <div className={`receive-banner no-print ${isDelivered || order.receivable ? 'is-active' : ''}`}>
          {isDelivered && (
            <span><strong>Delivered</strong>{order.delivered_by ? ` by ${order.delivered_by}` : ''} at {fmtTime(order.delivered_at)}.
              {' '}Everything counts as received unless you change it. Changes until <strong>{fmtWhen(order.receive_by)}</strong>,
              then it's received automatically.</span>
          )}
          {!order.is_commissary && order.receivable && (
            <span><strong>Delivery day.</strong> Everything counts as received unless you change it.
              It's received automatically at the end of the day.</span>
          )}
          {isFulfilled && order.auto_received && (
            <span>Received automatically{order.fulfilled_at ? ` at ${fmtWhen(order.fulfilled_at)}` : ''}.
              Lines nobody changed counted as received in full.</span>
          )}
        </div>
      )}

      {/* Order meta */}
      <div className="card" style={{ marginBottom: '1rem', padding: '0.6rem 1rem' }}>
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', alignItems: 'center', fontSize: '0.78rem' }}>

          <div style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
            <span style={{ color: 'var(--text-muted)', fontWeight: 600, fontSize: '0.65rem', textTransform: 'uppercase' }}>
              {order.order_type === 'unscheduled' ? 'Needed by' : 'ETA'}
            </span>
            {isManager && (isOpen || isAccepted) ? (
              <input className="input" type="date" style={{ width: '140px', padding: '0.2rem 0.4rem', fontSize: '0.75rem' }}
                defaultValue={toDateInputValue(order.expected_date)}
                onBlur={async e => {
                  const current = toDateInputValue(order.expected_date)
                  if (e.target.value !== current) {
                    await axios.put(`/api/purchase-orders/${id}`, { expected_date: e.target.value || null })
                    fetchOrder()
                  }
                }} />
            ) : (
              <span>{order.expected_date ? formatDate(order.expected_date) : '—'}</span>
            )}
          </div>


          {order.accepted_at && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
              <span style={{ color: 'var(--text-muted)', fontWeight: 600, fontSize: '0.65rem', textTransform: 'uppercase' }}>Accepted</span>
              <span>{new Date(order.accepted_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}</span>
              {order.accepted_by && <span style={{ color: 'var(--text-muted)', fontSize: '0.7rem' }}>by {order.accepted_by}</span>}
            </div>
          )}

          {order.shipped_at && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
              <span style={{ color: 'var(--text-muted)', fontWeight: 600, fontSize: '0.65rem', textTransform: 'uppercase' }}>Shipped</span>
              <span>{new Date(order.shipped_at).toLocaleDateString()}</span>
              <span style={{ color: 'var(--text-muted)', fontSize: '0.7rem' }}>by {order.shipped_by?.split('@')[0]}</span>
            </div>
          )}

          {order.delivered_at && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
              <span style={{ color: 'var(--text-muted)', fontWeight: 600, fontSize: '0.65rem', textTransform: 'uppercase' }}>Delivered</span>
              <span>{new Date(order.delivered_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}</span>
              {/* Delivered = when it arrived (usage counts it). A driver name only when one signed the drop-off */}
              {order.delivered_by
                ? <span style={{ color: 'var(--text-muted)', fontSize: '0.7rem' }}>by {order.delivered_by}</span>
                : order.is_commissary && <span style={{ color: 'var(--text-muted)', fontSize: '0.7rem' }}>no drop-off signed</span>}
            </div>
          )}

          {order.fulfilled_at && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
              <span style={{ color: 'var(--text-muted)', fontWeight: 600, fontSize: '0.65rem', textTransform: 'uppercase' }}>Received</span>
              <span>{new Date(order.fulfilled_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}</span>
              <span style={{ color: 'var(--text-muted)', fontSize: '0.7rem' }}>by {order.fulfilled_by?.split('@')[0]}</span>
            </div>
          )}

          {order.notes && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
              <span style={{ color: 'var(--text-muted)', fontWeight: 600, fontSize: '0.65rem', textTransform: 'uppercase' }}>Note</span>
              <span style={{ color: 'var(--text-secondary)' }}>{order.notes}</span>
            </div>
          )}


          {isAdmin && !editTimes && (
            <button className="btn btn-ghost btn-sm po-times-open" onClick={() => setEditTimes(true)}
              title="Correct this order's dates and times">Edit times</button>
          )}
        </div>
        {isAdmin && editTimes && (
          <EditTimesPanel order={order} onClose={() => setEditTimes(false)}
            onSaved={() => { setEditTimes(false); fetchOrder() }} />
        )}
      </div>

      {/* Line items */}
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">{order.items?.length || 0} items</h2>
          <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
            {order.is_commissary && !receiveMode && !isFulfilled && (
              <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>
                Auto-saves · syncs every 30s
              </span>
            )}
            {onTheWay && (
              <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>What's on the truck</span>
            )}
            {receiveMode && !onTheWay && (
              <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>
                Sent · Received: change only what's wrong
              </span>
            )}
            {isOpen && isManager && !receiveMode && (
              <button className="btn btn-secondary btn-sm"
                onClick={() => setShowAddItem(s => !s)}>
                {showAddItem ? 'Cancel' : '+ Add Item'}
              </button>
            )}
          </div>
        </div>

        {/* Add item search */}
        {showAddItem && (
          <div style={{ padding: '0.75rem 1.25rem', borderBottom: '1px solid var(--border)' }}>
            {!addingProduct ? (
              <div>
                <input className="input" placeholder="Search products..." value={addSearch} autoFocus
                  onChange={e => setAddSearch(e.target.value)} />
                {addResults.length > 0 && (
                  <div className="product-search-results" style={{ marginTop: '0.5rem' }}>
                    {addResults.map(p => (
                      <button key={p.id} className="product-search-result"
                        onClick={() => handleSelectAddProduct(p)}>
                        <span>{p.name}</span>
                        <span className="result-meta">{p.category_name} · {p.base_unit}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
                <span style={{ fontWeight: 500, fontSize: '0.85rem' }}>{addingProduct.name}</span>
                <NumericInput className="input" placeholder="Qty" value={addQty} autoFocus
                  style={{ width: '80px' }}
                  onChange={e => setAddQty(e.target.value)}
                  onKeyDown={e => e.key === 'Enter' && handleAddItem()} />
                {addUnits.length > 0 && (
                  <select className="input" style={{ width: '120px' }}
                    value={addUnitId} onChange={e => setAddUnitId(e.target.value)}>
                    {addUnits.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
                  </select>
                )}
                <button className="btn btn-primary btn-sm" onClick={handleAddItem} disabled={addingSaving || !addQty}>
                  {addingSaving ? 'Adding...' : 'Add'}
                </button>
                <button className="btn btn-ghost btn-sm"
                  onClick={() => { setAddingProduct(null); setAddQty(''); setAddUnitId(''); setAddUnits([]) }}>
                  ← Back
                </button>
              </div>
            )}
          </div>
        )}

        {/* Receive mode header */}
        {onTheWay && (
          <div className="order-row order-row-header" style={{ gridTemplateColumns: '1fr 90px 90px' }}>
            <div className="order-cell">Product</div>
            <div className="order-cell order-cell-qty" style={{ textAlign: 'right' }}>Sent</div>
            <div className="order-cell order-cell-unit">Unit</div>
          </div>
        )}
        {receiveMode && !onTheWay && (
          <div className="order-row order-row-header"
            style={{ gridTemplateColumns: '1fr 70px 70px 96px 110px 1fr' }}>
            <div className="order-cell">Product</div>
            <div className="order-cell order-cell-qty" style={{ textAlign: 'right' }}>Sent</div>
            <div className="order-cell order-cell-unit">Unit</div>
            <div className="order-cell">Received</div>
            <div className="order-cell" />
            <div className="order-cell">Note</div>
          </div>
        )}

        {/* Commissary sections */}
        {/* Shown in the picker's sections, also while on its way */}
        {order.is_commissary && order.sections?.length > 0 && (!receiveMode || onTheWay) ? (
          <>
            {!onTheWay && <div className="order-row order-row-header" style={{ gridTemplateColumns: commCols }}>
              <div className="order-cell">Product</div>
              <div className="order-cell order-cell-qty">Qty</div>
              <div className="order-cell order-cell-unit">Unit</div>
              {shortCol && <div className="order-cell no-print" />}
              {delCol && <div className="order-cell no-print" />}
            </div>}
            {order.sections.map(section => {
              // On its way: only what is on the truck (lines sent 0 are left out)
              const sectionItems = order.items?.filter(i => i.comm_section_id === section.id
                && (!onTheWay || Number(i.order_quantity ?? 0) > 0)) || []
              if (!sectionItems.length) return null
              const isCollapsed  = collapsedSections.has(section.id)
              // Count like the pick screen: lines the store asked for, or with an
              // amount on the order (asked-0 lines with nothing on them aren't picked)
              const onList       = sectionItems.filter(i =>
                Number(i.original_quantity ?? i.order_quantity ?? 0) > 0 || Number(i.order_quantity ?? 0) > 0)
              const pickedCount  = onList.filter(i => i.picked_at).length
              return (
                <div key={section.id}>
                  <div className="order-section-header"
                    style={{ cursor: 'pointer', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}
                    onClick={() => toggleSection(section.id)}>
                    <span>{section.name}</span>
                    <span style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.65rem', opacity: 0.8 }}>
                      {section.completed_by && !isShipped && <span>complete · {section.completed_by}</span>}
                      {!section.completed_by && section.held && <span>{section.claimed_by} is picking</span>}
                      {onTheWay
                        ? <span>{sectionItems.length} line{sectionItems.length === 1 ? '' : 's'}</span>
                        : pickedCount > 0 && <span>{pickedCount}/{onList.length} ✓</span>}
                      <span>{isCollapsed ? '▶' : '▼'}</span>
                    </span>
                  </div>
                  {!isCollapsed && sectionItems.map(item => renderItemRow(item, true))}
                </div>
              )
            })}
          </>
        ) : (
          <>
            {!receiveMode && (
              <div className="order-row order-row-header" style={{ gridTemplateColumns: order.is_commissary ? commCols : poCols }}>
                <div className="order-cell">Product</div>
                {!order.is_commissary && <div className="order-cell order-cell-code">Vendor Code</div>}
                <div className="order-cell order-cell-qty">Qty</div>
                <div className="order-cell order-cell-unit">Unit</div>
                {order.is_commissary ? <>
                  {shortCol && <div className="order-cell no-print" />}
                  {delCol && <div className="order-cell no-print" />}
                </> : isEditable && <div className="order-cell no-print" />}
              </div>
            )}
            {order.items?.length === 0 ? (
              <div style={{ padding: '2rem', textAlign: 'center', color: 'var(--text-muted)' }}>
                No items on this order.
              </div>
            ) : order.items?.map(item => renderItemRow(item, order.is_commissary))}
          </>
        )}
      </div>
    </div>
  )
}
