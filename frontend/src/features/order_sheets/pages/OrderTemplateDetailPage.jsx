import { useState, useEffect, useCallback, useRef } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import axios from 'axios'
import { useDebounce } from '../../../core/hooks/useDebounce'
import '../../../core/styles/shared-ui.css'
import '../../../core/styles/template-editor.css'
import '../../../core/styles/drag-and-drop.css'
import '../../catalog/pages/ProductDetailPage.css'   // uses classes defined in this stylesheet
import '../../catalog/pages/VendorItemsPage.css'   // uses classes defined in this stylesheet

// Count days for the Locations grid. 0 = Sunday, same as product_par_levels.day_of_week.
const DAY_LABELS = [
  { day: 0, short: 'Su', full: 'Sunday' },
  { day: 1, short: 'Mo', full: 'Monday' },
  { day: 2, short: 'Tu', full: 'Tuesday' },
  { day: 3, short: 'We', full: 'Wednesday' },
  { day: 4, short: 'Th', full: 'Thursday' },
  { day: 5, short: 'Fr', full: 'Friday' },
  { day: 6, short: 'Sa', full: 'Saturday' },
]

// ── Inline add button + search ─────────────────────────────────────────────
function InlineAddButton({ sectionId, insertAfterIdx, addingTo, setAddingTo, onAdd }) {
  const [search,  setSearch]  = useState('')
  const [results, setResults] = useState([])
  const debouncedSearch = useDebounce(search, 300)
  const isOpen = addingTo?.sectionId === sectionId && addingTo?.insertAfterIdx === insertAfterIdx

  useEffect(() => {
    if (!debouncedSearch || debouncedSearch.length < 2) { setResults([]); return }
    axios.get('/api/products', { params: { search: debouncedSearch, per_page: 8 } })
      .then(res => setResults(res.data.products || []))
      .catch(() => setResults([]))
  }, [debouncedSearch])

  const open = () => {
    setAddingTo({ sectionId, insertAfterIdx })
    setSearch('')
    setResults([])
  }

  const close = () => {
    setAddingTo(null)
    setSearch('')
    setResults([])
  }

  if (!isOpen) {
    return (
      <div className="inline-add-row">
        <button className="inline-add-btn" onClick={open} title="Add product here">+</button>
      </div>
    )
  }

  return (
    <div className="inline-add-search">
      <input className="input" placeholder="Search products..."
        value={search} autoFocus
        onChange={e => setSearch(e.target.value)}
        onKeyDown={e => e.key === 'Escape' && close()} />
      {results.length > 0 && (
        <div className="product-search-results">
          {results.map(p => (
            <button key={p.id} className="product-search-result"
              onClick={() => { onAdd(sectionId, p, insertAfterIdx); close() }}>
              <span>{p.name}</span>
              <span className="result-meta">{p.category_name} · {p.base_unit}</span>
            </button>
          ))}
        </div>
      )}
      <button className="btn btn-ghost btn-sm" style={{ marginTop: '0.25rem' }} onClick={close}>
        Cancel
      </button>
    </div>
  )
}

