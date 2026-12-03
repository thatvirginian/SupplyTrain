import { useState, useEffect, useCallback } from 'react'
import axios from 'axios'
import { NumericInput } from '../../../core/components/NumericInput.jsx'
// Uses the Par Levels page's table styles (.par-table, .par-day-cell, ...)
import '../../par_levels/pages/ParLevelsPage.css'

// Par levels for ONE product across every location (Products page, admin only).
// Rows = locations, columns = Default + Sun..Sat. This is the reverse of the
// Par Levels page (one location, every product). Saves go through the same
// POST /api/par-levels, so both screens always show the same numbers.
//
// A weekday with no row of its own uses the location's Default par; those
// cells are shown greyed as "default" and clicking one sets a weekday par.
// Under each location name: the vendor (item code) and its order unit
// that location orders this product from.

const DAYS = [
  { value: null, label: 'Default' },
  { value: 0,    label: 'Sun' },
  { value: 1,    label: 'Mon' },
  { value: 2,    label: 'Tue' },
  { value: 3,    label: 'Wed' },
  { value: 4,    label: 'Thu' },
  { value: 5,    label: 'Fri' },
  { value: 6,    label: 'Sat' },
]

const dayKey  = day => (day == null ? 'default' : String(day))
const cellKey = (locationId, day) => `${locationId}_${dayKey(day)}`

function fmt(v) {
  if (v == null) return '—'
  return Number(v).toLocaleString('en-US', { maximumFractionDigits: 3 })
}

