// =============================================================================
// features/purchase_orders/pages/UnscheduledOrderNewPage.jsx
//   URL: /orders/new            place an unscheduled order
//        /orders/:id/change     change it (until the vendor accepts it)
// =============================================================================
// Mostly catering. The store picks an ORDER LIST (a template switched on for it
// as Additional on the template's Locations panel): its sections and items are
// listed in ONE scrolling list, the section names pinned as you scroll, with a
// "Jump to" rail (landscape) or section buttons (upright). Amounts start blank.
// Items not on the list: search, limited to the store's own order sheets; they
// go in an "Added" section at the end.
// Each item goes to the vendor the store uses for it (same as a count sheet), so
// one placement can make several orders: the bottom bar shows the split.
// PIN on a shared login (the sign-in box opens on its own when needed).
// Design: claude.ai/artifact/J2wqh3jGK69vH9iUtPxCo8 (Dec 17).
// =============================================================================
import { useState, useEffect, useMemo, useRef, useCallback } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import axios from 'axios'
import { useAuth } from '../../../core/auth/AuthContext.js'
import { NumericInput } from '../../../core/components/NumericInput.jsx'
import { useDebounce } from '../../../core/hooks/useDebounce.js'
import { ORDER_REASONS } from '../orderConstants.js'
import '../../../core/styles/shared-ui.css'
import './UnscheduledOrderNewPage.css'

const ADDED = 'added'

const todayLocal = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
const num = (v) => { const n = parseFloat(v); return Number.isFinite(n) ? n : 0 }
const fmt = (n) => (Math.round(n * 100) / 100).toString()

