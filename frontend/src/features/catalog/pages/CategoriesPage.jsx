import { useState, useEffect, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import axios from 'axios'
import '../../../core/styles/shared-ui.css'
import './AdminListPages.css'

// Admin → Categories. Product categories (Proteins, Produce, Dairy...) used by
// the product list, usage report, par levels and inventory filters. Sort order
// sets the order everywhere they are listed. Categories are never deleted
// (products point at them); one that is off no longer shows in dropdowns.

function CategoryDialog({ category, nextSort, onClose, onSaved }) {
  const isNew = !category.id
  const [form, setForm] = useState({
    name:        category.name || '',
    description: category.description || '',
    sort_order:  category.sort_order ?? nextSort,
    active:      category.active ?? true,
  })
  const [error, setError] = useState(null)
  const [busy,  setBusy]  = useState(false)
  const set = (k) => (e) => setForm(f => ({ ...f, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value }))

  const save = async () => {
    if (!form.name.trim()) return setError('Name is required.')
    if (!/^-?\d+$/.test(String(form.sort_order).trim())) return setError('Sort order must be a whole number.')
    setBusy(true)
    setError(null)
    const body = { ...form, sort_order: parseInt(form.sort_order, 10) }
    try {
      if (isNew) await axios.post('/api/categories', body)
      else       await axios.put(`/api/categories/${category.id}`, body)
      onSaved()
    } catch (e) {
      setError(e.response?.data?.error || 'Could not save the category.')
      setBusy(false)
    }
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{isNew ? 'New Category' : `Edit ${category.name}`}</h2>
          <button className="btn btn-ghost" onClick={onClose}>✕</button>
        </div>
        <div className="modal-body">
          {error && <div className="alert alert-error">{error}</div>}
          <div className="form-row">
            <div className="form-group">
              <label className="form-label">Name *</label>
              <input className="input" value={form.name} onChange={set('name')} autoFocus placeholder="e.g. Produce" />
            </div>
            <div className="form-group">
              <label className="form-label">Sort order</label>
              <input className="input al-code" inputMode="numeric" value={form.sort_order} onChange={set('sort_order')} />
            </div>
          </div>
          <div className="form-group">
            <label className="form-label">Description</label>
            <input className="input" value={form.description} onChange={set('description')} placeholder="Optional" />
          </div>
          {!isNew && (
            <div className="form-group">
              <label className="al-check">
                <input type="checkbox" checked={form.active} onChange={set('active')} />
                Active
              </label>
              {!form.active && category.product_count > 0 && (
                <p className="al-hint">
                  {category.product_count} product{category.product_count === 1 ? '' : 's'} still use this category.
                  They keep it, but it will not be offered in dropdowns.
                </p>
              )}
            </div>
          )}
        </div>
        <div className="modal-footer">
          <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" onClick={save} disabled={busy || !form.name.trim()}>
            {busy ? 'Saving...' : isNew ? 'Create Category' : 'Save'}
          </button>
        </div>
      </div>
    </div>
  )
}

export default function CategoriesPage() {
  const navigate = useNavigate()
  const [categories,   setCategories]   = useState(null)
  const [error,        setError]        = useState(null)
  const [showInactive, setShowInactive] = useState(false)
  const [editing,      setEditing]      = useState(null)   // category object, or {} for new

  const load = useCallback(async () => {
    try {
      setCategories((await axios.get('/api/categories', { params: { include_inactive: true } })).data)
    } catch (e) {
      setError(e.response?.data?.error || 'Could not load the categories.')
    }
  }, [])
  useEffect(() => { load() }, [load])

  const toggleActive = async (c) => {
    if (c.active && c.product_count > 0 &&
        !confirm(`Turn off ${c.name}? ${c.product_count} products use it. They keep it, but it will not show in dropdowns.`)) return
    setError(null)
    try { await axios.put(`/api/categories/${c.id}`, { active: !c.active }); load() }
    catch (e) { setError(e.response?.data?.error || 'That did not work.') }
  }

  const all   = categories || []
  const shown = all.filter(c => showInactive || c.active)
  const inactiveCount = all.filter(c => !c.active).length
  const nextSort = all.length ? Math.max(...all.map(c => c.sort_order || 0)) + 10 : 10

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Categories</h1>
          <p className="page-subtitle">Product categories. Sort order sets the order they are listed in everywhere.</p>
        </div>
        <button className="btn btn-primary" onClick={() => setEditing({})}>+ New Category</button>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <div className="filter-bar">
        <label className="filter-toggle">
          <input type="checkbox" checked={showInactive} onChange={e => setShowInactive(e.target.checked)} />
          Show inactive{inactiveCount ? ` (${inactiveCount})` : ''}
        </label>
      </div>

      {categories === null ? <div className="spinner">Loading...</div> : shown.length === 0 ? (
        <div className="page-empty"><p>No categories yet.</p></div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th style={{ width: 70 }}>Sort</th><th>Category</th>
                <th style={{ textAlign: 'right' }}>Products (active)</th><th></th>
              </tr>
            </thead>
            <tbody>
              {shown.map(c => (
                <tr key={c.id} className={c.active ? '' : 'al-inactive'}>
                  <td className="al-code">{c.sort_order}</td>
                  <td>
                    <span className="al-name">{c.name}</span>
                    {!c.active && <span className="al-badges"><span className="badge badge-neutral">inactive</span></span>}
                    {c.description && <div className="al-sub">{c.description}</div>}
                  </td>
                  <td className="al-num">
                    <button className="al-count-link" title="Open in Products"
                      onClick={() => navigate(`/products?category_id=${c.id}`)}>
                      {c.product_count} ({c.active_product_count})
                    </button>
                  </td>
                  <td className="al-actions">
                    <button className="btn btn-ghost btn-sm" onClick={() => setEditing(c)}>Edit</button>
                    <button className="btn btn-ghost btn-sm" onClick={() => toggleActive(c)}>
                      {c.active ? 'Turn off' : 'Turn on'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {editing && <CategoryDialog category={editing} nextSort={nextSort} onClose={() => setEditing(null)}
        onSaved={() => { setEditing(null); load() }} />}
    </div>
  )
}
