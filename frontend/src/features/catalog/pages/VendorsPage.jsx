import { useState, useEffect, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import axios from 'axios'
import '../../../core/styles/shared-ui.css'
import './AdminListPages.css'

// Admin → Vendors. Add and edit vendors, and turn them off. Vendors are never
// deleted (vendor items and orders point at them); a vendor that is off no
// longer shows in any dropdown.

const EMPTY = { name: '', external_id: '', central_id: '', is_commissary: false, notes: '', active: true }

function VendorDialog({ vendor, onClose, onSaved }) {
  const isNew = !vendor.id
  const [form,  setForm]  = useState({ ...EMPTY, ...vendor,
    external_id: vendor.external_id || '', central_id: vendor.central_id || '', notes: vendor.notes || '' })
  const [error, setError] = useState(null)
  const [busy,  setBusy]  = useState(false)
  const set = (k) => (e) => setForm(f => ({ ...f, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value }))

  const save = async () => {
    if (!form.name.trim()) return setError('Name is required.')
    setBusy(true)
    setError(null)
    const body = {
      name: form.name, external_id: form.external_id, central_id: form.central_id,
      is_commissary: form.is_commissary, notes: form.notes, active: form.active,
    }
    try {
      if (isNew) await axios.post('/api/vendors', body)
      else       await axios.put(`/api/vendors/${vendor.id}`, body)
      onSaved()
    } catch (e) {
      setError(e.response?.data?.error || 'Could not save the vendor.')
      setBusy(false)
    }
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{isNew ? 'New Vendor' : `Edit ${vendor.name}`}</h2>
          <button className="btn btn-ghost" onClick={onClose}>✕</button>
        </div>
        <div className="modal-body">
          {error && <div className="alert alert-error">{error}</div>}
          <div className="form-group">
            <label className="form-label">Name *</label>
            <input className="input" value={form.name} onChange={set('name')} autoFocus
              placeholder="e.g. Reinhart" />
          </div>
          <div className="form-row">
            <div className="form-group">
              <label className="form-label">External ID</label>
              <input className="input al-code" value={form.external_id} onChange={set('external_id')} placeholder="Optional" />
            </div>
            <div className="form-group">
              <label className="form-label">Central ID</label>
              <input className="input al-code" value={form.central_id} onChange={set('central_id')} placeholder="Optional" />
            </div>
          </div>
          <div className="form-group">
            <label className="form-label">Notes</label>
            <input className="input" value={form.notes} onChange={set('notes')} placeholder="Optional" />
          </div>
          <div className="form-group">
            <label className="al-check">
              <input type="checkbox" checked={form.is_commissary} onChange={set('is_commissary')} />
              Commissary vendor
            </label>
            <p className="al-hint">Orders to a commissary vendor go to the commissary to accept and ship.</p>
          </div>
          {!isNew && (
            <div className="form-group">
              <label className="al-check">
                <input type="checkbox" checked={form.active} onChange={set('active')} />
                Active
              </label>
              {!form.active && vendor.active_item_count > 0 && (
                <p className="al-hint">
                  This vendor still has {vendor.active_item_count} active vendor item
                  {vendor.active_item_count === 1 ? '' : 's'}. Turning it off hides it from dropdowns; its items stay as they are.
                </p>
              )}
            </div>
          )}
        </div>
        <div className="modal-footer">
          <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" onClick={save} disabled={busy || !form.name.trim()}>
            {busy ? 'Saving...' : isNew ? 'Create Vendor' : 'Save'}
          </button>
        </div>
      </div>
    </div>
  )
}

export default function VendorsPage() {
  const navigate = useNavigate()
  const [vendors,      setVendors]      = useState(null)
  const [error,        setError]        = useState(null)
  const [search,       setSearch]       = useState('')
  const [showInactive, setShowInactive] = useState(false)
  const [kind,         setKind]         = useState('')     // '', 'commissary', 'outside'
  const [editing,      setEditing]      = useState(null)   // vendor object, or {} for new

  const load = useCallback(async () => {
    try {
      setVendors((await axios.get('/api/vendors', { params: { include_inactive: true } })).data)
    } catch (e) {
      setError(e.response?.data?.error || 'Could not load the vendors.')
    }
  }, [])
  useEffect(() => { load() }, [load])

  const toggleActive = async (v) => {
    if (v.active && v.active_item_count > 0 &&
        !confirm(`Turn off ${v.name}? It has ${v.active_item_count} active vendor items. It will no longer show in dropdowns.`)) return
    setError(null)
    try { await axios.put(`/api/vendors/${v.id}`, { active: !v.active }); load() }
    catch (e) { setError(e.response?.data?.error || 'That did not work.') }
  }

  const q = search.trim().toLowerCase()
  const shown = (vendors || []).filter(v =>
    (showInactive || v.active) &&
    (!kind || (kind === 'commissary') === v.is_commissary) &&
    (!q || v.name.toLowerCase().includes(q) || (v.external_id || '').toLowerCase().includes(q)
        || (v.central_id || '').toLowerCase().includes(q)))
  const inactiveCount = (vendors || []).filter(v => !v.active).length

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Vendors</h1>
          <p className="page-subtitle">Who products are ordered from. Turn a vendor off instead of deleting it.</p>
        </div>
        <button className="btn btn-primary" onClick={() => setEditing({})}>+ New Vendor</button>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <div className="filter-bar">
        <input className="input filter-search" placeholder="Search name or ID..." value={search}
          onChange={e => setSearch(e.target.value)} />
        <select className="input filter-select" value={kind} onChange={e => setKind(e.target.value)}>
          <option value="">All vendors</option>
          <option value="outside">Outside vendors</option>
          <option value="commissary">Commissary vendors</option>
        </select>
        <label className="filter-toggle">
          <input type="checkbox" checked={showInactive} onChange={e => setShowInactive(e.target.checked)} />
          Show inactive{inactiveCount ? ` (${inactiveCount})` : ''}
        </label>
      </div>

      {vendors === null ? <div className="spinner">Loading...</div> : shown.length === 0 ? (
        <div className="page-empty"><p>No vendors match.</p></div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Vendor</th><th>External ID</th><th>Central ID</th>
                <th style={{ textAlign: 'right' }}>Items (active)</th><th></th>
              </tr>
            </thead>
            <tbody>
              {shown.map(v => (
                <tr key={v.id} className={v.active ? '' : 'al-inactive'}>
                  <td>
                    <span className="al-name">{v.name}</span>
                    <span className="al-badges">
                      {v.is_commissary && <span className="badge badge-info">commissary</span>}
                      {!v.active && <span className="badge badge-neutral">inactive</span>}
                    </span>
                    {v.notes && <div className="al-sub">{v.notes}</div>}
                  </td>
                  <td className="al-code">{v.external_id || '—'}</td>
                  <td className="al-code">{v.central_id || '—'}</td>
                  <td className="al-num">
                    <button className="al-count-link" title="Open in Vendor Items"
                      onClick={() => navigate(`/vendor-items?vendor_id=${v.id}`)}>
                      {v.item_count} ({v.active_item_count})
                    </button>
                  </td>
                  <td className="al-actions">
                    <button className="btn btn-ghost btn-sm" onClick={() => setEditing(v)}>Edit</button>
                    <button className="btn btn-ghost btn-sm" onClick={() => toggleActive(v)}>
                      {v.active ? 'Turn off' : 'Turn on'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {editing && <VendorDialog vendor={editing} onClose={() => setEditing(null)}
        onSaved={() => { setEditing(null); load() }} />}
    </div>
  )
}
