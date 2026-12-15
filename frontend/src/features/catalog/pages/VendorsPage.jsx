import { useState, useEffect, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import axios from 'axios'
import '../../../core/styles/shared-ui.css'
import './AdminListPages.css'

// Admin → Vendors. Add and edit vendors, and turn them off. Vendors are never
// deleted (vendor items and orders point at them); a vendor that is off no
// longer shows in any dropdown.

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`

// "Still in use" text for the turn-off warning
function usageWarning(v) {
  const parts = []
  if (v.ordered_product_count) parts.push(`${plural(v.ordered_product_count, 'product')} ordered from it at ${plural(v.location_count, 'location')}`)
  else if (v.in_use_item_count) parts.push(`${plural(v.in_use_item_count, 'item')} assigned to ${plural(v.location_count, 'location')}`)
  if (v.default_item_count) parts.push(`${plural(v.default_item_count, 'default item')}`)
  return `It still has ${parts.join(' and ')}.`
}

// A count that opens the matching list; 0 is shown plain
function CountLink({ n, title, to, navigate }) {
  if (!n) return <span className="al-zero">0</span>
  return <button className="al-count-link" title={title} onClick={() => navigate(to)}>{n}</button>
}

const EMPTY = { name: '', external_id: '', central_id: '', is_commissary: false, notes: '', active: true,
                commissary_location_id: '' }

function VendorDialog({ vendor, onClose, onSaved }) {
  const isNew = !vendor.id
  const [form,  setForm]  = useState({ ...EMPTY, ...vendor,
    external_id: vendor.external_id || '', central_id: vendor.central_id || '', notes: vendor.notes || '',
    commissary_location_id: vendor.commissary_location_id || '' })
  // Commissary locations (Toast locations flagged commissary): a commissary
  // vendor IS one of them; its storage areas are where its items are picked from
  const [commLocations, setCommLocations] = useState([])
  useEffect(() => {
    axios.get('/api/locations')
      .then(res => setCommLocations((res.data || []).filter(l => l.is_commissary)))
      .catch(() => setCommLocations([]))
  }, [])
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
      const link = form.is_commissary ? (form.commissary_location_id || '') : ''
      if (isNew) {
        const res = await axios.post('/api/vendors', body)
        if (link) await axios.put(`/api/vendors/${res.data.id}`, { commissary_location_id: link })
      } else {
        await axios.put(`/api/vendors/${vendor.id}`, { ...body, commissary_location_id: link })
      }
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
          {form.is_commissary && (
            <div className="form-group">
              <label className="form-label" htmlFor="vendor-comm-loc">Commissary location</label>
              <select id="vendor-comm-loc" className="input" value={form.commissary_location_id}
                onChange={set('commissary_location_id')}>
                <option value="">Not linked</option>
                {commLocations.map(l => <option key={l.store_guid} value={l.store_guid}>{l.location_name}</option>)}
              </select>
              <p className="al-hint">
                Which commissary this vendor is. Its storage areas (Main, the marts…) are where this
                vendor's items are picked from. One vendor per commissary.
              </p>
            </div>
          )}
          {!isNew && (
            <div className="form-group">
              <label className="al-check">
                <input type="checkbox" checked={form.active} onChange={set('active')} />
                Active
              </label>
              {!form.active && (vendor.in_use_item_count > 0 || vendor.default_item_count > 0) && (
                <p className="al-hint">{usageWarning(vendor)} Turning it off only hides it from dropdowns; ordering keeps using its items.</p>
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
    if (v.active && (v.in_use_item_count > 0 || v.default_item_count > 0) &&
        !confirm(`Turn off ${v.name}? ${usageWarning(v)} It will no longer show in dropdowns; ordering keeps using its items.`)) return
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

      <p className="al-hint al-legend">
        <b>Products ordered</b>: products a location has assigned to this vendor (on the product page).
        <b>Assigned</b>: the vendor items those assignments use. <b>Default</b>: the product's active item, ordered
        for any location with no assignment of its own. Click a number to see the list.
      </p>

      {vendors === null ? <div className="spinner">Loading...</div> : shown.length === 0 ? (
        <div className="page-empty"><p>No vendors match.</p></div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Vendor</th>
                <th className="al-num" title="Products a location has assigned to one of this vendor's items">Products ordered</th>
                <th className="al-num" title="This vendor's items that a location has assigned">Assigned</th>
                <th className="al-num" title="Active items: ordered for a location with no assignment of its own">Default</th>
                <th className="al-num" title="Every item from this vendor, any status">All items</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {shown.map(v => (
                <tr key={v.id} className={v.active ? '' : 'al-inactive'}>
                  <td>
                    <span className="al-name">{v.name}</span>
                    <span className="al-badges">
                      {v.is_commissary && <span className="badge badge-info">commissary</span>}
                      {v.is_commissary && v.commissary_location_name && (
                        <span className="al-sub" style={{ marginLeft: '0.35rem' }}>→ {v.commissary_location_name}</span>
                      )}
                      {!v.active && <span className="badge badge-neutral">inactive</span>}
                    </span>
                    {v.notes && <div className="al-sub">{v.notes}</div>}
                    {(v.external_id || v.central_id) && (
                      <div className="al-sub al-code">
                        {v.external_id && <>ext {v.external_id}</>}
                        {v.external_id && v.central_id && ' · '}
                        {v.central_id && <>central {v.central_id}</>}
                      </div>
                    )}
                  </td>
                  <td className="al-num">
                    <CountLink n={v.ordered_product_count} navigate={navigate} title="Show the products"
                      to={`/products?ordered_from=${v.id}`} />
                    {v.location_count > 0 && <div className="al-sub">{plural(v.location_count, 'location')}</div>}
                  </td>
                  <td className="al-num">
                    <CountLink n={v.in_use_item_count} navigate={navigate} title="Show the assigned items"
                      to={`/vendor-items?vendor_id=${v.id}&assigned=true&status=all`} />
                  </td>
                  <td className="al-num">
                    <CountLink n={v.default_item_count} navigate={navigate} title="Show the default (active) items"
                      to={`/vendor-items?vendor_id=${v.id}&linked=true`} />
                  </td>
                  <td className="al-num">
                    <CountLink n={v.item_count} navigate={navigate} title="Show every item"
                      to={`/vendor-items?vendor_id=${v.id}&status=all`} />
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
