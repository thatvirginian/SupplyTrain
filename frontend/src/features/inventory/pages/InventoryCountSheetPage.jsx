import { useState, useEffect, useCallback, useRef } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import axios from 'axios'
import { useAuth } from '../../../core/auth/AuthContext.js'
import '../../../core/styles/shared-ui.css'   // .alert
import '../../../core/styles/count-entry-sheet.css'

export default function InventoryCountSheetPage() {
  const { submissionId } = useParams()
  const navigate         = useNavigate()
  const { isAdmin, isGM } = useAuth()
  const isManager = isAdmin || isGM   // delete is admin / store GM only

  const [submission,  setSubmission]  = useState(null)
  const [loading,     setLoading]     = useState(true)
  const [error,       setError]       = useState(null)
  const [saving,      setSaving]      = useState(false)
  const [submitting,  setSubmitting]  = useState(false)
  const [saved,       setSaved]       = useState(false)
  const [saveError,   setSaveError]   = useState(null)   // { message, missing: [...] }

  // entries: { `${product_id}_${unit_id}`: quantity }
  const [entries,   setEntries]   = useState({})
  const [collapsedSections, setCollapsedSections] = useState(new Set())

  const fetchSubmission = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await axios.get(`/api/inventory-submissions/${submissionId}`)
      setSubmission(res.data)

      // Pre-populate from the lines this inventory saved (exactly as typed).
      // Older inventories have no saved lines, so fall back to the count rows.
      const saved = {}
      if (res.data.entries?.length > 0) {
        res.data.entries.forEach(e => {
          saved[`${e.product_id}_${e.unit_id}`] = String(parseFloat(e.quantity))
        })
      } else res.data.items?.forEach(item => {
        if (item.entered_quantity != null && item.entered_unit_id != null) {
          saved[`${item.product_id}_${item.entered_unit_id}`] = String(item.entered_quantity)
        } else if (item.base_quantity != null) {
          saved[`${item.product_id}_${item.base_unit_id}`] = String(item.base_quantity)
        }
      })
      setEntries(saved)
    } catch (e) {
      setError('Failed to load inventory.')
    } finally {
      setLoading(false)
    }
  }, [submissionId])

  useEffect(() => { fetchSubmission() }, [fetchSubmission])

  const handleChange = (productId, unitId, value) => {
    setEntries(e => ({ ...e, [`${productId}_${unitId}`]: value }))
  }

  // ── Paste cascade: paste a column (Excel, a list of numbers) and fill down ──
  // Same as the order count sheets: the first value goes in the box pasted
  // into, the next in the next box down (sections in order; folded sections
  // are skipped), and so on. Non-numbers are skipped, keeping their place.
  const handlePaste = (e, productId, unitId) => {
    const text = e.clipboardData.getData('text')
    const values = text.split(/\r\n|\r|\n|\t/).map(v => v.trim()).filter(v => v !== '')
    if (values.length <= 1) return
    e.preventDefault()
    const inputs = Array.from(document.querySelectorAll('.sheet-count-input'))
    const startIdx = inputs.findIndex(el => el.dataset.key === `${productId}_${unitId}`)
    if (startIdx === -1) return
    const next = {}
    values.forEach((val, i) => {
      const input = inputs[startIdx + i]
      if (!input || !input.dataset.key || !/^-?\d*\.?\d*$/.test(val)) return
      next[input.dataset.key] = val
    })
    setEntries(prev => ({ ...prev, ...next }))
  }

  const buildEntryList = () => {
    if (!submission?.template_sections) return []
    const entryList = []
    submission.template_sections?.forEach(section => {
      section.items?.forEach(item => {
        const countUnits = item.count_units?.length > 0
          ? item.count_units
          : [{ unit_id: item.base_unit_id, unit_name: item.base_unit }]

        countUnits.forEach(cu => {
          const key = `${item.product_id}_${cu.unit_id}`
          const qty = entries[key]
          const num = (qty === undefined || qty === '') ? null : parseFloat(qty)
          if (num !== null && isNaN(num)) return          // not a number: leave that line alone
          // One entry per box. null = the box is blank, so the server removes
          // that line if one was saved (this is how a miscount gets cleared).
          entryList.push({
            product_id: item.product_id,
            unit_id:    cu.unit_id,
            quantity:   num,
          })
        })
      })
    })
    return entryList
  }

  // Returns true when the save worked, so Submit can stop on a failed save.
  const handleSave = async () => {
    setSaving(true)
    setSaveError(null)
    try {
      // The server converts every line to base units and adds them per product
      await axios.put(`/api/inventory-submissions/${submissionId}/save`, {
        entries: buildEntryList()
      })
      setSaved(true)
      setTimeout(() => setSaved(false), 2000)
      return true
    } catch (e) {
      console.error('Failed to save', e)
      setSaveError({
        message: e.response?.data?.error || 'Save failed. Check your connection and try again.',
        missing: e.response?.data?.missing_conversions || [],
      })
      return false
    } finally {
      setSaving(false)
    }
  }

  const handleSubmit = async () => {
    if (!confirm('Submit this inventory? You will still be able to view it after.')) return
    if (!(await handleSave())) return
    setSubmitting(true)
    try {
      await axios.post(`/api/inventory-submissions/${submissionId}/submit`)
      navigate('/inventory/history')
    } catch (e) {
      console.error('Failed to submit', e)
      setSaveError({ message: e.response?.data?.error || 'Submit failed.', missing: [] })
    } finally {
      setSubmitting(false)
    }
  }

  const handleDelete = async () => {
    if (!confirm('Delete this draft inventory?')) return
    try {
      await axios.delete(`/api/inventory-submissions/${submissionId}`)
      navigate('/inventory/history')
    } catch (e) { console.error(e) }
  }

  const toggleSection = (sectionId) => {
    setCollapsedSections(prev => {
      const next = new Set(prev)
      next.has(sectionId) ? next.delete(sectionId) : next.add(sectionId)
      return next
    })
  }

  if (loading)     return <div className="sheet-loading">Loading inventory...</div>
  if (error)       return <div className="sheet-error">{error}</div>
  if (!submission) return null

  // Submitted inventories are read-only unless the server says this user may
  // change them (the roles live in core/auth.py, INVENTORY_EDIT_ROLES).
  const isSubmittedInv = submission.status === 'submitted'
  const isSubmitted    = isSubmittedInv && !submission.can_edit   // read-only
  const isCorrecting   = isSubmittedInv && submission.can_edit

  // Use template sections if available, otherwise group items by category
  const sections = submission.template_sections || []

  return (
    <div className="sheet-page">
      {/* Header */}
      <div className="sheet-header">
        <div className="sheet-header-left">
          <button className="sheet-back" onClick={() => navigate(-1)}>←</button>
          <div>
            <div className="sheet-title">{submission.template_name || 'Manual Inventory'}</div>
            <div className="sheet-meta">
              {submission.location_name} · {submission.count_date}
              {isSubmitted && <span className="sheet-submitted-badge">Submitted</span>}
            </div>
          </div>
        </div>
        {!isSubmitted && (
          <div className="sheet-header-actions">
            {saved && <span className="sheet-saved">Saved ✓</span>}
            <button className="sheet-btn sheet-btn-secondary"
              onClick={handleSave} disabled={saving}>
              {saving ? 'Saving...' : isCorrecting ? 'Save Changes' : 'Save'}
            </button>
            {!isSubmittedInv && (
              <button className="sheet-btn sheet-btn-primary"
                onClick={handleSubmit} disabled={submitting || saving}>
                {submitting ? 'Submitting...' : 'Submit'}
              </button>
            )}
            {isManager && !isSubmittedInv && (
              <button className="sheet-btn sheet-btn-secondary"
                style={{ color: 'var(--error)', borderColor: 'var(--error)' }}
                onClick={handleDelete}>Delete</button>
            )}
          </div>
        )}
      </div>

      {isCorrecting && (
        <div style={{
          background: 'rgba(245,158,11,0.1)',
          borderBottom: '1px solid rgba(245,158,11,0.3)',
          padding: '0.5rem 1rem',
          fontSize: '0.75rem',
          color: 'var(--warning)',
          textAlign: 'center',
        }}>
          Editing a submitted inventory. Saved changes are recorded as corrections and the earlier values are kept.
        </div>
      )}

      {saveError && (
        <div className="alert alert-error" style={{ margin: '0.75rem 1rem 0' }}>
          <div>{saveError.message}</div>
          {saveError.missing.length > 0 && (
            <ul style={{ margin: '0.4rem 0 0', paddingLeft: '1.2rem' }}>
              {saveError.missing.map(m => (
                <li key={`${m.product_id}_${m.unit_id}`}>
                  {m.product_name}: {m.unit_name} has no conversion to {m.base_unit}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Body */}
      <div className="sheet-body">
        <div className="sheet-sections-grid">
          {sections.map(section => {
            const isCollapsed = collapsedSections.has(section.id)
            const filledCount = section.items?.filter(item => {
              const units = item.count_units?.length > 0
                ? item.count_units
                : [{ unit_id: item.base_unit_id }]
              return units.some(cu => {
                const v = entries[`${item.product_id}_${cu.unit_id}`]
                return v !== undefined && v !== ''
              })
            }).length || 0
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
                  const countUnits = item.count_units?.length > 0
                    ? item.count_units
                    : [{ unit_id: item.base_unit_id, unit_name: item.base_unit }]

                  return (
                    <div key={item.id} className="sheet-item">
                      <div className="sheet-item-header">
                        <div className="sheet-item-name">{item.product_name}</div>
                        <div style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>
                          {item.base_unit}
                        </div>
                      </div>
                      {countUnits.map(cu => {
                        const key = `${item.product_id}_${cu.unit_id}`
                        const qty = entries[key] ?? ''
                        return (
                          <div key={cu.unit_id} className="sheet-count-row">
                            <div className="sheet-count-unit"
                              title={cu.not_on_template ? 'Counted in this unit, but the template no longer offers it' : undefined}>
                              {cu.unit_name}{cu.not_on_template && ' *'}
                            </div>
                            <div className="sheet-count-input-wrap">
                              <label className="sheet-count-label">Quantity</label>
                              <input
                                className="sheet-count-input"
                                type="number"
                                min="0"
                                step="any"
                                inputMode="decimal"
                                placeholder="0"
                                value={qty}
                                disabled={isSubmitted}
                                data-key={key}
                                onChange={e => handleChange(item.product_id, cu.unit_id, e.target.value)}
                                onPaste={e => handlePaste(e, item.product_id, cu.unit_id)}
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

      {/* Footer */}
      {!isSubmitted && (
        <div className="sheet-footer">
          <button className="sheet-btn sheet-btn-secondary sheet-btn-full"
            onClick={handleSave} disabled={saving}>
            {saving ? 'Saving...' : isCorrecting ? 'Save Changes' : 'Save Draft'}
          </button>
          {!isSubmittedInv && (
            <button className="sheet-btn sheet-btn-primary sheet-btn-full"
              onClick={handleSubmit} disabled={submitting || saving}>
              {submitting ? 'Submitting...' : 'Submit'}
            </button>
          )}
        </div>
      )}
    </div>
  )
}
