// =============================================================================
// features/recipes/pages/RecipeListPage.jsx          URL: /recipes   (admins)
// =============================================================================
// Every recipe: search by name, filter by tag, "makes a product" (commissary
// recipes), "needs fixing" (lines the import could not use). Click a recipe to
// open its editor. "New recipe" asks for a name and a yield, then opens it.
// Data: GET /api/recipes, GET /api/recipes/tags, GET /api/units, POST /api/recipes
// =============================================================================
import { useState, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import axios from 'axios'
import { useDebounce } from '../../../core/hooks/useDebounce.js'
import '../../../core/styles/shared-ui.css'
import './RecipesPage.css'

const errText = (e) => e.response?.data?.error || 'Something went wrong.'
const num = (v) => (v === null || v === undefined) ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: 3 })

function NewRecipeModal({ onClose, onCreated }) {
  const [units, setUnits] = useState([])
  const [form, setForm] = useState({ name: '', yield_qty: '1', yield_unit_id: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  useEffect(() => { axios.get('/api/units').then(r => setUnits(r.data)).catch(() => {}) }, [])

  const create = async () => {
    setBusy(true); setError(null)
    try {
      const r = await axios.post('/api/recipes', {
        name: form.name.trim(), yield_qty: Number(form.yield_qty), yield_unit_id: Number(form.yield_unit_id), lines: [],
      })
      onCreated(r.data.id)
    } catch (e) {
      setError([errText(e), ...(e.response?.data?.errors || [])].join(' '))
      setBusy(false)
    }
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">New recipe</h2>
          <button className="btn btn-ghost" onClick={onClose}>✕</button>
        </div>
        <div className="modal-body">
          {error && <div className="alert alert-error">{error}</div>}
          <div className="form-group">
            <label className="form-label">Name *</label>
            <input className="input" value={form.name} autoFocus placeholder="e.g. Red Chile Sauce"
              onChange={e => setForm({ ...form, name: e.target.value })} />
          </div>
          <div className="form-row">
            <div className="form-group">
              <label className="form-label">Makes (yield) *</label>
              <input className="input" inputMode="decimal" value={form.yield_qty}
                onChange={e => setForm({ ...form, yield_qty: e.target.value.replace(/[^0-9.]/g, '') })} />
            </div>
            <div className="form-group">
              <label className="form-label">Unit *</label>
              <select className="input" value={form.yield_unit_id} onChange={e => setForm({ ...form, yield_unit_id: e.target.value })}>
                <option value="">Pick a unit…</option>
                {units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
              </select>
            </div>
          </div>
          <p className="rc-help">The recipe opens as a draft: add its lines, then publish it.</p>
        </div>
        <div className="modal-footer">
          <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" onClick={create}
            disabled={busy || !form.name.trim() || !(Number(form.yield_qty) > 0) || !form.yield_unit_id}>
            {busy ? 'Creating…' : 'Create recipe'}
          </button>
        </div>
      </div>
    </div>
  )
}

export default function RecipeListPage() {
  const navigate = useNavigate()
  const [search, setSearch] = useState('')
  const debounced = useDebounce(search, 300)
  const [tag, setTag] = useState('')
  const [tags, setTags] = useState([])
  const [show, setShow] = useState('all')        // all | makes | fix | draft | inactive
  const [recipes, setRecipes] = useState(null)
  const [error, setError] = useState(null)
  const [creating, setCreating] = useState(false)

  useEffect(() => { axios.get('/api/recipes/tags').then(r => setTags(r.data.tags)).catch(() => {}) }, [])

  useEffect(() => {
    axios.get('/api/recipes', { params: { q: debounced || undefined, tag: tag || undefined } })
      .then(r => { setRecipes(r.data.recipes); setError(null) })
      .catch(e => setError(errText(e)))
  }, [debounced, tag])

  const rows = (recipes || []).filter(r => {
    if (show === 'inactive') return !r.active
    if (!r.active) return false
    if (show === 'makes') return !!r.makes_product_id
    if (show === 'fix') return r.lines_to_fix > 0
    if (show === 'draft') return r.has_draft
    return true
  })

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Recipes</h1>
          <p className="page-subtitle">Sauces, prep and what the commissary makes. Toast mappings and other recipes use them.</p>
        </div>
        <button className="btn btn-primary" onClick={() => setCreating(true)}>New recipe</button>
      </div>

      <div className="filter-bar">
        <input className="input filter-search" placeholder="Search recipes…" value={search} onChange={e => setSearch(e.target.value)} />
        <select className="input filter-select" value={tag} onChange={e => setTag(e.target.value)}>
          <option value="">All tags</option>
          {tags.map(t => <option key={t.tag} value={t.tag}>{t.tag} ({t.recipes})</option>)}
        </select>
        <select className="input filter-select" value={show} onChange={e => setShow(e.target.value)}>
          <option value="all">All active recipes</option>
          <option value="makes">Makes a product (commissary)</option>
          <option value="fix">Has lines to fix</option>
          <option value="draft">Has an unpublished draft</option>
          <option value="inactive">Inactive</option>
        </select>
        {recipes && <span className="rc-muted">{rows.length} recipe{rows.length === 1 ? '' : 's'}</span>}
      </div>

      {error && <div className="alert alert-error">{error}</div>}
      {!recipes && !error && <p className="rc-muted">Loading…</p>}
      {recipes && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Recipe</th><th className="rc-num">Makes</th><th className="rc-num">Lines</th><th>Makes product</th><th>Used by</th><th /></tr>
            </thead>
            <tbody>
              {rows.map(r => (
                <tr key={r.id} className="row-link" onClick={() => navigate(`/recipes/${r.id}`)}>
                  <td>
                    {r.name}
                    {r.tags?.length > 0 && <span className="rc-tags">{r.tags.map(t => <span key={t} className="rc-tag">{t}</span>)}</span>}
                  </td>
                  <td className="rc-num">{r.version_id ? `${num(r.yield_qty)} ${r.yield_unit}` : '—'}</td>
                  <td className="rc-num">{r.version_id ? r.line_count : '—'}</td>
                  <td>{r.makes_product || ''}</td>
                  <td className="rc-muted">
                    {[r.mapping_count ? `${r.mapping_count} mapping${r.mapping_count === 1 ? '' : 's'}` : null,
                      r.used_by_recipes ? `${r.used_by_recipes} recipe${r.used_by_recipes === 1 ? '' : 's'}` : null].filter(Boolean).join(' · ')}
                  </td>
                  <td className="rc-badges">
                    {!r.version_id && <span className="badge badge-neutral">not published</span>}
                    {r.has_draft && r.version_id && <span className="badge badge-neutral">draft</span>}
                    {r.lines_to_fix > 0 && <span className="rc-fix">{r.lines_to_fix} to fix</span>}
                    {!r.active && <span className="badge badge-neutral">inactive</span>}
                  </td>
                </tr>
              ))}
              {rows.length === 0 && <tr><td colSpan={6} className="rc-muted">No recipes here.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {creating && <NewRecipeModal onClose={() => setCreating(false)} onCreated={id => navigate(`/recipes/${id}`)} />}
    </div>
  )
}
