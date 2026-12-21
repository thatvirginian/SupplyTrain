import { useState, useEffect, useCallback } from 'react'
import axios from 'axios'
import '../../../core/styles/shared-ui.css'
import './AdminListPages.css'

// Admin → Units. Global units of measure (lb, oz, case, each...). Units that
// belong to one product are made on that product's page instead.
// Units are never deleted (products, vendor items, conversions and past orders
// point at them). One that is off no longer shows in dropdowns or unit pickers.
// A unit that is still an active product's base unit cannot be turned off.

const TYPES = [
  { value: 'weight', label: 'Weight' },
  { value: 'volume', label: 'Volume' },
  { value: 'count',  label: 'Count' },
  { value: 'order',  label: 'Order (case, bag...)' },
]
const typeLabel = (t) => TYPES.find(x => x.value === t)?.label.split(' ')[0] || t

function usageText(u) {
  const parts = []
  if (u.base_product_count)      parts.push(`base unit of ${u.base_product_count} product${u.base_product_count === 1 ? '' : 's'}`)
  if (u.inventory_product_count) parts.push(`inventory unit of ${u.inventory_product_count}`)
  if (u.vendor_item_count)       parts.push(`order unit of ${u.vendor_item_count} vendor item${u.vendor_item_count === 1 ? '' : 's'}`)
  if (u.conversion_count)        parts.push(`${u.conversion_count} conversion${u.conversion_count === 1 ? '' : 's'}`)
  return parts.join(' · ')
}

function UnitDialog({ unit, onClose, onSaved }) {
  const isNew = !unit.id
  const [form, setForm] = useState({
    name:      unit.name || '',
    display:   unit.display || '',
    abbreviation: unit.abbreviation || '',
    unit_type: unit.unit_type || '',
    active:    unit.active ?? true,
  })
  const [error, setError] = useState(null)
  const [busy,  setBusy]  = useState(false)
  const set = (k) => (e) => setForm(f => ({ ...f, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value }))
  const canSave = form.name.trim() && form.unit_type

  const save = async () => {
    if (!canSave) return setError('Name and type are required.')
    setBusy(true)
    setError(null)
    try {
      if (isNew) await axios.post('/api/units', form)
      else       await axios.put(`/api/units/${unit.id}`, form)
      onSaved()
    } catch (e) {
      setError(e.response?.data?.error || 'Could not save the unit.')
      setBusy(false)
    }
  }

  const blockOff = !isNew && unit.active_base_product_count > 0

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{isNew ? 'New Unit' : `Edit ${unit.name}`}</h2>
          <button className="btn btn-ghost" onClick={onClose}>✕</button>
        </div>
        <div className="modal-body">
          {error && <div className="alert alert-error">{error}</div>}
          <div className="form-row">
            <div className="form-group">
              <label className="form-label">Name (short) *</label>
              <input className="input al-code" value={form.name} onChange={set('name')} autoFocus
                maxLength={32} placeholder="e.g. lb" />
            </div>
            <div className="form-group">
              <label className="form-label">Display name</label>
              <input className="input" value={form.display} onChange={set('display')}
                maxLength={64} placeholder="e.g. Pound" />
            </div>
          </div>
          <div className="form-group">
            <label className="form-label">Abbreviation (up to 4)</label>
            <input className="input al-code" value={form.abbreviation} onChange={set('abbreviation')}
              maxLength={4} placeholder="e.g. cont" style={{ maxWidth: 120 }} />
            <p className="al-hint">Used where space is tight, like the order printout. Empty = the name, cut to 4 letters.</p>
          </div>
          <div className="form-group">
            <label className="form-label">Type *</label>
            <select className="input" value={form.unit_type} onChange={set('unit_type')}>
              <option value="">Select type...</option>
              {TYPES.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
            </select>
          </div>
          {isNew && (
            <p className="al-hint">
              A new unit has no conversions yet. Add them on each product's page (how many base units are in one).
            </p>
          )}
          {!isNew && (
            <div className="form-group">
              <label className="al-check">
                <input type="checkbox" checked={form.active} onChange={set('active')}
                  disabled={blockOff && form.active} />
                Active
              </label>
              {blockOff && (
                <p className="al-hint">
                  Can't turn off: {unit.active_base_product_count} active product
                  {unit.active_base_product_count === 1 ? ' uses' : 's use'} it as the base unit. Change those first.
                </p>
              )}
              {!form.active && !blockOff && usageText(unit) && (
                <p className="al-hint">Still used as: {usageText(unit)}. Those keep it; it just stops showing in dropdowns.</p>
              )}
            </div>
          )}
        </div>
        <div className="modal-footer">
          <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" onClick={save} disabled={busy || !canSave}>
            {busy ? 'Saving...' : isNew ? 'Create Unit' : 'Save'}
          </button>
        </div>
      </div>
    </div>
  )
}