// ── Main component ─────────────────────────────────────────────────────────
export default function OrderTemplateDetailPage() {
  const { id }   = useParams()
  const navigate = useNavigate()

  const [template,        setTemplate]        = useState(null)
  const [sections,        setSections]        = useState([])
  const [loading,         setLoading]         = useState(true)
  const [error,           setError]           = useState(null)
  const [saving,          setSaving]          = useState(false)
  const [saved,           setSaved]           = useState(false)
  const [editing,         setEditing]         = useState(false)
  const [showPrint,       setShowPrint]       = useState(false)   // Print menu: all stores or one
  const [editForm,        setEditForm]        = useState({})
  const [orderDirty,      setOrderDirty]      = useState(false)
  const [savingOrder,     setSavingOrder]     = useState(false)
  const [duplicating,     setDuplicating]     = useState(false)
  const [collapsedSections, setCollapsedSections] = useState(new Set())

  // Section management
  const [showAddSection,  setShowAddSection]  = useState(false)
  const [newSectionName,  setNewSectionName]  = useState('')
  const [addingSec,       setAddingSec]       = useState(false)
  const [editingSection,  setEditingSection]  = useState(null)
  const [editSectionName, setEditSectionName] = useState('')

  // Inline product add
  const [addingTo,        setAddingTo]        = useState(null) // { sectionId, insertAfterIdx }

  // Count unit management
  const [addingUnitToItem, setAddingUnitToItem] = useState(null)
  const [selectedUnitId,   setSelectedUnitId]   = useState('')
  const [itemUnits,        setItemUnits]        = useState([])
  const [allUnits,         setAllUnits]         = useState([])

  // Locations panel
  const [showLocations,   setShowLocations]   = useState(false)
  const [locations,       setLocations]       = useState([])

  // Drag state
  const dragItem     = useRef(null)

  // ── Fetch ──────────────────────────────────────────────────────────────────
  const fetchTemplate = useCallback(async () => {
    setLoading(true)
    try {
      const res = await axios.get(`/api/sheet-templates/${id}`)
      setTemplate(res.data)
      setSections(res.data.sections || [])
      setEditForm({
        name:          res.data.name,
        notes:         res.data.notes || '',
        is_commissary: res.data.is_commissary || false,
      })
      setOrderDirty(false)
    } catch (e) {
      setError('Template not found.')
    } finally {
      setLoading(false)
    }
  }, [id])

  const fetchLocations = useCallback(async () => {
    try {
      const res = await axios.get('/api/locations')
      setLocations(res.data)
    } catch (e) { console.error('Failed to load locations', e) }
  }, [])

  useEffect(() => {
    fetchTemplate()
    fetchLocations()
    axios.get('/api/units').then(res => setAllUnits(res.data)).catch(() => {})
  }, [fetchTemplate, fetchLocations])

  // ── Template edit ──────────────────────────────────────────────────────────
  const handleSaveTemplate = async () => {
    setSaving(true)
    try {
      await axios.put(`/api/sheet-templates/${id}`, editForm)
      setEditing(false)
      setSaved(true)
      setTimeout(() => setSaved(false), 2000)
      fetchTemplate()
    } catch (e) {
      const msg = e.response?.data?.error || 'Failed to save template'
      alert(msg)
    } finally {
      setSaving(false)
    }
  }

  const handleToggleActive = async () => {
    try {
      await axios.post(`/api/sheet-templates/${id}/toggle-active`)
      fetchTemplate()
    } catch (e) { console.error('Failed to toggle', e) }
  }

  const handleDuplicate = async () => {
    if (!confirm('Duplicate this template? A copy will be created with all sections, items and count units.')) return
    setDuplicating(true)
    try {
      const res = await axios.post(`/api/sheet-templates/${id}/duplicate`)
      navigate(`/sheet-templates/${res.data.id}`)
    } catch (e) {
      const msg = e.response?.data?.error || 'Failed to duplicate template'
      alert(msg)
    } finally {
      setDuplicating(false)
    }
  }

  // ── Save order ─────────────────────────────────────────────────────────────
  const handleSaveOrder = async () => {
    setSavingOrder(true)
    try {
      await axios.post(`/api/sheet-templates/${id}/sort`, {
        sections: sections.map((s, si) => ({
          id:         s.id,
          sort_order: si,
          items:      (s.items || []).map((item, ii) => ({
            id:         item.id,
            sort_order: ii,
          })),
        })),
      })
      setOrderDirty(false)
      setSaved(true)
      setTimeout(() => setSaved(false), 2000)
    } catch (e) {
      console.error('Failed to save order', e)
    } finally {
      setSavingOrder(false)
    }
  }

  // ── Drag and drop — sections ───────────────────────────────────────────────
  const onSectionDragStart = (e, sectionIdx) => {
    e.stopPropagation()
    dragItem.current = { type: 'section', sectionIdx }
    e.dataTransfer.effectAllowed = 'move'
  }

  const onSectionDrop = (e, targetIdx) => {
    e.preventDefault()
    if (dragItem.current?.type !== 'section') return
    const fromIdx = dragItem.current.sectionIdx
    if (fromIdx === targetIdx) return
    const newSections = [...sections]
    const [moved] = newSections.splice(fromIdx, 1)
    newSections.splice(targetIdx, 0, moved)
    setSections(newSections)
    setOrderDirty(true)
    dragItem.current = null
  }

  // ── Drag and drop — items ──────────────────────────────────────────────────
  const onItemDragStart = (e, sectionIdx, itemIdx) => {
    dragItem.current = { type: 'item', sectionIdx, itemIdx }
    e.dataTransfer.effectAllowed = 'move'
    e.stopPropagation()
  }

  const onItemDrop = (e, targetSectionIdx, targetItemIdx) => {
    e.preventDefault()
    e.stopPropagation()
    if (dragItem.current?.type !== 'item') return
    const { sectionIdx: fromSectionIdx, itemIdx: fromItemIdx } = dragItem.current
    if (fromSectionIdx === targetSectionIdx && fromItemIdx === targetItemIdx) return
    const newSections = sections.map(s => ({ ...s, items: [...(s.items || [])] }))
    const [moved] = newSections[fromSectionIdx].items.splice(fromItemIdx, 1)
    let insertIdx = targetItemIdx
    if (fromSectionIdx === targetSectionIdx && fromItemIdx < targetItemIdx) insertIdx--
    newSections[targetSectionIdx].items.splice(insertIdx, 0, moved)
    setSections(newSections)
    setOrderDirty(true)
    dragItem.current = null
  }

  const onSectionBodyDrop = (e, targetSectionIdx) => {
    e.preventDefault()
    e.stopPropagation()
    if (dragItem.current?.type !== 'item') return
    const { sectionIdx: fromSectionIdx, itemIdx: fromItemIdx } = dragItem.current
    const newSections = sections.map(s => ({ ...s, items: [...(s.items || [])] }))
    const [moved] = newSections[fromSectionIdx].items.splice(fromItemIdx, 1)
    newSections[targetSectionIdx].items.push(moved)
    setSections(newSections)
    setOrderDirty(true)
    dragItem.current = null
  }

  // ── Sections CRUD ──────────────────────────────────────────────────────────
  const handleAddSection = async () => {
    if (!newSectionName.trim()) return
    setAddingSec(true)
    try {
      await axios.post('/api/sheet-sections', {
        template_id: parseInt(id),
        name:        newSectionName.trim(),
        sort_order:  sections.length,
      })
      setShowAddSection(false)
      setNewSectionName('')
      fetchTemplate()
    } catch (e) {
      console.error('Failed to add section', e)
    } finally {
      setAddingSec(false)
    }
  }

  const handleSaveSection = async (sectionId) => {
    try {
      await axios.put(`/api/sheet-sections/${sectionId}`, { name: editSectionName })
      setEditingSection(null)
      fetchTemplate()
    } catch (e) { console.error('Failed to save section', e) }
  }

  const handleDeleteSection = async (sectionId) => {
    if (!confirm('Delete this section and all its items?')) return
    try {
      await axios.delete(`/api/sheet-sections/${sectionId}`)
      fetchTemplate()
    } catch (e) { console.error('Failed to delete section', e) }
  }

  // ── Section items ──────────────────────────────────────────────────────────
  const handleAddProduct = async (sectionId, product, insertAfterIdx) => {
    try {
      await axios.post(`/api/sheet-sections/${sectionId}/items`, {
        product_id: product.id,
        sort_order: insertAfterIdx + 1,
      })
      fetchTemplate()
    } catch (e) { console.error('Failed to add product', e) }
  }

  const handleRemoveProduct = async (itemId) => {
    try {
      await axios.delete(`/api/sheet-section-items/${itemId}`)
      fetchTemplate()
    } catch (e) { console.error('Failed to remove product', e) }
  }

  // ── Count units ────────────────────────────────────────────────────────────
  const openAddUnit = async (item) => {
    setAddingUnitToItem(item.id)
    setSelectedUnitId('')
    try {
      const res = await axios.get(`/api/products/${item.product_id}`)
      const convUnits = res.data.unit_conversions?.map(u => ({ id: u.from_unit_id, name: u.from_unit })) || []
      const baseUnit  = { id: res.data.base_unit_id, name: res.data.base_unit }
      const seen = new Set()
      const units = [baseUnit, ...convUnits].filter(u => {
        if (seen.has(u.id)) return false
        seen.add(u.id)
        return true
      })
      const existingIds = new Set((item.count_units || []).map(u => u.unit_id))
      setItemUnits(units.filter(u => !existingIds.has(u.id)))
    } catch (e) { setItemUnits(allUnits) }
  }

  const handleAddCountUnit = async (itemId) => {
    if (!selectedUnitId) return
    try {
      await axios.post(`/api/sheet-section-items/${itemId}/units`, { unit_id: parseInt(selectedUnitId) })
      setAddingUnitToItem(null)
      setSelectedUnitId('')
      fetchTemplate()
    } catch (e) {
      console.error('Failed to add count unit', e)
      alert(e.response?.data?.error || 'Could not add that count unit.')
    }
  }

  const handleRemoveCountUnit = async (unitRowId) => {
    try {
      await axios.delete(`/api/sheet-section-item-units/${unitRowId}`)
      fetchTemplate()
    } catch (e) { console.error('Failed to remove count unit', e) }
  }

  // ── Location assignment ────────────────────────────────────────────────────
  // Each store is either Weekly (a row of day checkboxes: any day checked =
  // assigned on those days, unchecking the last day unassigns the store) or
  // repeats Every 14 / Every 28 days from a starting date. Saves on every change.
  const [savingDays, setSavingDays] = useState(() => new Set())   // stores with a save in flight
  const [daysError,  setDaysError]  = useState(null)
  const [draftRepeat, setDraftRepeat] = useState({})              // store -> '14' | '28' while no start date is picked yet

  const saveSchedule = async (loc, body, optimistic) => {
    const before = (template.locations || []).find(l => l.location_id === loc.store_guid) || null
    const put = (row) => setTemplate(prev => {
      const others = (prev.locations || []).filter(l => l.location_id !== loc.store_guid)
      const next   = row ? [...others, { location_name: loc.location_name, ...row, location_id: loc.store_guid }] : others
      next.sort((a, b) => (a.location_name || '').localeCompare(b.location_name || ''))
      return { ...prev, locations: next }
    })
    if (optimistic !== undefined) put(optimistic)
    setSavingDays(prev => new Set(prev).add(loc.store_guid))
    setDaysError(null)
    try {
      const res = await axios.put(`/api/sheet-templates/${id}/locations/${loc.store_guid}`, body)
      put(res.data.assigned ? res.data : null)
      setDraftRepeat(prev => { const n = { ...prev }; delete n[loc.store_guid]; return n })
    } catch (e) {
      console.error('Failed to save the schedule', e)
      put(before)
      setDaysError(`Couldn't save ${loc.location_name}: ${e.response?.data?.error || 'try again'}`)
    } finally {
      setSavingDays(prev => { const next = new Set(prev); next.delete(loc.store_guid); return next })
    }
  }

  const handleToggleDay = (loc, day) => {
    const current = (template.locations || []).find(l => l.location_id === loc.store_guid)
    const before  = current?.repeat_every ? [] : (current?.days || [])
    const days    = before.includes(day)
      ? before.filter(d => d !== day)
      : [...before, day].sort((a, b) => a - b)
    saveSchedule(loc, { days }, days.length ? { ...(current || {}), days, repeat_every: null, start_date: null, next_dates: [] } : null)
  }

  // Weekly / Every 14 days / Every 28 days
  const handleRepeat = (loc, value) => {
    const current = (template.locations || []).find(l => l.location_id === loc.store_guid)
    if (value === 'weekly') {
      setDraftRepeat(prev => { const n = { ...prev }; delete n[loc.store_guid]; return n })
      // Coming from a repeat: keep the same weekday, every week
      if (current?.repeat_every) saveSchedule(loc, { days: current.days || [] })
      return
    }
    if (current?.start_date) saveSchedule(loc, { repeat_every: Number(value), start_date: current.start_date })
    else setDraftRepeat(prev => ({ ...prev, [loc.store_guid]: value }))   // wait for a starting date
  }

  const handleStartDate = (loc, repeat, value) => {
    if (!value) return
    saveSchedule(loc, { repeat_every: Number(repeat), start_date: value })
  }

  // Additional order list: the store may pick this template on Unscheduled Order.
  // Separate from the count days above. Saves on every click.
  const handleAdditional = async (loc, on) => {
    const setOn = (value) => setTemplate(prev => {
      const others = (prev.additional_locations || []).filter(x => x !== loc.store_guid)
      return { ...prev, additional_locations: value ? [...others, loc.store_guid] : others }
    })
    setOn(on)
    setSavingDays(prev => new Set(prev).add(loc.store_guid))
    setDaysError(null)
    try {
      await axios.put(`/api/sheet-templates/${id}/additional/${loc.store_guid}`, { on })
    } catch (e) {
      console.error('Failed to save Additional', e)
      setOn(!on)
      setDaysError(`Couldn't save ${loc.location_name}: ${e.response?.data?.error || 'try again'}`)
    } finally {
      setSavingDays(prev => { const next = new Set(prev); next.delete(loc.store_guid); return next })
    }
  }

  const toggleCollapse = (sectionId) => {
    setCollapsedSections(prev => {
      const next = new Set(prev)
      next.has(sectionId) ? next.delete(sectionId) : next.add(sectionId)
      return next
    })
  }

  // ── Render ─────────────────────────────────────────────────────────────────
  if (loading)  return <div className="spinner">Loading...</div>
  if (error)    return <div className="page"><div className="alert alert-error">{error}</div></div>
  if (!template) return null

  const scheduleByLocation = Object.fromEntries((template.locations || []).map(l => [l.location_id, l]))
  const shortDate = (iso) => { const [, m, d] = iso.split('-'); return `${Number(m)}/${Number(d)}` }

  return (
    <div className="page">
      <div className="page-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
          <button className="btn btn-ghost" onClick={() => navigate('/sheet-templates')}>← Back</button>
          <div>
            <h1 className="page-title">{template.name}</h1>
            <p className="page-subtitle">
              {sections.length} sections ·{' '}
              {sections.reduce((sum, s) => sum + (s.items?.length || 0), 0)} products
              {template.is_commissary && (
                <span className="badge badge-warning" style={{ marginLeft: '0.5rem' }}>Commissary</span>
              )}
            </p>
          </div>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
          {saved && <span className="save-confirm">Saved ✓</span>}
          {orderDirty && (
            <button className="btn btn-primary" onClick={handleSaveOrder} disabled={savingOrder}>
              {savingOrder ? 'Saving...' : 'Save Order'}
            </button>
          )}
          {editing ? (
            <>
              <button className="btn btn-secondary" onClick={() => setEditing(false)}>Cancel</button>
              <button className="btn btn-primary" onClick={handleSaveTemplate} disabled={saving}>
                {saving ? 'Saving...' : 'Save'}
              </button>
            </>
          ) : (
            <>
              <button className="btn btn-secondary" onClick={() => setShowLocations(!showLocations)}>
                Locations ({template.locations?.length || 0})
              </button>
              <div className="print-menu-wrap print-btn">
                <button className="btn btn-secondary" onClick={() => setShowPrint(v => !v)}
                  disabled={!template.locations?.length}
                  title={template.locations?.length ? 'Print count sheets with each store\'s pars'
                                                    : 'Assign a store first'}>
                  🖨 Print
                </button>
                {showPrint && (
                  <>
                    <div className="print-menu-backdrop" onClick={() => setShowPrint(false)} />
                    <div className="print-menu">
                      <button onClick={() => { setShowPrint(false); window.open(`/api/sheet-templates/${id}/print`, '_blank') }}>
                        All stores
                        <span>a page per store and count day</span>
                      </button>
                      {[...(template.locations || [])]
                        .sort((a, b) => (a.location_name || '').localeCompare(b.location_name || ''))
                        .map(l => (
                          <button key={l.location_id} onClick={() => {
                            setShowPrint(false)
                            window.open(`/api/sheet-templates/${id}/print?location_id=${encodeURIComponent(l.location_id)}`, '_blank')
                          }}>
                            {l.location_name}
                          </button>
                        ))}
                    </div>
                  </>
                )}
              </div>
              <button className="btn btn-secondary" onClick={() => setEditing(true)}>Edit</button>
              <button className="btn btn-secondary"
                onClick={handleDuplicate} disabled={duplicating}>
                {duplicating ? 'Duplicating...' : '⧉ Duplicate'}
              </button>
              <button
                className={`btn ${template.active ? 'btn-secondary' : 'btn-primary'}`}
                onClick={handleToggleActive}>
                {template.active ? 'Deactivate' : 'Activate'}
              </button>
            </>
          )}
        </div>
      </div>

      {/* The Locations panel needs a wider side column than the usual 340px (store, repeats, 7 days) */}
      <div className={`detail-grid ${showLocations ? 'detail-grid-locations' : ''}`}>
        <div className="detail-main">

          {editing && (
            <div className="card" style={{ marginBottom: '1rem' }}>
              <div className="card-header"><h2 className="card-title">Template Info</h2></div>
              <div className="card-body">
                <div className="form-group">
                  <label className="form-label">Name *</label>
                  <input className="input" value={editForm.name}
                    onChange={e => setEditForm(f => ({ ...f, name: e.target.value }))} />
                </div>
                <div className="form-group">
                  <label className="form-label">Notes</label>
                  <textarea className="input" rows={2} value={editForm.notes}
                    onChange={e => setEditForm(f => ({ ...f, notes: e.target.value }))} />
                </div>
                <div className="form-group">
                  <label className="filter-toggle">
                    <input type="checkbox" checked={editForm.is_commissary}
                      onChange={e => setEditForm(f => ({ ...f, is_commissary: e.target.checked }))} />
                    Commissary Sheet
                  </label>
                </div>
              </div>
            </div>
          )}

          {orderDirty && (
            <div className="alert alert-success" style={{ marginBottom: '1rem' }}>
              Order changed — click <strong>Save Order</strong> to save.
            </div>
          )}

          {sections.map((section, sectionIdx) => {
            const isCollapsed = collapsedSections.has(section.id)
            return (
              <div key={section.id}
                className="card section-card"
                onDragOver={e => {
                  if (dragItem.current?.type === 'item') return
                  e.preventDefault()
                }}
                onDrop={e => {
                  if (dragItem.current?.type === 'item') { onSectionBodyDrop(e, sectionIdx); return }
                  onSectionDrop(e, sectionIdx)
                }}
                style={{ marginBottom: '0.75rem' }}>

                {/* Section header */}
                <div className="card-header">
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flex: 1, minWidth: 0 }}>
                    <span className="drag-handle"
                      draggable
                      onDragStart={e => onSectionDragStart(e, sectionIdx)}>⋮⋮</span>
                    <button className="btn btn-ghost btn-sm"
                      style={{ padding: '0.1rem 0.3rem', fontSize: '0.75rem', color: 'var(--text-muted)' }}
                      onClick={() => toggleCollapse(section.id)}>
                      {isCollapsed ? '▶' : '▼'}
                    </button>
                    {editingSection === section.id ? (
                      <div style={{ display: 'flex', gap: '0.5rem', flex: 1 }}>
                        <input className="input" value={editSectionName} autoFocus
                          onChange={e => setEditSectionName(e.target.value)}
                          onKeyDown={e => {
                            if (e.key === 'Enter')  handleSaveSection(section.id)
                            if (e.key === 'Escape') setEditingSection(null)
                          }} />
                        <button className="btn btn-primary btn-sm"
                          onClick={() => handleSaveSection(section.id)}>Save</button>
                        <button className="btn btn-ghost btn-sm"
                          onClick={() => setEditingSection(null)}>Cancel</button>
                      </div>
                    ) : (
                      <h2 className="card-title">
                        {section.name}
                        {isCollapsed && (
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)', fontWeight: 400, marginLeft: '0.4rem' }}>
                            ({section.items?.length || 0} items)
                          </span>
                        )}
                      </h2>
                    )}
                  </div>
                  {editingSection !== section.id && (
                    <div style={{ display: 'flex', gap: '0.4rem', flexShrink: 0 }}>
                      <button className="btn btn-ghost btn-sm" onClick={() => {
                        setEditingSection(section.id)
                        setEditSectionName(section.name)
                      }}>Rename</button>
                      <button className="btn btn-ghost btn-sm"
                        style={{ color: 'var(--error)' }}
                        onClick={() => handleDeleteSection(section.id)}>Delete</button>
                    </div>
                  )}
                </div>

                {/* Section body */}
                {!isCollapsed && (
                  <div>
                    {(!section.items || section.items.length === 0) ? (
                      <div
                        className="comm-empty-drop-zone"
                        onDragOver={e => { e.preventDefault(); e.stopPropagation(); e.currentTarget.classList.add('drag-over') }}
                        onDragLeave={e => e.currentTarget.classList.remove('drag-over')}
                        onDrop={e => { e.currentTarget.classList.remove('drag-over'); onSectionBodyDrop(e, sectionIdx) }}>
                        Drop products here or use + to add
                      </div>
                    ) : null}

                    {/* + at top */}
                    <InlineAddButton
                      sectionId={section.id} insertAfterIdx={-1}
                      addingTo={addingTo} setAddingTo={setAddingTo}
                      onAdd={handleAddProduct} />

                    <div className="section-items">
                      {(section.items || []).map((item, itemIdx) => (
                        <div key={item.id}>
                          <div
                            className="section-item"
                            onDragOver={e => { e.preventDefault(); e.stopPropagation() }}
                            onDrop={e => onItemDrop(e, sectionIdx, itemIdx)}>
                            <div style={{ display: 'flex', alignItems: 'flex-start', gap: '0.5rem', flex: 1 }}>
                              <span className="drag-handle"
                                style={{ marginTop: '2px' }}
                                draggable
                                onDragStart={e => onItemDragStart(e, sectionIdx, itemIdx)}>⋮⋮</span>
                              <div className="section-item-info">
                                <span className="section-item-name">
                                  <a
                                    href={`/products/${item.product_id}`}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    style={{ color: 'inherit', textDecoration: 'none' }}
                                    onMouseEnter={e => e.currentTarget.style.textDecoration = 'underline'}
                                    onMouseLeave={e => e.currentTarget.style.textDecoration = 'none'}
                                    onClick={e => e.stopPropagation()}>
                                    {item.product_name} ↗
                                  </a>
                                </span>
                                <span className="section-item-meta">{item.category} · base: {item.base_unit}</span>
                                <div className="count-units">
                                  {(item.count_units || []).length === 0 && addingUnitToItem !== item.id && (
                                    <span className="count-unit-default">defaults to {item.base_unit}</span>
                                  )}
                                  {(item.count_units || []).map(cu => (
                                    <span key={cu.id} className="count-unit-tag">
                                      {cu.unit_name}
                                      <button className="count-unit-remove"
                                        onClick={() => handleRemoveCountUnit(cu.id)}>✕</button>
                                    </span>
                                  ))}
                                  {addingUnitToItem === item.id ? (
                                    <span style={{ display: 'flex', gap: '0.3rem', alignItems: 'center' }}>
                                      <select className="input"
                                        style={{ fontSize: '0.7rem', padding: '0.2rem 0.4rem', width: 'auto' }}
                                        value={selectedUnitId}
                                        onChange={e => setSelectedUnitId(e.target.value)}
                                        autoFocus>
                                        <option value="">unit...</option>
                                        {itemUnits.map(u => (
                                          <option key={u.id} value={u.id}>{u.name}</option>
                                        ))}
                                      </select>
                                      <button className="btn btn-primary btn-sm"
                                        onClick={() => handleAddCountUnit(item.id)}
                                        disabled={!selectedUnitId}>Add</button>
                                      <button className="btn btn-ghost btn-sm"
                                        onClick={() => setAddingUnitToItem(null)}>✕</button>
                                    </span>
                                  ) : (
                                    <button className="count-unit-add"
                                      onClick={() => openAddUnit(item)}>+ unit</button>
                                  )}
                                </div>
                              </div>
                            </div>
                            <button className="btn btn-ghost btn-sm"
                              style={{ color: 'var(--text-muted)', flexShrink: 0 }}
                              onClick={() => handleRemoveProduct(item.id)}>✕</button>
                          </div>

                          {/* + after each item */}
                          <InlineAddButton
                            sectionId={section.id} insertAfterIdx={itemIdx}
                            addingTo={addingTo} setAddingTo={setAddingTo}
                            onAdd={handleAddProduct} />
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )
          })}

          {showAddSection ? (
            <div className="card">
              <div className="card-body">
                <div className="form-group">
                  <label className="form-label">Section Name *</label>
                  <input className="input" placeholder="e.g. Walk-in Cooler, Dry Storage"
                    value={newSectionName} autoFocus
                    onChange={e => setNewSectionName(e.target.value)}
                    onKeyDown={e => {
                      if (e.key === 'Enter')  handleAddSection()
                      if (e.key === 'Escape') { setShowAddSection(false); setNewSectionName('') }
                    }} />
                </div>
                <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.5rem' }}>
                  <button className="btn btn-primary" onClick={handleAddSection}
                    disabled={addingSec || !newSectionName.trim()}>
                    {addingSec ? 'Adding...' : 'Add Section'}
                  </button>
                  <button className="btn btn-ghost"
                    onClick={() => { setShowAddSection(false); setNewSectionName('') }}>
                    Cancel
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <button className="btn btn-secondary add-section-btn"
              onClick={() => setShowAddSection(true)}>
              + Add Section
            </button>
          )}
        </div>

        {/* Locations panel */}
        {showLocations && (
          <div className="detail-side">
            <div className="card">
              <div className="card-header">
                <h2 className="card-title">Locations</h2>
                <button className="btn btn-ghost btn-sm" onClick={() => setShowLocations(false)}>✕</button>
              </div>
              <p className="loc-days-hint">
                Weekly: check the days each store counts this sheet. Every 14 or 28 days: pick the first
                count date; the sheet then shows on that date and every 14 / 28 days after it.
                {' '}<strong className="loc-add-word">Additional:</strong> the store can pick this sheet as a list on
                Unscheduled Order. A store can have count days, Additional, or both.
              </p>
              {daysError && <div className="alert alert-error loc-days-error">{daysError}</div>}
              <div className="loc-days-scroll">
              <table className="loc-days-table">
                <thead>
                  <tr>
                    <th className="loc-days-name">Store</th>
                    <th className="loc-days-repeat">Repeats</th>
                    {DAY_LABELS.map(d => <th key={d.day} title={d.full}>{d.short}</th>)}
                    <th className="loc-add" title="Available as a list on Unscheduled Order">Additional</th>
                  </tr>
                </thead>
                <tbody>
                  {locations.map(loc => {
                    const sched    = scheduleByLocation[loc.store_guid]
                    const days     = sched?.days || []
                    const additional = (template.additional_locations || []).includes(loc.store_guid)
                    const assigned = !!sched || additional
                    const saving   = savingDays.has(loc.store_guid)
                    const repeat   = draftRepeat[loc.store_guid] || (sched?.repeat_every ? String(sched.repeat_every) : 'weekly')
                    return (
                      <tr key={loc.store_guid} className={assigned ? 'loc-days-assigned' : ''}>
                        <td className="loc-days-name">{loc.location_name}</td>
                        <td className="loc-days-repeat">
                          <select value={repeat} disabled={saving}
                            aria-label={`${loc.location_name} repeats`}
                            onChange={e => handleRepeat(loc, e.target.value)}>
                            <option value="weekly">Weekly</option>
                            <option value="14">Every 14 days</option>
                            <option value="28">Every 28 days</option>
                          </select>
                        </td>
                        {repeat === 'weekly' ? DAY_LABELS.map(d => (
                          <td key={d.day}>
                            <input
                              type="checkbox"
                              aria-label={`${loc.location_name} ${d.full}`}
                              checked={!sched?.repeat_every && days.includes(d.day)}
                              disabled={saving}
                              onChange={() => handleToggleDay(loc, d.day)}
                            />
                          </td>
                        )) : (
                          <td colSpan={DAY_LABELS.length} className="loc-days-start">
                            <label>
                              Starting
                              <input type="date" value={sched?.repeat_every ? (sched.start_date || '') : ''}
                                disabled={saving}
                                onChange={e => handleStartDate(loc, repeat, e.target.value)} />
                            </label>
                            {sched?.repeat_every && sched.next_dates?.length > 0 ? (
                              <span className="loc-days-next" title="The next count dates">
                                next {sched.next_dates.slice(0, 3).map(shortDate).join(', ')}
                              </span>
                            ) : (
                              <span className="loc-days-next">pick the first count date</span>
                            )}
                            {sched?.repeat_every && (
                              <button type="button" className="loc-days-remove" disabled={saving}
                                title="Not assigned to this store"
                                onClick={() => saveSchedule(loc, { days: [] }, null)}>✕</button>
                            )}
                          </td>
                        )}
                        <td className="loc-add">
                          <input
                            type="checkbox"
                            aria-label={`${loc.location_name} additional order list`}
                            checked={additional}
                            disabled={saving}
                            onChange={() => handleAdditional(loc, !additional)}
                          />
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
