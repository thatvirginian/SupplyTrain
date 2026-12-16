import { useState, useEffect, useCallback } from 'react'
import axios from 'axios'
import '../../../core/styles/shared-ui.css'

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
            Receiving cutoff for commissary deliveries. Until the cutoff, the store can change what it
            received; after it, a delivered order is marked received automatically.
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
    </div>
  )
}