export default function UnitsPage() {
  const [units,        setUnits]        = useState(null)
  const [error,        setError]        = useState(null)
  const [search,       setSearch]       = useState('')
  const [type,         setType]         = useState('')
  const [showInactive, setShowInactive] = useState(false)
  const [editing,      setEditing]      = useState(null)   // unit object, or {} for new

  const load = useCallback(async () => {
    try {
      setUnits((await axios.get('/api/units', { params: { include_inactive: true } })).data)
    } catch (e) {
      setError(e.response?.data?.error || 'Could not load the units.')
    }
  }, [])
  useEffect(() => { load() }, [load])

  const toggleActive = async (u) => {
    if (u.active && usageText(u) &&
        !confirm(`Turn off ${u.name}? Still used as: ${usageText(u)}. It will no longer show in dropdowns.`)) return
    setError(null)
    try { await axios.put(`/api/units/${u.id}`, { active: !u.active }); load() }
    catch (e) { setError(e.response?.data?.error || 'That did not work.') }
  }

  const q = search.trim().toLowerCase()
  const all = units || []
  const shown = all.filter(u =>
    (showInactive || u.active) && (!type || u.unit_type === type) &&
    (!q || u.name.toLowerCase().includes(q) || (u.display || '').toLowerCase().includes(q)))
  const inactiveCount = all.filter(u => !u.active).length

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Units</h1>
          <p className="page-subtitle">Units of measure everyone can use. Units for one product only are made on its product page.</p>
        </div>
        <button className="btn btn-primary" onClick={() => setEditing({})}>+ New Unit</button>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <div className="filter-bar">
        <input className="input filter-search" placeholder="Search units..." value={search}
          onChange={e => setSearch(e.target.value)} />
        <select className="input filter-select" value={type} onChange={e => setType(e.target.value)}>
          <option value="">All types</option>
          {TYPES.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
        </select>
        <label className="filter-toggle">
          <input type="checkbox" checked={showInactive} onChange={e => setShowInactive(e.target.checked)} />
          Show inactive{inactiveCount ? ` (${inactiveCount})` : ''}
        </label>
      </div>

      {units === null ? <div className="spinner">Loading...</div> : shown.length === 0 ? (
        <div className="page-empty"><p>No units match.</p></div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Unit</th><th>Display name</th><th>Abbr.</th><th>Type</th><th>Used as</th><th></th></tr>
            </thead>
            <tbody>
              {shown.map(u => (
                <tr key={u.id} className={u.active ? '' : 'al-inactive'}>
                  <td>
                    <span className="al-code al-name">{u.name}</span>
                    {!u.active && <span className="al-badges"><span className="badge badge-neutral">inactive</span></span>}
                  </td>
                  <td>{u.display || '—'}</td>
                  <td><span className="al-code">{u.abbreviation || '—'}</span></td>
                  <td><span className="badge badge-neutral">{typeLabel(u.unit_type)}</span></td>
                  <td className="al-sub">{usageText(u) || 'not used yet'}</td>
                  <td className="al-actions">
                    <button className="btn btn-ghost btn-sm" onClick={() => setEditing(u)}>Edit</button>
                    <button className="btn btn-ghost btn-sm" onClick={() => toggleActive(u)}
                      disabled={u.active && u.active_base_product_count > 0}
                      title={u.active && u.active_base_product_count > 0 ? 'Base unit of active products' : undefined}>
                      {u.active ? 'Turn off' : 'Turn on'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {editing && <UnitDialog unit={editing} onClose={() => setEditing(null)}
        onSaved={() => { setEditing(null); load() }} />}
    </div>
  )
}
