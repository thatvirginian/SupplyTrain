// =============================================================================
// features/toast_mapping/components/MappingEditor.jsx
// =============================================================================
// Map one Toast item or option: what it uses each time it is sold (products
// and/or recipes, + or - amounts), or "uses nothing". A mapping belongs to the
// GUID and applies everywhere it is sold (user, 2026-12-09).
//
// Dated like recipes: saving starts the new mapping on a date (default today);
// the one before ends the day before; the same start date corrects it.
// History: change a start date (backdate), end a mapping, or delete a mistake.
// Rules the import made for one place only (a menu group ...) are listed under
// "Other rules" so they can be seen, ended or deleted.
//   <MappingEditor guid="…" role="item"|"option" name="Coke" onClose onSaved />
// Data: GET/POST /api/toast-map/rules, PUT /api/toast-map/rules/:id/dates,
//       POST /api/toast-map/rules/:id/end, DELETE /api/toast-map/rules/:id,
//       GET /api/recipes/line-options
// =============================================================================
import { useState, useEffect, useCallback } from 'react'
import axios from 'axios'
import LinePicker from '../../recipes/components/LinePicker.jsx'

const errText = (e) => [e.response?.data?.error || 'Something went wrong.', ...(e.response?.data?.errors || [])].join(' ')
const num = (v) => (v === null || v === undefined || v === '') ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 })
const today = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
const dayBefore = (s) => { const d = new Date(`${s}T12:00:00`); d.setDate(d.getDate() - 1); return d.toISOString().slice(0, 10) }
const covers = (r, day) => r.effective_from <= day && (!r.effective_to || r.effective_to >= day)
let seq = 0
const nextKey = () => `m${++seq}`
const emptyLine = () => ({ key: nextKey(), kind: null, id: null, name: '', quantity: '', unit_id: '', units: [], note: null, unresolved: false })

export const linesText = (rule) => {
  if (!rule) return ''
  if (rule.no_usage) return 'uses nothing'
  return rule.lines.map(l => `${Number(l.entered_quantity) > 0 ? '+' : ''}${num(l.entered_quantity)} ${l.entered_unit || ''} ${l.product_name || l.recipe_name || '(to fix)'}`).join(', ')
}

async function toLines(rule) {
  if (!rule) return [emptyLine()]
  const pids = [...new Set(rule.lines.filter(l => l.product_id).map(l => l.product_id))]
  const rids = [...new Set(rule.lines.filter(l => l.recipe_id).map(l => l.recipe_id))]
  let pu = {}, ru = {}
  if (pids.length || rids.length) {
    const r = await axios.get('/api/recipes/line-options', { params: { product_ids: pids.join(','), recipe_ids: rids.join(',') } })
    pu = r.data.product_units; ru = r.data.recipe_units
  }
  const lines = rule.lines.map(l => ({
    key: nextKey(),
    kind: l.product_id ? 'product' : l.recipe_id ? 'recipe' : null,
    id: l.product_id || l.recipe_id || null,
    name: l.product_name || l.recipe_name || '',
    quantity: String(l.entered_quantity ?? ''),
    unit_id: l.entered_unit_id ? String(l.entered_unit_id) : '',
    units: (l.product_id ? pu[String(l.product_id)] : l.recipe_id ? ru[String(l.recipe_id)] : null) || [],
    note: l.note || null,
    unresolved: !!l.note,
  }))
  return lines.length ? lines : [emptyLine()]
}

