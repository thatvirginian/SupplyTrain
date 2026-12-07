import { useState, useEffect, useCallback, useMemo } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import axios from 'axios'
import '../../../core/styles/shared-ui.css'
import '../../../core/styles/template-editor.css'

const DAY_NAMES = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
const UNASSIGNED = '__none'

const SORTS = {
  name:      'Name A–Z',
  name_desc: 'Name Z–A',
  store:     'By store',
  updated:   'Recently updated',
  newest:    'Newest',
  items:     'Most items',
}

// Weekday (0 = Sun) of a 'YYYY-MM-DD' start date; a 14 / 28 day repeat always lands on it
function weekdayOf(iso) {
  if (!iso) return null
  const [y, m, d] = String(iso).slice(0, 10).split('-').map(Number)
  return new Date(y, m - 1, d).getDay()
}

// Weekdays an assignment counts on: its checked days, or a repeat's start weekday
function assignmentDays(loc) {
  if (loc.repeat_every) {
    const wd = weekdayOf(loc.start_date)
    return wd == null ? [] : [wd]
  }
  return (loc.days || []).map(Number)
}

function assignmentLabel(loc) {
  if (loc.repeat_every) {
    const wd = weekdayOf(loc.start_date)
    return `Every ${loc.repeat_every} days${wd != null ? ` · ${DAY_NAMES[wd]}` : ''}`
  }
  const days = (loc.days || []).map(Number).sort()
  if (days.length === 7) return 'Every day'
  if (days.length === 0) return 'No days'
  return days.map(d => DAY_NAMES[d]).join(', ')
}

function plural(n, word) {
  const c = Number(n) || 0
  return `${c} ${word}${c === 1 ? '' : 's'}`
}

function storeLabel(loc) {
  return loc.abbreviation || loc.location_name || 'Store'
}