export default function UnscheduledOrderNewPage() {
  const navigate    = useNavigate()
  const { id: editId } = useParams()
  const editing     = !!editId
  const { isAdmin } = useAuth()

  const [locations,  setLocations]  = useState([])
  const [locationId, setLocationId] = useState('')
  const [lists,      setLists]      = useState([])
  const [listId,     setListId]     = useState('')
  const [list,       setList]       = useState(null)          // {sections, skipped}
  const [loadingList, setLoadingList] = useState(false)
  const [reason,     setReason]     = useState('catering')
  const [neededBy,   setNeededBy]   = useState('')
  const [reference,  setReference]  = useState('')
  const [notes,      setNotes]      = useState('')
  const [amounts,    setAmounts]    = useState({})            // product_id -> {quantity, unit_id}
  const [added,      setAdded]      = useState([])            // items added by search
  const [order,      setOrder]      = useState(null)          // editing: the order
  const [saving,     setSaving]     = useState(false)
  const [error,      setError]      = useState(null)
  const [active,     setActive]     = useState(null)          // section in view
  const [search,     setSearch]     = useState('')
  const [results,    setResults]    = useState([])
  const debounced = useDebounce(search, 300)
  const headRefs = useRef({})

  const forLoc = isAdmin ? locationId : undefined
  const vendorOnly = editing ? order?.vendor_id : undefined

  // ── Load ────────────────────────────────────────────────────────────────
  useEffect(() => {
    if (isAdmin) axios.get('/api/locations').then(r => setLocations(r.data)).catch(() => {})
  }, [isAdmin])

  // Editing: the order first (it decides the store, list and vendor)
  useEffect(() => {
    if (!editing) return
    axios.get(`/api/unscheduled-orders/${editId}`).then(r => {
      const o = r.data
      setOrder(o)
      setLocationId(o.location_id)
      setListId(o.sheet_template_id ? String(o.sheet_template_id) : '')
      setReason(o.reason || 'other')
      setNeededBy(o.expected_date || '')
      setReference(o.reference || '')
      setNotes(o.notes || '')
      setAmounts(Object.fromEntries(o.lines.map(l => [l.product_id, { quantity: fmt(l.quantity), unit_id: l.unit_id }])))
    }).catch(e => setError(e.response?.data?.error || 'Could not load the order.'))
  }, [editing, editId])

  // The store's lists
  useEffect(() => {
    if (editing || (isAdmin && !locationId)) { if (!editing) setLists([]); return }
    axios.get('/api/unscheduled-orders/lists', { params: { location_id: forLoc } })
      .then(r => {
        setLists(r.data)
        setListId(prev => prev || (r.data.length ? String(r.data[0].id) : ''))
      })
      .catch(() => setError('Could not load the order lists.'))
  }, [editing, isAdmin, locationId, forLoc])

  // The chosen list's sections and items
  useEffect(() => {
    if (!listId || (isAdmin && !locationId) || (editing && !order)) { setList(null); return }
    let gone = false
    setLoadingList(true)
    axios.get(`/api/unscheduled-orders/lists/${listId}`, { params: { location_id: forLoc, vendor_id: vendorOnly } })
      .then(r => { if (!gone) setList(r.data) })
      .catch(e => { if (!gone) { setList(null); setError(e.response?.data?.error || 'Could not load the list.') } })
      .finally(() => { if (!gone) setLoadingList(false) })
    return () => { gone = true }
  }, [listId, isAdmin, locationId, forLoc, vendorOnly, editing, order])

  // Editing: lines not on the list go to Added
  useEffect(() => {
    if (!editing || !order || (order.sheet_template_id && !list)) return
    const onList = new Set((list?.sections || []).flatMap(s => s.items.map(i => i.product_id)))
    setAdded((order.line_items || []).filter(i => !onList.has(i.product_id)))
  }, [editing, order, list])

  // Search
  useEffect(() => {
    if (!debounced || debounced.trim().length < 2) { setResults([]); return }
    let gone = false
    axios.get('/api/unscheduled-orders/products', { params: { search: debounced.trim(), location_id: forLoc, vendor_id: vendorOnly } })
      .then(r => { if (!gone) setResults(r.data) })
      .catch(() => { if (!gone) setResults([]) })
    return () => { gone = true }
  }, [debounced, forLoc, vendorOnly])

  // ── Derived ─────────────────────────────────────────────────────────────
  const sections = useMemo(() => {
    const out = (list?.sections || []).map(s => ({ key: `s${s.id}`, name: s.name, items: s.items }))
    const onList = new Set(out.flatMap(s => s.items.map(i => i.product_id)))
    const extra = added.filter(i => !onList.has(i.product_id))
    if (extra.length) out.push({ key: ADDED, name: 'Added', items: extra })
    return out
  }, [list, added])

  const allItems = useMemo(() => sections.flatMap(s => s.items), [sections])
  const filled = (pid) => num(amounts[pid]?.quantity) > 0

  const split = useMemo(() => {
    const by = new Map()
    allItems.forEach(i => { if (filled(i.product_id)) by.set(i.vendor_name, (by.get(i.vendor_name) || 0) + 1) })
    return [...by.entries()].map(([name, count]) => ({ name, count }))
  }, [allItems, amounts]) // eslint-disable-line react-hooks/exhaustive-deps

  const lineCount = split.reduce((a, v) => a + v.count, 0)

  // ── Section in view (for the rail): the last section whose top has scrolled
  // up to the pinned header line. Listens on any scroll (the app scrolls in its
  // main area, not the window).
  const jumping = useRef(0)
  useEffect(() => {
    const keys = sections.map(s => s.key)
    if (!keys.length) { setActive(null); return }
    const onScroll = () => {
      if (Date.now() < jumping.current) return            // a jump is animating
      let cur = keys[0]
      for (const k of keys) {
        const el = headRefs.current[k]?.parentElement
        if (el && el.getBoundingClientRect().top <= 150) cur = k
      }
      setActive(cur)
    }
    onScroll()
    document.addEventListener('scroll', onScroll, true)
    return () => document.removeEventListener('scroll', onScroll, true)
  }, [sections])

  const jump = (key) => {
    setActive(key)
    jumping.current = Date.now() + 800
    headRefs.current[key]?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  // ── Edits ───────────────────────────────────────────────────────────────
  const setAmount = (item, quantity) => setAmounts(prev => ({
    ...prev, [item.product_id]: { unit_id: prev[item.product_id]?.unit_id || item.default_unit_id, quantity },
  }))
  const step = (item, d) => {
    const v = Math.max(0, num(amounts[item.product_id]?.quantity) + d)
    setAmount(item, v > 0 ? fmt(v) : '')
  }
  const setUnit = (item, unit_id) => setAmounts(prev => ({
    ...prev, [item.product_id]: { quantity: prev[item.product_id]?.quantity || '', unit_id },
  }))

  const addItem = (p) => {
    setSearch(''); setResults([])
    const where = sections.find(s => s.items.some(i => i.product_id === p.product_id))
    if (!where) setAdded(prev => [...prev, p])
    setTimeout(() => jump(where ? where.key : ADDED), 50)
  }

  const changeList = (next) => {
    if (lineCount && !confirm('Switching lists clears the amounts you entered. Continue?')) return
    setAmounts({}); setAdded([]); setListId(next)
  }
  const changeLocation = (next) => {
    if (lineCount && !confirm('Changing the store clears this order. Continue?')) return
    setAmounts({}); setAdded([]); setListId(''); setList(null); setLocationId(next)
  }

  // ── Save ────────────────────────────────────────────────────────────────
  const payloadItems = allItems.filter(i => filled(i.product_id)).map(i => ({
    product_id: i.product_id,
    quantity:   num(amounts[i.product_id].quantity),
    unit_id:    amounts[i.product_id].unit_id || i.default_unit_id,
  }))
  const missing = [
    isAdmin && !editing && !locationId && 'a store',
    !neededBy && 'the date it is needed',
    !lineCount && 'at least one amount',
  ].filter(Boolean)
  const locked = editing && order && !order.editable
  const canSave = !missing.length && !saving && !locked

  const backTo = () => (editing ? navigate(`/orders/${editId}`) : navigate(-1))

  const handleSave = async () => {
    setError(null)
    setSaving(true)
    const body = { reason, expected_date: neededBy, reference, notes, items: payloadItems }
    try {
      if (editing) {
        await axios.put(`/api/unscheduled-orders/${editId}`, body)
        navigate(`/orders/${editId}`)
      } else {
        const res = await axios.post('/api/unscheduled-orders', {
          ...body, location_id: forLoc, template_id: listId ? parseInt(listId) : null,
        })
        const ids = res.data.ids || []
        navigate(ids.length === 1 ? `/orders/${ids[0]}` : `/orders/history?dates=all&q=${encodeURIComponent(reference || '')}`)
      }
    } catch (e) {
      if (e.response?.status !== 428) setError(e.response?.data?.error || 'Could not save the order.')
      setSaving(false)
    }
  }

  const handleCancelOrder = async () => {
    if (!confirm(`Cancel this ${order?.vendor_name || ''} order? This can't be undone.`)) return
    setSaving(true)
    try {
      await axios.post(`/api/unscheduled-orders/${editId}/cancel`)
      navigate(`/orders/${editId}`)
    } catch (e) {
      if (e.response?.status !== 428) setError(e.response?.data?.error || 'Could not cancel the order.')
      setSaving(false)
    }
  }

  // ── Render ──────────────────────────────────────────────────────────────
  const noLists = !editing && lists.length === 0 && (!isAdmin || locationId)
  const sectionCount = (s) => {
    const f = s.items.filter(i => filled(i.product_id)).length
    return f ? `${f} of ${s.items.length}` : '—'
  }

  return (
    <div className="page uo-page">
      <div className="uo-top">
        <button className="btn btn-ghost uo-back" onClick={backTo}>← Back</button>
        <div className="uo-title">
          <h1>{editing ? 'Change Unscheduled Order' : 'Unscheduled Order'}</h1>
          <span>
            {editing && order
              ? `#${order.id} · ${order.vendor_name}${order.placed_with?.length ? ` · placed with ${order.placed_with.map(p => `#${p.id} ${p.vendor_name}`).join(', ')}` : ''}`
              : 'Catering and other orders outside the count sheets'}
          </span>
        </div>
      </div>

      {error && <div className="alert alert-error uo-alert">{error}</div>}
      {locked && (
        <div className="alert alert-warning uo-alert">
          {order.vendor_name} has already accepted this order ({order.status}), so it can't be changed here. Ask them to change it.
        </div>
      )}

      <div className="uo-details">
        {isAdmin && !editing && (
          <label className="uo-field uo-f-store"><span>Store</span>
            <select className="input" value={locationId} onChange={e => changeLocation(e.target.value)}>
              <option value="">Choose a store…</option>
              {locations.map(l => <option key={l.store_guid} value={l.store_guid}>{l.location_name}</option>)}
            </select>
          </label>
        )}
        <label className="uo-field uo-f-list"><span>Order list</span>
          <select className="input" value={listId} disabled={editing || !lists.length}
            onChange={e => changeList(e.target.value)}>
            {editing
              ? <option value={listId}>{order?.template_name || 'No list (search only)'}</option>
              : <>
                  {lists.map(l => <option key={l.id} value={l.id}>{l.name}</option>)}
                  <option value="">No list (search only)</option>
                </>}
          </select>
        </label>
        <label className="uo-field uo-f-reason"><span>Reason</span>
          <select className="input" value={reason} disabled={locked} onChange={e => setReason(e.target.value)}>
            {ORDER_REASONS.map(r => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </label>
        <label className="uo-field uo-f-date"><span>Needed by</span>
          <input className="input" type="date" value={neededBy} min={editing ? undefined : todayLocal()} disabled={locked}
            onChange={e => setNeededBy(e.target.value)} />
        </label>
        <label className="uo-field uo-f-ref"><span>Reference (order name)</span>
          <input className="input" value={reference} maxLength={256} disabled={locked}
            placeholder="Customer, catering #" onChange={e => setReference(e.target.value)} />
        </label>
      </div>

      {noLists && (
        <p className="uo-hint">No order lists are set up for this store yet, so search for items below. (An admin can switch a
          template on as Additional on the template's Locations panel.)</p>
      )}

      <div className="uo-body">
        {sections.length > 0 && (
          <nav className="uo-rail" aria-label="Sections">
            <span className="uo-rail-label">Jump to</span>
            {sections.map(s => (
              <button key={s.key} type="button" className={`uo-rail-item ${active === s.key ? 'is-active' : ''}`}
                onClick={() => jump(s.key)}>
                <span>{s.name}</span><span className="uo-rail-count">{sectionCount(s)}</span>
              </button>
            ))}
          </nav>
        )}

        <div className="uo-main">
          {!locked && (
            <div className="uo-search">
              <input className="input" value={search} placeholder="Add an item not on this list…"
                disabled={isAdmin && !editing && !locationId} onChange={e => setSearch(e.target.value)} />
              <span className="uo-hint-small">
                Searches only items on this store's order sheets{editing ? ` from ${order?.vendor_name || 'this vendor'}` : ''}.
              </span>
              {results.length > 0 && (
                <div className="uo-results">
                  {results.map(p => (
                    <button key={p.product_id} type="button" className="uo-result" onClick={() => addItem(p)}>
                      <span>{p.product_name}</span>
                      <span className="uo-result-meta">{allItems.some(i => i.product_id === p.product_id) ? 'on the list' : p.vendor_name}</span>
                    </button>
                  ))}
                </div>
              )}
              {debounced.trim().length >= 2 && debounced === search && results.length === 0 && (
                <span className="uo-hint-small">No matching items on this store's order sheets.</span>
              )}
            </div>
          )}

          {loadingList && <div className="uo-empty">Loading the list…</div>}
          {!loadingList && sections.length === 0 && (
            <div className="uo-empty">
              {isAdmin && !editing && !locationId ? 'Choose a store first.'
                : listId ? 'Nothing on this list can be ordered here.' : 'Search above to add items.'}
            </div>
          )}

          {sections.length > 0 && (
            <div className="uo-list">
              {sections.map(s => (
                <div key={s.key} className="uo-section">
                  <div className="uo-sec-head" data-key={s.key} ref={el => { headRefs.current[s.key] = el }}>
                    <h2>{s.name}</h2>
                    <span>{[...new Set(s.items.map(i => i.vendor_name))].join(' · ')}</span>
                  </div>
                  {s.items.map(i => {
                    const a = amounts[i.product_id] || {}
                    const has = num(a.quantity) > 0
                    const unitId = a.unit_id || i.default_unit_id
                    return (
                      <div key={i.product_id} className={`uo-row ${has ? 'has-qty' : ''}`}>
                        <div className="uo-name">{i.product_name}</div>
                        {i.units.length > 1 ? (
                          <select className="uo-unit" value={unitId} disabled={locked}
                            aria-label={`Unit for ${i.product_name}`} onChange={e => setUnit(i, parseInt(e.target.value))}>
                            {i.units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
                          </select>
                        ) : (
                          <span className="uo-unit-text">{i.units[0]?.name || ''}</span>
                        )}
                        <button type="button" className="uo-stp" aria-label={`Less ${i.product_name}`}
                          disabled={locked || !has} onClick={() => step(i, -1)}>−</button>
                        <NumericInput className="uo-qty" value={a.quantity || ''} placeholder="0" disabled={locked}
                          aria-label={`Amount of ${i.product_name}`}
                          onFocus={e => e.target.scrollIntoView({ block: 'center', behavior: 'smooth' })}
                          onChange={e => setAmount(i, e.target.value)} />
                        <button type="button" className="uo-stp" aria-label={`More ${i.product_name}`}
                          disabled={locked} onClick={() => step(i, 1)}>+</button>
                      </div>
                    )
                  })}
                </div>
              ))}
            </div>
          )}

          {list?.skipped?.length > 0 && (
            <p className="uo-hint-small uo-skipped">
              Not shown (no vendor set up for this store): {list.skipped.map(x => x.product_name).join(', ')}.
            </p>
          )}

          <label className="uo-notes"><span>Notes for the order</span>
            <textarea className="input" rows={2} value={notes} disabled={locked}
              placeholder="Anything the commissary or vendor should know" onChange={e => setNotes(e.target.value)} />
          </label>
        </div>
      </div>

      <div className="uo-bar">
        <div className="uo-split">
          {lineCount ? (
            <>
              <b>{editing ? 'This order:' : `Places ${split.length === 1 ? '1 order' : `${split.length} orders`}:`}</b>
              {split.map(v => <span key={v.name} className="uo-chip">{v.name} · {v.count} {v.count === 1 ? 'item' : 'items'}</span>)}
            </>
          ) : (
            <span className="uo-missing">{missing.length ? `Still needed: ${missing.join(', ')}` : ''}</span>
          )}
          {lineCount > 0 && missing.length > 0 && <span className="uo-missing">Still needed: {missing.join(', ')}</span>}
        </div>
        {editing && order?.editable && (
          <button type="button" className="btn btn-ghost uo-cancel-order" disabled={saving} onClick={handleCancelOrder}>
            Cancel order
          </button>
        )}
        <button type="button" className="btn btn-ghost uo-cancel" onClick={backTo}>{editing ? 'Back' : 'Cancel'}</button>
        <button type="button" className="uo-place" disabled={!canSave} onClick={handleSave}>
          {saving ? 'Saving…' : editing ? 'Save changes' : 'Place order'}
        </button>
      </div>
    </div>
  )
}
