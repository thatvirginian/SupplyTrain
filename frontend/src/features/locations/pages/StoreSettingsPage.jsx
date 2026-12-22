import { useState, useEffect, useCallback } from 'react'
import axios from 'axios'
import '../../../core/styles/shared-ui.css'
import { todayLocal, formatDate } from '../../../core/utils/dateUtils.js'

// Admin → Store Settings. Per store: the cutoff time for COMMISSARY deliveries.
// After the cutoff, a delivered order is marked received automatically (a
// delivery after the cutoff gets until the end of that day). Blank = end of day.
// Outside vendors (PFG, Leonard...) always use end of day.

function CutoffRow({ loc, onSaved }) {
  const [value, setValue] = useState(loc.commissary_cutoff || '')
  const [state, setState] = useState(null)        // null | 'saving' | 'saved' | error text

  useEffect(() => { setValue(loc.commissary_cutoff || '') }, [loc.commissary_cutoff])

  const save = async (next) => {
    if ((next || '') === (loc.commissary_cutoff || '')) return
    setState('saving')
    try {
      await axios.put(`/api/locations/${loc.store_guid}/receiving-settings`, { commissary_cutoff: next || null })
      setState('saved')
      onSaved()
    } catch (e) {
      setValue(loc.commissary_cutoff || '')
      setState(e.response?.data?.error || 'Could not save')
    }
  }

  return (
    <tr>
      <td>
        <strong>{loc.location_name}</strong>
        {loc.abbreviation && <span style={{ color: 'var(--text-muted)', marginLeft: '0.4rem' }}>{loc.abbreviation}</span>}
      </td>
      <td>
        <input className="input" type="time" value={value} style={{ maxWidth: 140 }}
          onChange={e => setValue(e.target.value)}
          onBlur={e => save(e.target.value)} />
        {value && (
          <button className="btn btn-ghost btn-sm" style={{ marginLeft: '0.5rem' }}
            onClick={() => { setValue(''); save('') }}>End of day</button>
        )}
      </td>
      <td style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
        {!value && state !== 'saving' && 'End of day'}
        {state === 'saving' && 'Saving...'}
        {state === 'saved' && value && 'Saved'}
        {state && !['saving', 'saved'].includes(state) && <span style={{ color: 'var(--error)' }}>{state}</span>}
      </td>
    </tr>
  )
}

// Per store (Dec 22): let the store's staff pick the count date on Count Sheets, through
// an end date (holidays / holiday weeks: open a sheet on a day it isn't scheduled;
// admins then correct the count day / delivery day). Turns itself off after the end date.
const addDays = (d, n) => {
  const x = new Date(d + 'T12:00:00'); x.setDate(x.getDate() + n)
  return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`
}

function CountDateRow({ loc, onSaved }) {
  const today  = todayLocal()
  const saved  = loc.count_date_open_until || ''
  const isOn   = !!saved && saved >= today
  const [until, setUntil] = useState(isOn ? saved : '')
  const [state, setState] = useState(null)        // null | 'saving' | error text

  useEffect(() => { setUntil(loc.count_date_open_until && loc.count_date_open_until >= todayLocal() ? loc.count_date_open_until : '') },
    [loc.count_date_open_until])

  const save = async (next) => {
    setState('saving')
    try {
      await axios.put(`/api/locations/${loc.store_guid}/receiving-settings`, { count_date_open_until: next || null })
      setState(null)
      onSaved()
    } catch (e) {
      setUntil(isOn ? saved : '')
      setState(e.response?.data?.error || 'Could not save')
    }
  }

  const toggle = () => {
    if (isOn || until) { setUntil(''); save('') }
    else { const d = addDays(today, 7); setUntil(d); save(d) }
  }

  return (
    <tr>
      <td>
        <strong>{loc.location_name}</strong>
        {loc.abbreviation && <span style={{ color: 'var(--text-muted)', marginLeft: '0.4rem' }}>{loc.abbreviation}</span>}
      </td>
      <td>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', cursor: 'pointer' }}>
          <input type="checkbox" checked={!!until} onChange={toggle} disabled={state === 'saving'} />
          {until ? 'On' : 'Off'}
        </label>
      </td>
      <td>
        {until && (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
            through
            <input className="input" type="date" value={until} min={today} style={{ maxWidth: 160 }}
              onChange={e => setUntil(e.target.value)}
              onBlur={e => { if (e.target.value && e.target.value !== saved) save(e.target.value) }} />
          </span>
        )}
      </td>
      <td style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
        {state === 'saving' && 'Saving...'}
        {state && state !== 'saving' && <span style={{ color: 'var(--error)' }}>{state}</span>}
        {!state && !until && saved && saved < today && `Ended ${formatDate(saved)}`}
      </td>
    </tr>
  )
}

export default function StoreSettingsPage() {
  const [rows,  setRows]  = useState(null)
  const [error, setError] = useState(null)

  const load = useCallback(async () => {
    try {
      setRows((await axios.get('/api/locations/receiving-settings')).data)
    } catch (e) {
      setError(e.response?.data?.error || 'Could not load the store settings.')
    }
  }, [])

  useEffect(() => { load() }, [load])

  const stores = (rows || []).filter(r => !r.is_commissary)

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Store Settings</h1>
          <p className="page-subtitle">
            Receiving cutoff for commissary deliveries, and when a store may pick its own count date.
          </p>
        </div>
      </div>

      {error && <div className="alert alert-error">{error}</div>}

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Commissary delivery cutoff</h2>
        </div>
        {rows === null ? <div className="spinner">Loading...</div> : (
          <div className="table-wrap" style={{ border: 'none', borderRadius: 0 }}>
            <table>
              <thead>
                <tr><th>Store</th><th>Cutoff</th><th></th></tr>
              </thead>
              <tbody>
                {stores.map(loc => <CutoffRow key={loc.store_guid} loc={loc} onSaved={load} />)}
              </tbody>
            </table>
          </div>
        )}
        <div className="card-body" style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
          A delivery dropped off after the cutoff gets until the end of that day. Outside vendors are
          always received automatically at the end of the day.
        </div>
      </div>

      <div className="card" style={{ marginTop: '1rem' }}>
        <div className="card-header">
          <h2 className="card-title">Store picks the count date</h2>
        </div>
        {rows === null ? <div className="spinner">Loading...</div> : (
          <div className="table-wrap" style={{ border: 'none', borderRadius: 0 }}>
            <table>
              <thead>
                <tr><th>Store</th><th>Pick date</th><th>Until</th><th></th></tr>
              </thead>
              <tbody>
                {stores.map(loc => <CountDateRow key={loc.store_guid} loc={loc} onSaved={load} />)}
              </tbody>
            </table>
          </div>
        )}
        <div className="card-body" style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
          For holidays: while on, the store can change the count date on Count Sheets to open a sheet
          on a day it isn't normally scheduled. Afterwards, correct the count day on the inventory
          (Edit date &amp; time) and the delivery day on the order (Edit times). Turns off by itself after
          the end date. Inventories always use the current count day.
        </div>
      </div>
    </div>
  )
}