export default function ProductParLevelsModal({ productId, onClose }) {
  const [data,    setData]    = useState(null)   // {product, units, locations, pars}
  const [error,   setError]   = useState(null)
  const [edit,    setEdit]    = useState(null)   // {key, locationId, day, qty, unit_id}
  const [saving,  setSaving]  = useState(false)

  const load = useCallback(async () => {
    try {
      const res = await axios.get(`/api/par-levels/product/${productId}`)
      setData(res.data)
    } catch (e) {
      setError(e.response?.data?.error || 'Could not load par levels.')
    }
  }, [productId])

  useEffect(() => { load() }, [load])

  // Close on Escape (when not editing a cell — Escape there cancels the edit)
  useEffect(() => {
    const onKey = e => { if (e.key === 'Escape' && !edit) onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [edit, onClose])

  // { location_id: { 'default' | '0'..'6': parRow } }
  const parMap = {}
  ;(data?.pars || []).forEach(p => {
    if (!parMap[p.location_id]) parMap[p.location_id] = {}
    parMap[p.location_id][dayKey(p.day_of_week)] = p
  })

  const startEdit = (locationId, day) => {
    const own = parMap[locationId]?.[dayKey(day)]
    const def = parMap[locationId]?.default
    const src = own || def
    setError(null)
    setEdit({
      key:     cellKey(locationId, day),
      locationId,
      day,
      qty:     own?.par_qty != null ? String(Number(own.par_qty)) : '',
      unit_id: String(src?.unit_id ?? data.product.base_unit_id),
    })
  }

  const handleSave = async () => {
    if (!edit || edit.qty === '' || edit.qty == null) return
    const qty = parseFloat(edit.qty)
    if (Number.isNaN(qty) || qty < 0) { setError('Enter a par of 0 or more.'); return }
    setSaving(true)
    setError(null)
    try {
      await axios.post('/api/par-levels', {
        product_id:       Number(productId),
        location_id:      edit.locationId,
        day_of_week:      edit.day,
        override_qty:     qty,
        override_unit_id: edit.unit_id ? parseInt(edit.unit_id) : null,
      })
      setEdit(null)
      await load()
    } catch (e) {
      setError(e.response?.data?.error || 'Could not save the par level.')
    } finally {
      setSaving(false)
    }
  }

  const handleClear = async (parId) => {
    setError(null)
    try {
      await axios.post(`/api/par-levels/${parId}/clear-override`)
      await load()
    } catch (e) {
      setError(e.response?.data?.error || 'Could not clear the override.')
    }
  }

  // Units offered: this product's convertible units, plus any unit already
  // used by a saved par (so an old par never shows a blank unit).
  const unitOptions = [...(data?.units || [])]
  ;(data?.pars || []).forEach(p => {
    if (p.unit_id && !unitOptions.some(u => u.id === p.unit_id)) {
      unitOptions.push({ id: p.unit_id, name: p.unit_name, is_base: false })
    }
  })

  const renderCell = (loc, d) => {
    const key  = cellKey(loc.location_id, d.value)
    const own  = parMap[loc.location_id]?.[dayKey(d.value)]
    const def  = d.value != null ? parMap[loc.location_id]?.default : null

    if (edit?.key === key) {
      return (
        <div className="par-edit">
          <NumericInput
            className="par-qty-input"
            placeholder="qty"
            value={edit.qty ?? ''}
            autoFocus
            onChange={e => setEdit(x => ({ ...x, qty: e.target.value }))}
            onKeyDown={e => {
              if (e.key === 'Enter')  handleSave()
              if (e.key === 'Escape') { e.stopPropagation(); setEdit(null) }
            }}
          />
          <select className="par-unit-select" value={edit.unit_id}
            onChange={e => setEdit(x => ({ ...x, unit_id: e.target.value }))}>
            {unitOptions.map(u => (
              <option key={u.id} value={u.id}>{u.name}{u.is_base ? ' (base)' : ''}</option>
            ))}
          </select>
          <div className="par-edit-actions">
            <button className="par-save-btn" disabled={saving} onClick={handleSave}>
              {saving ? '...' : '✓'}
            </button>
            <button className="par-cancel-btn" onClick={() => setEdit(null)}>✕</button>
          </div>
        </div>
      )
    }

    if (own && own.par_qty != null) {
      const hasOverride = own.override_qty != null
      return (
        <div className="par-display" onClick={() => startEdit(loc.location_id, d.value)}
          title={hasOverride && own.override_by ? `Set by ${own.override_by}` : undefined}>
          <span className={`par-qty ${hasOverride ? 'par-overridden' : 'par-recommended'}`}>
            {fmt(own.par_qty)}
          </span>
          <span className="par-unit-label">{own.unit_name}</span>
          {hasOverride && own.recommended_qty != null && (
            <span className="par-rec-hint" title="Recommended">rec: {fmt(own.recommended_qty)}</span>
          )}
          {hasOverride && (
            <button className="par-clear-btn" title="Clear override"
              onClick={e => { e.stopPropagation(); handleClear(own.id) }}>
              ↺
            </button>
          )}
        </div>
      )
    }

    if (def && def.par_qty != null) {
      // Weekday with no par of its own: uses the Default
      return (
        <div className="par-display" style={{ opacity: 0.45 }}
          title="Uses this location's Default par. Click to set a par for this day."
          onClick={() => startEdit(loc.location_id, d.value)}>
          <span className="par-qty par-recommended">{fmt(def.par_qty)}</span>
          <span className="par-unit-label">default</span>
        </div>
      )
    }

    return (
      <div className="par-empty" onClick={() => startEdit(loc.location_id, d.value)}>
        <span className="par-add-hint">+ set</span>
      </div>
    )
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" style={{ maxWidth: '1100px', width: '95vw' }}
        onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2 className="modal-title">Par Levels{data ? ` — ${data.product.name}` : ''}</h2>
            {data && (
              <p className="page-subtitle" style={{ margin: 0 }}>
                Base unit {data.product.base_unit} · click a cell to set · red = set by hand · ↺ clears it
              </p>
            )}
          </div>
          <button className="btn btn-ghost" onClick={onClose}>✕</button>
        </div>

        <div className="modal-body">
          {error && <div className="alert alert-error">{error}</div>}
          {!data && !error && <div className="spinner">Loading par levels...</div>}

          {data && (
            <div className="par-table-wrap">
              <table className="par-table">
                <thead>
                  <tr>
                    <th className="par-product-col">Location</th>
                    {DAYS.map(d => <th key={d.label} className="par-day-col">{d.label}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {data.locations.map(loc => (
                    <tr key={loc.location_id}>
                      <td className="par-product-cell">
                        <span className="par-product-name">{loc.location_name}</span>
                        {loc.vendor_name ? (
                          <span title={loc.vendor_is_location_specific
                              ? 'Vendor item assigned to this location'
                              : "Product's active vendor item (no location assignment)"}>
                            <span className="par-product-unit">
                              {loc.vendor_name}{loc.vendor_code && ` (${loc.vendor_code})`}
                            </span>
                            {loc.vendor_unit && (
                              <span className="par-product-unit">{loc.vendor_unit}</span>
                            )}
                          </span>
                        ) : (
                          <span className="par-product-unit" style={{ color: 'var(--warning)' }}>
                            no vendor item
                          </span>
                        )}
                      </td>
                      {DAYS.map(d => (
                        <td key={d.label} className="par-day-cell">{renderCell(loc, d)}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="modal-footer">
          <button className="btn btn-secondary" onClick={onClose}>Done</button>
        </div>
      </div>
    </div>
  )
}
