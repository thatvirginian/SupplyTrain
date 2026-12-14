import { useState, useEffect, useCallback, useRef } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import axios from 'axios'
import { useAuth } from '../../../core/auth/AuthContext.js'
import { NumericInput } from '../../../core/components/NumericInput.jsx'
import { toDateInputValue } from '../../../core/utils/dateUtils.js'
import '../../../core/styles/count-entry-sheet.css'

// One box = one section × product × unit
const entryKey = (sectionId, productId, unitId) => `${sectionId}_${productId}_${unitId}`

export default function OrderSheetPage() {
  const { submissionId } = useParams()
  const navigate         = useNavigate()
  const { isAdmin }      = useAuth()

  // ── State ──────────────────────────────────────────────────────────────────
  const [submission,  setSubmission]  = useState(null)
  const [loading,     setLoading]     = useState(true)
  const [error,       setError]       = useState(null)
  const [saving,      setSaving]      = useState(false)
  const [submitting,  setSubmitting]  = useState(false)
  const [saved,       setSaved]       = useState(false)

  // entries: { `${section_id}_${product_id}_${unit_id}`: quantity }
  // A product can be counted in several sections: each has its own boxes, and
  // on hand (for the order) is all of them added together.
  const [entries, setEntries] = useState({})
  const savedKeysRef = useRef(new Set())   // boxes that had a saved count when loaded

  // Collapsible sections
  const [collapsedSections, setCollapsedSections] = useState(new Set())

  const toggleSection = (sectionId) => {
    setCollapsedSections(prev => {
      const next = new Set(prev)
      next.has(sectionId) ? next.delete(sectionId) : next.add(sectionId)
      return next
    })
  }

  // Expected delivery date — defaults to count date + 1 day
  const [expectedDate, setExpectedDate] = useState('')

  const touchedRef = useRef(new Set())

  // ── Fetch ──────────────────────────────────────────────────────────────────
  const fetchSubmission = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await axios.get(`/api/sheet-submissions/${submissionId}`)
      setSubmission(res.data)

      // Default expected date = count date + 1 day
      if (res.data.count_date) {
        const datePart = String(res.data.count_date).slice(0, 10)
        const d = new Date(`${datePart}T00:00:00`)
        d.setDate(d.getDate() + 1)
        setExpectedDate(d.toISOString().split('T')[0])
      }

      // Pre-populate entries from saved data — keyed by section_product_unit
      const saved = {}
      res.data.sections?.forEach(section => {
        section.items?.forEach(item => {
          item.count_units?.forEach(cu => {
            if (cu.saved_quantity != null) {
              saved[entryKey(section.id, item.product_id, cu.unit_id)] = String(cu.saved_quantity)
            }
          })
        })
      })
      savedKeysRef.current = new Set(Object.keys(saved))
      setEntries(saved)

    } catch (e) {
      setError('Failed to load count sheet.')
    } finally {
      setLoading(false)
    }
  }, [submissionId])

  useEffect(() => { fetchSubmission() }, [fetchSubmission])

  // ── Entry change ───────────────────────────────────────────────────────────
  const handleChange = (sectionId, productId, unitId, value) => {
    const key = entryKey(sectionId, productId, unitId)
    setEntries(e => ({ ...e, [key]: value }))
    touchedRef.current.add(key)
  }

  // ── Paste cascade — paste a column from Excel and fill down ────────────────
  const handlePaste = (e, sectionId, productId, unitId) => {
    const text = e.clipboardData.getData('text')
    const values = text.split(/\r\n|\r|\n|\t/).map(v => v.trim()).filter(v => v !== '')
    if (values.length <= 1) return
    e.preventDefault()
    const inputs = Array.from(document.querySelectorAll('.sheet-count-input'))
    const startKey = entryKey(sectionId, productId, unitId)
    const startIdx = inputs.findIndex(el => el.dataset.key === startKey)
    if (startIdx === -1) return
    const newEntries = {}
    values.forEach((val, i) => {
      const input = inputs[startIdx + i]
      if (!input) return
      const key = input.dataset.key
      if (!key || !/^-?\d*\.?\d*$/.test(val)) return
      newEntries[key] = val
      touchedRef.current.add(key)
    })
    setEntries(prev => ({ ...prev, ...newEntries }))
  }

  // ── Order quantity calculation ─────────────────────────────────────────────
  // The same rule as submit (order_sheet_routes.py): shortfall = par - on hand,
  // in base units, then whole order units, rounded up when the fraction is at
  // least the product's rounding threshold, and at least 1 when anything is short.
  const roundOrder = (raw, threshold) => {
    const r = Math.round(raw * 1e6) / 1e6
    if (r <= 0) return 0
    const whole = Math.floor(r)
    const qty = (r - whole) >= threshold - 1e-9 ? whole + 1 : whole
    return Math.max(1, qty)
  }
  const fmt = (n) => Math.round(n * 100) / 100

  // Where each product is counted on this sheet: [{ sectionId, item }] (one per section)
  const placementMap = {}
  submission?.sections?.forEach(section => section.items?.forEach(it => {
    (placementMap[it.product_id] ||= []).push({ sectionId: section.id, item: it })
  }))
  const placementsOf = (productId) => placementMap[productId] || []

  const getOrderQty = (item) => {
    // Submitted sheet: the order as it was made (server snapshot)
    if (item.saved_order) {
      return { qty: item.saved_order.qty, unit: item.saved_order.unit_name, needsConversion: false }
    }
    const par = item.par
    // A par of 0 is a real par (order nothing); only a missing par skips the calculation
    if (!par || par.par_qty == null) return { qty: null, unit: null, needsConversion: false }

    // Every box of this product on the sheet, in every section it's counted in
    const boxes = placementsOf(item.product_id).flatMap(pl =>
      (pl.item.count_units || []).map(cu => ({ cu, value: parseFloat(entries[entryKey(pl.sectionId, item.product_id, cu.unit_id)]) || 0 })))
    const vi    = item.vendor_item

    // Everything in base units, then the vendor's order unit (as on submit)
    if (par.to_base != null && boxes.every(b => b.cu.to_base != null)) {
      let onHandBase = 0
      boxes.forEach(b => { onHandBase += b.value * b.cu.to_base })
      const shortBase = Math.max(0, par.par_qty * par.to_base - onHandBase)
      if (vi && vi.order_to_base) {
        return {
          qty: roundOrder(shortBase / vi.order_to_base, vi.rounding_threshold ?? 0.5),
          unit: vi.order_unit, needsConversion: false,
        }
      }
      // No vendor order unit to round to: the shortfall in the par unit
      return { qty: fmt(shortBase / par.to_base), unit: par.unit_name, needsConversion: false }
    }

    // Without conversions: only when counted in the par unit
    const allMatchPar = boxes.every(b => b.cu.unit_id === par.unit_id)
    if (!allMatchPar) {
      return { qty: null, unit: par.unit_name, needsConversion: true }
    }
    let totalOnHand = 0
    boxes.forEach(b => { totalOnHand += b.value })
    return { qty: fmt(Math.max(0, par.par_qty - totalOnHand)), unit: par.unit_name, needsConversion: false }
  }

  // ── Save draft ─────────────────────────────────────────────────────────────
  const handleSave = async () => {
    setSaving(true)
    try {
      // Build entries — one per section per product per unit. A box emptied
      // after it was saved is sent as null so its saved count is removed.
      const entryList = []
      submission.sections?.forEach(section => {
        section.items?.forEach(item => {
          item.count_units?.forEach(cu => {
            const key = entryKey(section.id, item.product_id, cu.unit_id)
            const qty = entries[key]
            if (qty !== undefined && qty !== '') {
              entryList.push({
                section_id: section.id,
                product_id: item.product_id,
                quantity:   parseFloat(qty),
                unit_id:    cu.unit_id,
              })
            } else if (savedKeysRef.current.has(key)) {
              entryList.push({ section_id: section.id, product_id: item.product_id, quantity: null, unit_id: cu.unit_id })
            }
          })
        })
      })

      await axios.put(`/api/sheet-submissions/${submissionId}`, { entries: entryList })
      setSaved(true)
      touchedRef.current.clear()
      savedKeysRef.current = new Set(entryList.filter(e => e.quantity !== null)
        .map(e => entryKey(e.section_id, e.product_id, e.unit_id)))
      setTimeout(() => setSaved(false), 2000)
    } catch (e) {
      console.error('Failed to save draft', e)
    } finally {
      setSaving(false)
    }
  }

  // ── Submit ─────────────────────────────────────────────────────────────────
  const handleSubmit = async () => {
    if (!confirm('Submit this count sheet? This will generate purchase orders.')) return
    // Save first
    await handleSave()
    setSubmitting(true)
    try {
      const res = await axios.post(`/api/sheet-submissions/${submissionId}/submit`, {
        expected_date: expectedDate || null,
      })
      navigate(`/orders/history`)
    } catch (e) {
      console.error('Failed to submit', e)
    } finally {
      setSubmitting(false)
    }
  }

  // ── Delete draft ───────────────────────────────────────────────────────────
  const handleDeleteDraft = async () => {
    if (!confirm('Delete this draft? This cannot be undone.')) return
    try {
      await axios.delete(`/api/sheet-submissions/${submissionId}`)
      navigate(-1)
    } catch (e) {
      console.error('Failed to delete draft', e)
    }
  }

  // ── Render ─────────────────────────────────────────────────────────────────
  if (loading)    return <div className="sheet-loading">Loading count sheet...</div>
  if (error)      return <div className="sheet-error">{error}</div>
  if (!submission) return null

  // A submitted sheet is read-only for everyone. Its counts live on in the
  // inventory it created; corrections are made there (Edit Counts).
  const isSubmitted   = submission.status === 'submitted'
  const editInventory = isSubmitted && submission.can_edit_inventory && submission.inventory_submission_id

  return (
    <div className="sheet-page">

      {/* ── Sticky Header ── */}
      <div className="sheet-header">
        <div className="sheet-header-left">
          <button className="sheet-back" onClick={() => navigate(-1)}>←</button>
          <div>
            <div className="sheet-title">
              {submission.template_name} · {submission.count_date
                ? new Intl.DateTimeFormat('en-US', { weekday: 'short' }).format(new Date(submission.count_date + 'T00:00:00')).toUpperCase()
                : ''} for {expectedDate
                ? new Intl.DateTimeFormat('en-US', { weekday: 'short' }).format(new Date(expectedDate + 'T00:00:00')).toUpperCase()
                : ''}
            </div>
            <div className="sheet-meta">
              {submission.location_name} · {submission.count_date}
              {isSubmitted && <span className="sheet-submitted-badge">Submitted</span>}
            </div>
            {!isSubmitted && (
              <div className="sheet-expected-date">
                <span className="sheet-expected-label">Expected:</span>
                <input
                  type="date"
                  className="sheet-date-input"
                  value={expectedDate}
                  onChange={e => setExpectedDate(e.target.value)}
                />
              </div>
            )}
          </div>
        </div>
        {!isSubmitted && (
          <div className="sheet-header-actions">
            {saved && <span className="sheet-saved">Saved ✓</span>}
            <button className="sheet-btn sheet-btn-secondary"
              onClick={handleSave} disabled={saving}>
              {saving ? 'Saving...' : 'Save Draft'}
            </button>
            <button className="sheet-btn sheet-btn-primary"
              onClick={handleSubmit} disabled={submitting || saving}>
              {submitting ? 'Submitting...' : 'Submit'}
            </button>
            <button className="sheet-btn sheet-btn-secondary print-btn"
              onClick={() => window.open(`/api/sheet-submissions/${submissionId}/pdf`, '_blank')}>
              Print PDF
            </button>
            <button
              className="sheet-btn sheet-btn-secondary"
              style={{ color: 'var(--error)', borderColor: 'var(--error)' }}
              onClick={handleDeleteDraft}>
              Delete
            </button>
          </div>
        )}
        {isSubmitted && isAdmin && (
          <div className="sheet-header-actions">
            {editInventory && (
              <button className="sheet-btn sheet-btn-primary"
                onClick={() => navigate(`/inventory/entry/${submission.inventory_submission_id}`)}>
                Edit Counts in Inventory
              </button>
            )}
            <button className="sheet-btn sheet-btn-secondary print-btn"
              onClick={() => window.open(`/api/sheet-submissions/${submissionId}/pdf`, '_blank')}>
              Print PDF
            </button>
          </div>
        )}
      </div>

      {/* Submitted sheet: read-only, corrections go to its inventory */}
      {isSubmitted && editInventory && (
        <div style={{
          background: 'rgba(245,158,11,0.1)',
          borderBottom: '1px solid rgba(245,158,11,0.3)',
          padding: '0.5rem 1rem',
          fontSize: '0.75rem',
          color: 'var(--warning)',
          textAlign: 'center',
        }}>
          This sheet has been submitted and is read-only. Its purchase orders keep the order as it was made.
          To correct the on-hand counts, use Edit Counts in Inventory.
        </div>
      )}

      {/* ── Sections ── */}
        <div className="sheet-body">
          {submission.sections?.map(section => {
            const isCollapsed  = collapsedSections.has(section.id)
            const filledCount  = section.items?.filter(item =>
              item.count_units?.some(cu => {
                const v = entries[entryKey(section.id, item.product_id, cu.unit_id)]
                return v !== undefined && v !== ''
              })
            ).length || 0
            const totalCount = section.items?.length || 0

            return (
            <div key={section.id} className="sheet-section">
              <div className="sheet-section-title"
                style={{ cursor: 'pointer', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}
                onClick={() => toggleSection(section.id)}>
                <span>{section.name}</span>
                <span style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  <span style={{ fontSize: '0.65rem', opacity: 0.7, fontWeight: 400 }}>
                    {filledCount}/{totalCount}
                  </span>
                  <span style={{ fontSize: '0.65rem' }}>{isCollapsed ? '▶' : '▼'}</span>
                </span>
              </div>

              {!isCollapsed && section.items?.map(item => {
                const order = getOrderQty(item)
                return (
                  <div key={item.item_id} className="sheet-item">

                    {/* Item Header containing Name, Par, and Order Summary */}
                    <div className="sheet-item-header">
                      <div className="sheet-item-name">
                        {item.product_name}
                        {item.also_in?.length > 0 && (
                          <div className="sheet-item-also" style={{ fontSize: '0.7rem', fontWeight: 400, color: 'var(--text-muted)', marginTop: '0.15rem' }}>
                            Also counted in {item.also_in.join(', ')} · order is for the total
                          </div>
                        )}
                      </div>

                      <div className="sheet-item-header-metrics">
                        <div className="sheet-count-par">
                          <label className="sheet-count-label">Par</label>
                          <span className="sheet-par-value">
                            {item.par
                              ? `${item.par.par_qty} ${item.par.unit_name}`
                              : '—'}
                          </span>
                        </div>

                        <div className="sheet-count-order">
                          <label className="sheet-count-label">Order</label>
                          <span className={`sheet-order-value ${order.qty > 0 ? 'sheet-order-needed' : 'sheet-order-zero'}`}>
                            {order.needsConversion
                              ? <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>calc on submit</span>
                              : order.qty !== null
                                ? `${order.qty} ${order.unit}`
                                : '—'
                            }
                          </span>
                        </div>
                      </div>
                    </div>

                    {item.count_units?.map((cu) => {
                      const key = entryKey(section.id, item.product_id, cu.unit_id)
                      const qty = entries[key] ?? ''

                      return (
                        <div key={cu.unit_id} className="sheet-count-row">
                          <div className="sheet-count-unit">{cu.unit_name}</div>
                          <div className="sheet-count-input-wrap">
                            <label className="sheet-count-label">On Hand</label>
                            <NumericInput
                              className="sheet-count-input"
                              placeholder="0"
                              value={qty}
                              disabled={isSubmitted}
                              data-key={key}
                              onChange={e => handleChange(section.id, item.product_id, cu.unit_id, e.target.value)}
                              onPaste={e => handlePaste(e, section.id, item.product_id, cu.unit_id)}
                            />
                          </div>
                        </div>
                      )
                    })}

                  </div>
                )
              })}
            </div>
            )
          })}
        </div>



    </div>
  )
}
