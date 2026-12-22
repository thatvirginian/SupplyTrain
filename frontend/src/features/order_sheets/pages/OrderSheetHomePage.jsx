import { useState, useEffect, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import { formatDate, formatDateShort, todayLocal } from '../../../core/utils/dateUtils.js'
import axios from 'axios'
import { useAuth } from '../../../core/auth/AuthContext.js'
import '../../../core/styles/shared-ui.css'
import './OrderSheetHomePage.css'

export default function OrderSheetHomePage() {
  const navigate    = useNavigate()
  const { isAdmin } = useAuth()

  const [templates,   setTemplates]   = useState([])
  const [submissions, setSubmissions] = useState([])
  const [locations,   setLocations]   = useState([])
  const [loading,     setLoading]     = useState(true)
  const [error,       setError]       = useState(null)
  const [opening,     setOpening]     = useState(null)

  const today = todayLocal()
  const [countDate,   setCountDate]   = useState(today)
  // The count day comes from the server (Dec 22): after midnight, before the cutoff
  // hour, it is still the night before (usage is figured by count day).
  // pickUntil: the store's "pick the count date" setting is on through this date (holidays)
  const [pickUntil, setPickUntil] = useState(null)
  const loadCountDay = useCallback(() => axios.get('/api/count-day')
    .then(r => {
      if (r.data?.count_date) setCountDate(r.data.count_date)
      setPickUntil(r.data?.pick_until || null)
    }).catch(() => {}), [])
  const canPickDate = isAdmin || !!pickUntil
  useEffect(() => { loadCountDay() }, [loadCountDay])
  const [locationId,  setLocationId]  = useState('')

  const fetchData = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const requests = [
        axios.get('/api/sheet-submissions', { params: { per_page: 10, location_id: locationId || undefined } }),
      ]
      if (isAdmin) requests.push(axios.get('/api/locations'))

      const results = await Promise.all(requests)
      setSubmissions(results[0].data.submissions || [])
      if (isAdmin && results[1]) {
        setLocations(results[1].data)
      }
    } catch (e) {
      setError('Failed to load sheets.')
    } finally {
      setLoading(false)
    }
  }, [isAdmin, locationId])

  const fetchTemplates = useCallback(async () => {
    // Admin must select a location first
    if (isAdmin && !locationId) {
      setTemplates([])
      return
    }
    try {
      // Only the sheets this store counts on the count date (weekday, or every 14 / 28 days)
      const params = { count_date: countDate }
      if (locationId) params.location_id = locationId
      const res = await axios.get('/api/sheet-templates', { params })
      setTemplates(res.data)
    } catch (e) {
      console.error('Failed to load templates', e)
    }
  }, [locationId, isAdmin, countDate])

  useEffect(() => { fetchData() }, [fetchData])
  useEffect(() => { fetchTemplates() }, [fetchTemplates])

  const handleOpen = async (templateId) => {
    if (isAdmin && !locationId) {
      alert('Please select a location first.')
      return
    }
    setOpening(templateId)
    try {
      const res = await axios.post('/api/sheet-submissions', {
        template_id: templateId,
        count_date:  countDate,
        location_id: isAdmin ? locationId : undefined,
      })
      navigate(`/count-sheet/${res.data.id}`)
    } catch (e) {
      console.error('Failed to open sheet', e)
      if (e.response?.data?.code === 'backdate_admin_only') {
        // The count day moved on while the page was open (passed the cutoff): pick it up
        loadCountDay()
        alert('The count day has changed. The list has been updated.')
      } else if (e.response?.status !== 428 && !e.signInShown) {
        alert(e.response?.data?.error || 'Could not open the count sheet.')
      }
    } finally {
      setOpening(null)
    }
  }

  const handleDeleteDraft = async (e, submissionId) => {
    e.stopPropagation()
    if (!confirm('Delete this draft? This cannot be undone.')) return
    try {
      await axios.delete(`/api/sheet-submissions/${submissionId}`)
      fetchData()
    } catch (e) {
      console.error('Failed to delete draft', e)
    }
  }


  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Scheduled Orders</h1>
          <p className="page-subtitle">Select a sheet to begin counting</p>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      {/* Date + location pickers */}
      <div className="inv-filters">
        <div className="inv-date-picker">
          <label className="form-label">Count Date</label>
          {/* Another day than today is an admin-only task (Dec 22) */}
          {canPickDate ? (
            <input
              className="input"
              type="date"
              value={countDate}
              onChange={e => setCountDate(e.target.value)}
            />
          ) : <div className="input">{formatDate(countDate)}</div>}
          {!isAdmin && pickUntil && (
            <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
              Holiday dates: you can change the count date through {formatDate(pickUntil)}.
            </div>
          )}
        </div>

        {isAdmin && (
          <div className="inv-date-picker">
            <label className="form-label">Location *</label>
            <select
              className="input"
              value={locationId}
              onChange={e => setLocationId(e.target.value)}
            >
              <option value="">Select location...</option>
              {locations.map(l => (
                <option key={l.store_guid} value={l.store_guid}>
                  {l.location_name}
                </option>
              ))}
            </select>
          </div>
        )}
      </div>

      {/* Templates */}
      {isAdmin && !locationId ? (
        <div className="card" style={{ padding: '2rem', textAlign: 'center', color: 'var(--text-muted)' }}>
          Select a location to see available count sheets.
        </div>
      ) : templates.length === 0 ? (
        <div className="card" style={{ padding: '2rem', textAlign: 'center', color: 'var(--text-muted)' }}>
          No count sheets scheduled for {countDate ? formatDate(countDate) : 'this day'} at this location.
        </div>
      ) : (
        <div className="inv-template-list">
          {templates.map(t => (
            <div key={t.id} className="inv-template-card">
              <div className="inv-template-info">
                <span className="inv-template-name">{t.name}</span>
                <span className="inv-template-meta">
                  {t.section_count || 0} sections
                </span>
              </div>
              <button
                className="btn btn-primary"
                onClick={() => handleOpen(t.id)}
                disabled={opening === t.id}>
                {opening === t.id ? 'Opening...' : 'Start Count'}
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Recent submissions */}
      {submissions.length > 0 && (
        <>
          <h2 className="inv-section-title">Recent Sheets</h2>
          <div className="inv-submission-list">
            {submissions.map(s => (
              <div key={s.id} className="inv-submission-card"
                onClick={() => navigate(`/count-sheet/${s.id}`)}>
                <div className="inv-submission-info">
                  <span className="inv-template-name">{s.template_name} {s.count_date ?new Intl.DateTimeFormat('en-US', { weekday: 'short' }).format(new Date(s.count_date + 'T00:00:00')).toUpperCase(): ''} for {s.count_date ?new Intl.DateTimeFormat('en-US', { weekday: 'short' }).format(new Date(s.count_date + 'T00:00:00').getTime() + 86400000).toUpperCase(): ''} </span>
                  <span className="inv-template-meta">
                    {formatDate(s.count_date)} · {s.location_name}
                  </span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  <span className={`badge ${s.status === 'submitted' ? 'badge-success' : 'badge-warning'}`}>
                    {s.status === 'submitted' ? 'Submitted' : 'Draft'}
                  </span>
                  {(s.status === 'draft' || isAdmin) && (
                    <button
                      className="btn btn-ghost btn-sm"
                      style={{ color: 'var(--error)' }}
                      onClick={e => handleDeleteDraft(e, s.id)}
                    >
                      Delete
                    </button>
                  )}
                  <span style={{ color: 'var(--text-muted)', fontSize: '0.8rem' }}>→</span>
                </div>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