export default function MappingEditor({ guid, role, name, onClose, onSaved }) {
  const [rules, setRules] = useState(null)
  const [lines, setLines] = useState([])
  const [noUsage, setNoUsage] = useState(false)
  const [start, setStart] = useState(today())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [moving, setMoving] = useState(null)     // {id, date}
  const [ending, setEnding] = useState(null)     // {id, date}
  const [deleting, setDeleting] = useState(null) // rule id

  // The "everywhere" chain for this GUID as sold in this role. If the import made an
  // "any" rule (item AND option), keep using it so there is only one chain.
  const pick = (rs) => {
    const everywhere = rs.filter(r => r.context_type === 'default' && (r.applies_to === role || r.applies_to === 'any'))
    const appliesTo = everywhere.some(r => r.applies_to === role) || !everywhere.length ? role : 'any'
    const chain = everywhere.filter(r => r.applies_to === appliesTo).sort((a, b) => b.effective_from.localeCompare(a.effective_from))
    const others = rs.filter(r => !chain.includes(r))
    return { appliesTo, chain, others, current: chain.find(r => covers(r, today())) || null }
  }

  const load = useCallback(async () => {
    try {
      const r = await axios.get('/api/toast-map/rules', { params: { guid } })
      setRules(r.data.rules)
      const { current, chain } = pick(r.data.rules)
      const base = current || chain[0] || null
      setLines(await toLines(base))
      setNoUsage(!!base?.no_usage)
      setError(null)
    } catch (e) { setError(errText(e)) }
  }, [guid])   // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { load() }, [load])

  const done = async (msg) => { setNotice(msg); await load(); onSaved && onSaved() }
  const setLine = (key, patch) => setLines(ls => ls.map(l => l.key === key ? { ...l, ...patch } : l))

  if (!rules) {
    return (
      <div className="modal-overlay" onClick={onClose}>
        <div className="modal tm-map-modal" onClick={e => e.stopPropagation()}>
          <div className="modal-body">{error ? <div className="alert alert-error">{error}</div> : <p className="tm-muted">Loading…</p>}</div>
        </div>
      </div>
    )
  }

  const { appliesTo, chain, others, current } = pick(rules)

  const save = async () => {
    setBusy(true); setError(null)
    try {
      const r = await axios.post('/api/toast-map/rules', {
        toast_guid: guid, applies_to: appliesTo, context_type: 'default', toast_name: name,
        no_usage: noUsage, effective_from: start,
        lines: noUsage ? [] : lines.filter(l => l.id || l.unresolved).map(l => ({
          product_id: l.kind === 'product' ? l.id : null, recipe_id: l.kind === 'recipe' ? l.id : null,
          quantity: l.quantity === '' || l.quantity === '-' ? null : Number(l.quantity),
          unit_id: l.unit_id ? Number(l.unit_id) : null, note: l.unresolved ? l.note : null, unresolved: l.unresolved,
        })),
      })
      await done(r.data.kind === 'correction' ? `Saved as a correction from ${r.data.effective_from}.`
        : `Saved. Used from ${r.data.effective_from}.` + (r.data.kind === 'backdated' ? ' Reports for those days now use it.' : ''))
    } catch (e) { setError(errText(e)) } finally { setBusy(false) }
  }
  const act = async (fn, msg) => {
    setBusy(true); setError(null)
    try { await fn(); setMoving(null); setEnding(null); setDeleting(null); await done(msg) }
    catch (e) { setError(errText(e)) } finally { setBusy(false) }
  }

  const effect = () => {
    if (!start) return ''
    const same = chain.find(r => r.effective_from === start)
    if (same) return `A mapping already starts ${start}. This corrects it.`
    const before = chain.find(r => r.effective_from < start && covers(r, start))
    const after = chain.filter(r => r.effective_from > start).sort((a, b) => a.effective_from.localeCompare(b.effective_from))[0]
    const parts = [`Used from ${start}${after ? ` until ${dayBefore(after.effective_from)}` : ' on'}.`]
    if (before) parts.push(`The mapping before it ends ${dayBefore(start)}.`)
    if (start < today()) parts.push('The start is in the past, so reports pulled from now on use it for those days.')
    if (!chain.length) parts.push('This is the first mapping for it.')
    return parts.join(' ')
  }

  const ruleRow = (r, other = false) => (
    <tr key={r.id}>
      <td>
        {moving?.id === r.id ? (
          <span className="tm-inline">
            <input className="input tm-date" type="date" value={moving.date} onChange={e => setMoving({ ...moving, date: e.target.value })} />
            <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => act(() => axios.put(`/api/toast-map/rules/${r.id}/dates`, { effective_from: moving.date }), `Start moved to ${moving.date}.`)}>Save</button>
            <button className="btn btn-ghost btn-sm" onClick={() => setMoving(null)}>Cancel</button>
          </span>
        ) : <>{r.effective_from}{r.effective_to ? ` – ${r.effective_to}` : ' on'}{covers(r, today()) && <span className="badge badge-neutral tm-today">today</span>}</>}
      </td>
      <td>
        {other && <span className="tm-muted">{r.context_type === 'default' ? `as ${r.applies_to}` : `only in ${r.context_type.replace('_', ' ')} ${r.context_name || ''}`}: </span>}
        {linesText(r)}
      </td>
      <td className="tm-rule-actions">
        {ending?.id === r.id ? (
          <span className="tm-inline">
            <span className="tm-muted">Last day</span>
            <input className="input tm-date" type="date" value={ending.date} onChange={e => setEnding({ ...ending, date: e.target.value })} />
            <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => act(() => axios.post(`/api/toast-map/rules/${r.id}/end`, { last_day: ending.date }), `Ends after ${ending.date}.`)}>End</button>
            <button className="btn btn-ghost btn-sm" onClick={() => setEnding(null)}>Cancel</button>
          </span>
        ) : deleting === r.id ? (
          <span className="tm-inline">
            <span className="tm-unmapped">Delete it, as if it never existed?</span>
            <button className="btn btn-danger btn-sm" disabled={busy} onClick={() => act(() => axios.delete(`/api/toast-map/rules/${r.id}`), 'Deleted.')}>Delete</button>
            <button className="btn btn-ghost btn-sm" onClick={() => setDeleting(null)}>Cancel</button>
          </span>
        ) : (
          <>
            {!other && <button className="btn btn-ghost btn-sm" onClick={() => setMoving({ id: r.id, date: r.effective_from })}>Change start</button>}
            {!r.effective_to && <button className="btn btn-ghost btn-sm" onClick={() => setEnding({ id: r.id, date: dayBefore(today()) })}>End</button>}
            <button className="btn btn-ghost btn-sm" onClick={() => setDeleting(r.id)}>Delete</button>
          </>
        )}
      </td>
    </tr>
  )

  const toFix = lines.filter(l => l.unresolved).length

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal tm-map-modal" onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">Map {name || 'this'} <span className="tm-muted">({role === 'item' ? 'item' : 'option'})</span></h2>
          <button className="btn btn-ghost" onClick={onClose}>✕</button>
        </div>
        <div className="modal-body">
          {notice && <div className="alert alert-success">{notice}</div>}
          {error && <div className="alert alert-error">{error}</div>}
          <p className="tm-hint">
            {current ? <>Today it uses: <b>{linesText(current)}</b>.</> : 'No mapping today.'}{' '}
            Each time it is sold{role === 'option' ? ' (picked as an option)' : ''}, everywhere it is on the menu.
          </p>

          <label className="tm-check">
            <input type="checkbox" checked={noUsage} onChange={e => setNoUsage(e.target.checked)} />
            Uses nothing (comps, fees, or "usage comes from its options")
          </label>

          {!noUsage && (
            <div className="tm-map-lines">
              <div className="tm-map-line tm-map-head"><span>Uses</span><span>Amount</span><span>Unit</span><span /></div>
              {lines.map(l => (
                <div key={l.key} className={`tm-map-wrap ${l.unresolved ? 'is-fix' : ''}`}>
                  <div className="tm-map-line">
                    <LinePicker value={l.name} onPick={it => setLine(l.key, {
                      kind: it.kind, id: it.id, name: it.name, units: it.units, unresolved: false, note: null,
                      unit_id: String((it.units.find(u => u.is_base || u.is_yield) || it.units[0] || {}).id || ''),
                    })} />
                    <input className="input tm-qty" inputMode="decimal" value={l.quantity} placeholder="0"
                      onChange={e => setLine(l.key, { quantity: e.target.value.replace(/[^0-9.-]/g, '').replace(/(?!^)-/g, ''), unresolved: false })} />
                    <select className="input" value={l.unit_id} onChange={e => setLine(l.key, { unit_id: e.target.value, unresolved: false })}>
                      <option value="">unit…</option>
                      {l.units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
                    </select>
                    <button className="btn btn-ghost btn-sm" title="Remove line" onClick={() => setLines(ls => ls.filter(x => x.key !== l.key))}>✕</button>
                  </div>
                  {l.unresolved && <div className="tm-unmapped">To fix: {l.note}. Pick the product and unit, or remove the line.</div>}
                </div>
              ))}
              <button className="btn btn-ghost btn-sm" onClick={() => setLines(ls => [...ls, emptyLine()])}>+ Add a line</button>
              <p className="tm-hint">
                Use a minus amount for "No …" options (No cheese = -1 oz cheese).
                {toFix > 0 && ` ${toFix} line${toFix === 1 ? '' : 's'} still to fix; kept as they are until fixed.`}
              </p>
            </div>
          )}

          <div className="tm-inline tm-map-save">
            <span className="tm-muted">Use it from</span>
            <input className="input tm-date" type="date" value={start} onChange={e => setStart(e.target.value)} />
            <button className="btn btn-primary" onClick={save} disabled={busy || !start}>{busy ? 'Saving…' : 'Save mapping'}</button>
          </div>
          <p className="tm-hint">{effect()}</p>

          {chain.length > 0 && (
            <>
              <div className="tm-detail-title">History</div>
              <div className="table-wrap"><table><tbody>{chain.map(r => ruleRow(r))}</tbody></table></div>
            </>
          )}
          {others.length > 0 && (
            <>
              <div className="tm-detail-title">Other rules for this GUID</div>
              <p className="tm-hint">Made by the import for one place only, or for the other way it is sold. The most specific one wins where it applies.</p>
              <div className="table-wrap"><table><tbody>{others.map(r => ruleRow(r, true))}</tbody></table></div>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