export default function OrderTemplateListPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()

  // Filters live in the URL so they survive opening a template and coming back
  const status = params.get('status') || 'active'      // 'active' | 'inactive' | 'all'
  const search = params.get('q') || ''
  const store  = params.get('store') || ''             // location_id, UNASSIGNED, or ''
  const day    = params.get('day') ?? ''               // '0'..'6' or ''
  const type   = params.get('type') || ''              // 'store' | 'commissary' | ''
  const sort   = params.get('sort') || 'name'

  const setParam = (key, value, fallback = '') => {
    setParams(p => {
      const next = new URLSearchParams(p)
      if (value === fallback || value === '' || value == null) next.delete(key)
      else next.set(key, value)
      return next
    }, { replace: true })
  }

  const [templates, setTemplates] = useState([])
  const [loading,   setLoading]   = useState(true)
  const [error,     setError]     = useState(null)

  // Create modal
  const [showCreate,  setShowCreate]  = useState(false)
  const [creating,    setCreating]    = useState(false)
  const [createForm,  setCreateForm]  = useState({ name: '', notes: '' })
  const [createError, setCreateError] = useState(null)

  // Load everything once (active and inactive); all filtering is done here
  const fetchTemplates = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await axios.get('/api/sheet-templates', { params: { show_inactive: 'true' } })
      setTemplates(res.data || [])
    } catch (e) {
      setError('Failed to load templates.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { fetchTemplates() }, [fetchTemplates])

  // Stores that appear on any template, for the Store filter
  const stores = useMemo(() => {
    const byId = new Map()
    templates.forEach(t => (t.locations || []).forEach(l => {
      if (!byId.has(l.location_id)) byId.set(l.location_id, l)
    }))
    return [...byId.values()].sort((a, b) => storeLabel(a).localeCompare(storeLabel(b)))
  }, [templates])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return templates.filter(t => {
      if (status === 'active'   && !t.active) return false
      if (status === 'inactive' &&  t.active) return false
      if (type === 'commissary' && !t.is_commissary) return false
      if (type === 'store'      &&  t.is_commissary) return false
      if (q && !`${t.name} ${t.notes || ''}`.toLowerCase().includes(q)) return false

      const locs = t.locations || []
      if (store === UNASSIGNED) {
        if (locs.length) return false
      } else if (store) {
        const mine = locs.filter(l => l.location_id === store)
        if (!mine.length) return false
        if (day !== '' && !mine.some(l => assignmentDays(l).includes(Number(day)))) return false
        return true
      }
      if (day !== '' && !locs.some(l => assignmentDays(l).includes(Number(day)))) return false
      return true
    })
  }, [templates, status, type, search, store, day])

  const sorted = useMemo(() => {
    const list = [...filtered]
    const byName = (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true })
    switch (sort) {
      case 'name_desc': return list.sort((a, b) => byName(b, a))
      case 'updated':   return list.sort((a, b) => String(b.updated_at || b.created_at || '').localeCompare(String(a.updated_at || a.created_at || '')))
      case 'newest':    return list.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')) || b.id - a.id)
      case 'items':     return list.sort((a, b) => (b.item_count || 0) - (a.item_count || 0) || byName(a, b))
      default:          return list.sort(byName)
    }
  }, [filtered, sort])

  // "By store": one group per store (a template used by two stores shows under both)
  const groups = useMemo(() => {
    if (sort !== 'store') return null
    const map = new Map()
    sorted.forEach(t => {
      const locs = (t.locations || []).filter(l => !store || store === UNASSIGNED || l.location_id === store)
      if (!locs.length) {
        if (!map.has(UNASSIGNED)) map.set(UNASSIGNED, { label: 'Not assigned', items: [] })
        map.get(UNASSIGNED).items.push(t)
      }
      locs.forEach(l => {
        if (!map.has(l.location_id)) map.set(l.location_id, { label: l.location_name || storeLabel(l), abbr: storeLabel(l), items: [] })
        map.get(l.location_id).items.push(t)
      })
    })
    return [...map.entries()]
      .sort(([ka, a], [kb, b]) => (ka === UNASSIGNED) - (kb === UNASSIGNED) || a.label.localeCompare(b.label))
      .map(([key, g]) => ({ key, ...g }))
  }, [sorted, sort, store])

  const filtersOn = search || store || day !== '' || type || status !== 'active'
  const clearFilters = () => setParams(p => {
    const next = new URLSearchParams()
    if (p.get('sort')) next.set('sort', p.get('sort'))
    return next
  }, { replace: true })

  const handleCreate = async () => {
    if (!createForm.name.trim()) return
    setCreating(true)
    setCreateError(null)
    try {
      const res = await axios.post('/api/sheet-templates', createForm)
      setShowCreate(false)
      setCreateForm({ name: '', notes: '' })
      navigate(`/sheet-templates/${res.data.id}`)
    } catch (e) {
      setCreateError(e.response?.data?.error || 'Failed to create template.')
    } finally {
      setCreating(false)
    }
  }

  const renderCard = (t, onlyStore) => {
    const locs = (t.locations || []).filter(l => !onlyStore || l.location_id === onlyStore)
    return (
      <div key={`${onlyStore || ''}-${t.id}`} className="template-card"
        onClick={() => navigate(`/sheet-templates/${t.id}`)}>
        <div className="template-card-header">
          <span className="template-name">{t.name}</span>
          <span className={`badge ${t.active ? 'badge-success' : 'badge-neutral'}`}>
            {t.active ? 'Active' : 'Inactive'}
          </span>
        </div>
        <div className="template-meta">
          <span>{plural(t.section_count, 'section')}</span>
          <span>·</span>
          <span>{plural(t.item_count, 'item')}</span>
          <span>·</span>
          <span>{plural(t.location_count, 'location')}</span>
          {t.is_commissary && <><span>·</span><span>Commissary</span></>}
        </div>
        {locs.length > 0 && (
          <div className="template-stores">
            {locs.map(l => (
              <span key={l.location_id} className="template-store-chip"
                title={`${l.location_name}: ${assignmentLabel(l)}`}>
                <strong>{storeLabel(l)}</strong> {assignmentLabel(l)}
              </span>
            ))}
          </div>
        )}
        {t.notes && (
          <p className="template-notes">{t.notes}</p>
        )}
      </div>
    )
  }

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Order Sheet Templates</h1>
          <p className="page-subtitle">
            {loading ? 'Loading…' : filtersOn
              ? `${sorted.length} of ${templates.length} templates`
              : `${sorted.length} templates`}
          </p>
        </div>
        <button className="btn btn-primary" onClick={() => setShowCreate(true)}>
          + New Template
        </button>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      {/* Filter bar */}
      <div className="filter-bar">
        <input
          className="input filter-search"
          placeholder="Search templates…"
          value={search}
          onChange={e => setParam('q', e.target.value)}
        />

        <select className="input filter-select" value={store} onChange={e => setParam('store', e.target.value)}
          aria-label="Store">
          <option value="">All stores</option>
          {stores.map(l => (
            <option key={l.location_id} value={l.location_id}>
              {l.location_name}{l.abbreviation ? ` (${l.abbreviation})` : ''}
            </option>
          ))}
          <option value={UNASSIGNED}>Not assigned</option>
        </select>

        <select className="input filter-select" value={day} onChange={e => setParam('day', e.target.value)}
          aria-label="Day" disabled={store === UNASSIGNED}>
          <option value="">Any day</option>
          {DAY_NAMES.map((d, i) => <option key={d} value={String(i)}>{d}</option>)}
        </select>

        <select className="input filter-select" value={type} onChange={e => setParam('type', e.target.value)}
          aria-label="Type">
          <option value="">All types</option>
          <option value="store">Store templates</option>
          <option value="commissary">Commissary templates</option>
        </select>

        <div className="btn-group">
          {['active', 'inactive', 'all'].map(f => (
            <button
              key={f}
              className={`btn btn-sm ${status === f ? 'btn-primary' : 'btn-secondary'}`}
              onClick={() => setParam('status', f, 'active')}
            >
              {f.charAt(0).toUpperCase() + f.slice(1)}
            </button>
          ))}
        </div>

        <select className="input filter-select" value={sort} onChange={e => setParam('sort', e.target.value, 'name')}
          aria-label="Sort">
          {Object.entries(SORTS).map(([k, label]) => <option key={k} value={k}>Sort: {label}</option>)}
        </select>

        {filtersOn && (
          <button className="btn btn-ghost btn-sm" onClick={clearFilters}>Clear filters</button>
        )}
      </div>

      {loading ? (
        <div className="spinner">Loading templates...</div>
      ) : templates.length === 0 ? (
        <div className="card" style={{ padding: '2rem', textAlign: 'center', color: 'var(--text-muted)' }}>
          No templates yet. Create one to get started.
        </div>
      ) : sorted.length === 0 ? (
        <div className="card" style={{ padding: '2rem', textAlign: 'center', color: 'var(--text-muted)' }}>
          No templates match these filters.{' '}
          <button className="btn btn-ghost btn-sm" onClick={clearFilters}>Clear filters</button>
        </div>
      ) : groups ? (
        <div className="template-groups">
          {groups.map(g => (
            <section key={g.key} className="template-group">
              <h2 className="template-group-title">
                {g.label}{g.abbr && g.abbr !== g.label ? <span> · {g.abbr}</span> : null}
                <span className="template-group-count">{g.items.length}</span>
              </h2>
              <div className="template-grid">
                {g.items.map(t => renderCard(t, g.key === UNASSIGNED ? null : g.key))}
              </div>
            </section>
          ))}
        </div>
      ) : (
        <div className="template-grid">
          {sorted.map(t => renderCard(t, store && store !== UNASSIGNED ? store : null))}
        </div>
      )}

      {/* Create Modal */}
      {showCreate && (
        <div className="modal-overlay" onClick={() => { setShowCreate(false); setCreateError(null) }}>
          <div className="modal" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <h2 className="modal-title">New Template</h2>
              <button className="btn btn-ghost" onClick={() => setShowCreate(false)}>✕</button>
            </div>
            <div className="modal-body">
              {createError && <div className="alert alert-error">{createError}</div>}
              <div className="form-group">
                <label className="form-label">Name *</label>
                <input className="input" placeholder="e.g. Morning Count Sheet"
                  value={createForm.name} autoFocus
                  onChange={e => setCreateForm(f => ({ ...f, name: e.target.value }))}
                  onKeyDown={e => e.key === 'Enter' && handleCreate()} />
              </div>
              <div className="form-group">
                <label className="form-label">Notes</label>
                <textarea className="input" rows={2} placeholder="Optional description"
                  value={createForm.notes}
                  onChange={e => setCreateForm(f => ({ ...f, notes: e.target.value }))} />
              </div>
            </div>
            <div className="modal-footer">
              <button className="btn btn-secondary" onClick={() => setShowCreate(false)}>Cancel</button>
              <button className="btn btn-primary" onClick={handleCreate}
                disabled={creating || !createForm.name.trim()}>
                {creating ? 'Creating...' : 'Create Template'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
