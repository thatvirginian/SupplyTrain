import { useState, useEffect, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import axios from 'axios'
import { useAuth } from '../../../core/auth/AuthContext.js'
import { useDebounce } from '../../../core/hooks/useDebounce'
import { todayLocal, parseLocalDate } from '../../../core/utils/dateUtils.js'
import '../../../core/styles/shared-ui.css'
import './ProductionPages.css'
import { CheckDropdown } from '../components/AreaPicker.jsx'

// Commissary Stock: what each storage area of a commissary had at its latest
// count (on or before the chosen date), per product, and the total over the
// areas. Counts only for now: restocks and picks between counts come in later
// steps (storage_areas_plan.md).
// Filters: commissary (admins), areas (columns + what Total adds up) and
// categories (rows), both checkbox dropdowns remembered on this device.

const readList = key => { try { const v = JSON.parse(localStorage.getItem(key)); return Array.isArray(v) ? v : null } catch { return null } }
const saveList = (key, v) => { try { localStorage.setItem(key, JSON.stringify(v)) } catch { /* private mode */ } }
const NO_CAT = '(none)'

function fmt(v) {
  if (v == null) return '—'
  return Number(v).toLocaleString('en-US', { maximumFractionDigits: 2 })
}

function shortDate(d) {
  if (!d) return ''
  return parseLocalDate(d).toLocaleDateString('en-US', { weekday: 'short', month: 'numeric', day: 'numeric' })
}

export default function CommissaryStockPage() {
  const navigate = useNavigate()
  const { isAdmin } = useAuth()
  const [commissaries, setCommissaries] = useState(null)
  const [locationId,   setLocationId]   = useState(() => {
    try { return localStorage.getItem('production-location') || '' } catch { return '' }
  })
  const [date,    setDate]    = useState(todayLocal())
  const [search,  setSearch]  = useState('')
  const [data,    setData]    = useState(null)
  const [error,   setError]   = useState(null)
  const [loading, setLoading] = useState(false)
  const debounced = useDebounce(search, 250)
  // Unticked areas (ids, per commissary) and categories (names): what is NOT
  // shown is remembered, so a new area or category shows until it is unticked.
  const [hiddenAreas, setHiddenAreas] = useState([])
  const [hiddenCats,  setHiddenCats]  = useState(() => readList('comm-stock-hidden-categories') || [])
  useEffect(() => { setHiddenAreas((locationId && readList(`comm-stock-hidden-areas:${locationId}`)) || []) }, [locationId])

  useEffect(() => {
    axios.get('/api/commissary-locations')
      .then(res => {
        setCommissaries(res.data)
        setLocationId(prev => res.data.some(c => c.store_guid === prev) ? prev : (res.data[0]?.store_guid || ''))
      })
      .catch(e => { setCommissaries([]); setError(e.response?.data?.error || 'Could not load commissaries.') })
  }, [])

  const load = useCallback(async () => {
    if (!locationId) return
    setLoading(true); setError(null)
    try {
      const res = await axios.get('/api/storage-areas/stock', {
        params: { date, search: debounced || undefined, ...(isAdmin ? { location_id: locationId } : {}) },
      })
      setData(res.data)
    } catch (e) {
      setError(e.response?.data?.error || 'Could not load commissary stock.')
    } finally { setLoading(false) }
  }, [locationId, date, debounced, isAdmin])

  useEffect(() => { load() }, [load])

  const commissary = commissaries?.find(c => c.store_guid === locationId)
  const allAreas    = data?.areas || []
  const allProducts = data?.products || []
  const areas       = allAreas.filter(a => !hiddenAreas.includes(a.id))
  const catNames    = [...new Set(allProducts.map(p => p.category || NO_CAT))]
  const catOptions  = catNames.map(c => ({ id: c, label: c === NO_CAT ? 'No category' : c }))
  const catValue    = catNames.filter(c => !hiddenCats.includes(c))

  const chooseAreas = ids => {
    const hidden = allAreas.map(a => a.id).filter(id => !ids.includes(id))
    setHiddenAreas(hidden)
    if (locationId) saveList(`comm-stock-hidden-areas:${locationId}`, hidden)
  }
  const chooseCats = names => {
    // keep remembered categories that are not in today's data
    const hidden = [...hiddenCats.filter(c => !catNames.includes(c)), ...catNames.filter(c => !names.includes(c))]
    setHiddenCats(hidden); saveList('comm-stock-hidden-categories', hidden)
  }

  // Rows: chosen categories, counted in at least one chosen area; Total = chosen areas
  const products = allProducts
    .filter(p => !hiddenCats.includes(p.category || NO_CAT))
    .filter(p => areas.some(a => p.areas[String(a.id)]))
    .map(p => {
      let total = 0, any = false
      for (const a of areas) {
        const c = p.areas[String(a.id)]
        if (c && c.quantity != null) { total += c.quantity; any = true }
      }
      return { ...p, shownTotal: any ? Math.round(total * 100) / 100 : null }
    })

  // Group rows by category
  const groups = []
  for (const p of products) {
    const last = groups[groups.length - 1]
    if (last && last.category === p.category) last.items.push(p)
    else groups.push({ category: p.category, items: [p] })
  }

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Commissary Stock</h1>
          <p className="page-subtitle">
            {commissary?.location_name || 'Commissary'} · each area's latest count on or before the date
          </p>
        </div>
        {isAdmin && (
          <button className="btn btn-secondary" onClick={() => navigate('/storage-areas')}>Storage Areas</button>
        )}
      </div>

      <div className="stock-filters">
          {isAdmin && commissaries && commissaries.length > 0 && (
            <select className="input" style={{ width: 'auto' }} value={locationId} aria-label="Commissary"
              onChange={e => setLocationId(e.target.value)}>
              {commissaries.map(c => <option key={c.store_guid} value={c.store_guid}>{c.location_name}</option>)}
            </select>
          )}
          <input className="input" type="date" style={{ width: 'auto' }} value={date}
            onChange={e => e.target.value && setDate(e.target.value)} />
          {allAreas.length > 1 && (
            <CheckDropdown label="Areas" allText="All" value={areas.map(a => a.id)} align="left"
              options={allAreas.map(a => ({ id: a.id, label: a.name, hint: a.kind === 'main' ? '(production)' : '' }))}
              onChange={chooseAreas} />
          )}
          {catOptions.length > 0 && (
            <CheckDropdown label="Categories" allText="All" value={catValue} options={catOptions} align="left"
              onChange={chooseCats} />
          )}
          <input className="input" style={{ width: '220px' }} placeholder="Search products..."
            value={search} onChange={e => setSearch(e.target.value)} />
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <div className="card">
        {loading && !data ? <div className="spinner">Loading...</div>
          : products.length === 0 ? (
            <div className="card-body prod-muted">
              {allAreas.length === 0 ? 'This commissary has no storage areas yet.'
                : areas.length === 0 ? 'No areas chosen. Pick at least one under Areas.'
                : catValue.length === 0 && allProducts.length ? 'No categories chosen. Pick at least one under Categories.'
                : allProducts.length ? 'Nothing counted in the chosen areas and categories on or before this date.'
                : 'No counts on or before this date.'}
            </div>
          ) : (
            <div className="table-wrap" style={{ border: 'none', borderRadius: 0 }}>
              <table>
                <thead>
                  <tr>
                    <th>Product</th>
                    <th>Unit</th>
                    {areas.map(a => <th key={a.id} style={{ textAlign: 'right' }}>{a.name}</th>)}
                    {areas.length > 1 && <th style={{ textAlign: 'right' }}>{areas.length < allAreas.length ? 'Total (shown)' : 'Total'}</th>}
                  </tr>
                </thead>
                <tbody>
                  {groups.map(g => [
                    <tr key={`g-${g.category}`} className="plan-section-row">
                      <td colSpan={areas.length + 3}>{g.category || 'No category'}</td>
                    </tr>,
                    ...g.items.map(p => (
                      <tr key={p.product_id}>
                        <td>
                          {p.product_name}
                          {p.missing_conversion && (
                            <span className="badge badge-warning" style={{ marginLeft: '0.4rem' }}
                              title="A count is in a base unit that no longer converts; it is left out of the total">unit?</span>
                          )}
                        </td>
                        <td className="prod-muted">{p.unit_name}</td>
                        {areas.map(a => {
                          const c = p.areas[String(a.id)]
                          return (
                            <td key={a.id} className="prod-num">
                              {c ? <>
                                {fmt(c.quantity)}
                                <span className="stock-cell-date">{shortDate(c.date)}</span>
                              </> : <span className="prod-muted">—</span>}
                            </td>
                          )
                        })}
                        {areas.length > 1 && <td className="prod-num stock-total">{fmt(p.shownTotal)}</td>}
                      </tr>
                    )),
                  ])}
                </tbody>
              </table>
            </div>
          )}
        <div className="card-body prod-muted" style={{ fontSize: '0.78rem' }}>
          Each number is that area's latest count (production run End Inv or an inventory for that area) on or
          before the date, with the day it was counted. Restocks and picks between counts are not in these
          numbers yet.
        </div>
      </div>
    </div>
  )
}
