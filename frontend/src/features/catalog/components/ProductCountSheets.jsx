import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { Link } from 'react-router-dom'
import axios from 'axios'
import './ProductCountSheets.css'

// "Count Sheets" button + popup on the product page (admin), next to Par Levels.
// Where and when this product is counted, store by store, read from the order
// sheet templates, and bulk changes to those templates in one save:
//   Add to stores…    put it on chosen templates of the ticked stores
//   Move for stores…  take it off some templates, put it on others
//   Change units…     the count units of its lines
// Templates decide how and when it's counted, never who it's ordered from:
// the vendor shown is the store's vendor item (Location Assignments), greyed.
// The button shows how many templates it's on, and a warning badge when a
// location counts it twice on the same day.
// Backend: features/catalog/product_count_sheet_routes.py

const NEW_SECTION = '__new__'
const NO_ADD      = '__none__'   // Move: take off only, put on nothing at this location

function unitNames(units) {
  return units?.length ? units.map(u => u.name).join(', ') : 'no units'
}

export default function ProductCountSheets({ productId }) {
  const [data,     setData]     = useState(null)
  const [error,    setError]    = useState(null)
  const [open,     setOpen]     = useState(false)
  const [selected, setSelected] = useState(() => new Set())   // location_ids
  const [mode,     setMode]     = useState(null)              // 'add' | 'move' | 'units'
  const [takeOff,  setTakeOff]  = useState(() => new Set())   // item_ids (move)
  const [targets,  setTargets]  = useState({})                // location_id -> [plan, ...] (add / move)
  const [unitEdit, setUnitEdit] = useState({})                // item_id -> [unit_id] (units)
  const [tplCache, setTplCache] = useState({})                // template_id -> sections with items
  const [saving,   setSaving]   = useState(false)
  const [message,  setMessage]  = useState(null)
  const [showAllWarn, setShowAllWarn] = useState(false)
  const panelRef = useRef(null)

  // Bring the action panel into view when it opens (it sits under the table)
  useEffect(() => {
    if (mode) panelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [mode])

  const load = useCallback(async () => {
    try {
      const res = await axios.get(`/api/products/${productId}/count-sheets`)
      setData(res.data)
      setError(null)
    } catch (e) {
      setError(e.response?.data?.error || 'Could not load the count sheets.')
    }
  }, [productId])

  useEffect(() => { load() }, [load])

  const locations = data?.locations || []
  const withLines = locations.filter(l => l.lines.length)
  const without   = locations.filter(l => !l.lines.length)
  const locById   = useMemo(() => Object.fromEntries(locations.map(l => [l.location_id, l])), [locations])
  const warnItems = useMemo(() => new Set((data?.warnings || []).flatMap(w => w.item_ids)), [data])
  const templateCount = useMemo(
    () => new Set(withLines.flatMap(l => l.lines.map(x => x.template_id))).size, [withLines])
  const unitChoices = data?.unit_choices || []

  const selLocs   = [...selected].map(id => locById[id]).filter(Boolean)
  const selLines  = selLocs.flatMap(l => l.lines.map(x => ({ ...x, location_id: l.location_id, location_name: l.location_name })))

  const toggleLoc = (id) => setSelected(s => {
    const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n
  })

  // ── Default units for a new line at a store: its current line's units, else the
  //    product's inventory unit, else the base unit
  const defaultUnits = (loc) => {
    const first = loc.lines[0]
    if (first?.units?.length) return first.units.map(u => u.unit_id)
    const inv = unitChoices.find(u => u.id === data?.product?.inventory_unit_id)
    const base = unitChoices.find(u => u.is_base)
    return [(inv || base || unitChoices[0])?.id].filter(Boolean)
  }

  const loadTemplate = async (templateId) => {
    if (!templateId || tplCache[templateId]) return
    try {
      const res = await axios.get(`/api/sheet-templates/${templateId}`)
      setTplCache(c => ({ ...c, [templateId]: res.data.sections || [] }))
    } catch { /* positions just fall back to "end of section" */ }
  }

  // ── Start an action ───────────────────────────────────────────────────────
  const start = (m) => {
    setMessage(null)
    setMode(m)
    if (m === 'move') setTakeOff(new Set(selLines.map(x => x.item_id)))
    if (m === 'add' || m === 'move') {
      const t = {}
      selLocs.forEach(l => { t[l.location_id] = [blankTarget(l)] })
      setTargets(t)
    }
    if (m === 'units') {
      const u = {}
      selLines.forEach(x => { u[x.item_id] = x.units.map(v => v.unit_id) })
      setUnitEdit(u)
    }
  }

  function blankTarget(loc) {
    return { template_id: '', section_id: '', new_section_name: '', after_item_id: '', unit_ids: defaultUnits(loc) }
  }

  // A location can be put on several count sheets: one row per sheet
  const setTarget = (locId, i, patch) => setTargets(t => ({
    ...t, [locId]: t[locId].map((row, k) => (k === i ? { ...row, ...patch } : row)),
  }))
  const addTargetRow    = (loc) => setTargets(t => ({ ...t, [loc.location_id]: [...t[loc.location_id], blankTarget(loc)] }))
  const removeTargetRow = (locId, i) => setTargets(t => ({ ...t, [locId]: t[locId].filter((_, k) => k !== i) }))

  // Section for a sheet: same name as where it's counted now at this location, else the first one
  const sheetPlan = (loc, templateId) => {
    const tpl = loc.templates.find(t => String(t.template_id) === String(templateId))
    const now = loc.lines[0]?.section_name?.toLowerCase()
    const match = tpl?.sections.find(s => s.name.toLowerCase() === now) || tpl?.sections[0]
    return { template_id: String(templateId), section_id: match ? String(match.id) : (tpl ? NEW_SECTION : ''),
             new_section_name: '', after_item_id: '' }
  }

  const pickTemplate = (loc, i, templateId) => {
    if (templateId === NO_ADD) {
      setTargets(t => ({ ...t, [loc.location_id]: [{ ...blankTarget(loc), template_id: NO_ADD }] }))
      return
    }
    setTarget(loc.location_id, i, sheetPlan(loc, templateId))
    loadTemplate(templateId)
  }

  // "All its count sheets": one row for every sheet this location can take it on
  const pickAll = (loc) => {
    const units = defaultUnits(loc)
    const rows = targetOptions(loc).map(o => ({ ...sheetPlan(loc, o.template_id), unit_ids: units }))
    setTargets(t => ({ ...t, [loc.location_id]: rows.length ? rows : [blankTarget(loc)] }))
    rows.forEach(r => loadTemplate(r.template_id))
  }

  // Templates a store can put it on: its templates without the product, plus any it's
  // being taken off (moving within a template)
  const targetOptions = (loc) => loc.templates.filter(t =>
    !t.has_product || (mode === 'move' && loc.lines.some(x => x.template_id === t.template_id && takeOff.has(x.item_id))))

  // ── What the save will send, and what it will change ──────────────────────
  const plan = (() => {
    if (!mode || !data) return null
    if (mode === 'units') {
      const set_units = Object.entries(unitEdit)
        .filter(([iid, ids]) => {
          const line = selLines.find(x => String(x.item_id) === iid)
          return line && ids.join(',') !== line.units.map(u => u.unit_id).join(',')
        })
        .map(([iid, ids]) => ({ item_id: Number(iid), unit_ids: ids }))
      const missing = set_units.some(s => !s.unit_ids.length)
      return { body: { set_units }, count: set_units.length, ok: set_units.length > 0 && !missing,
               problem: missing ? 'Every line needs at least one count unit.' : null }
    }
    const remove = mode === 'move' ? [...takeOff] : []
    const adds = [], byTemplate = {}, problems = []
    Object.entries(targets).forEach(([locId, rows]) => rows.forEach(t => {
      const loc = locById[locId]
      if (t.template_id === NO_ADD) return
      if (!t.template_id) { problems.push(`${loc.location_name}: pick a count sheet.`); return }
      if (t.section_id === NEW_SECTION && !t.new_section_name.trim()) { problems.push(`${loc.location_name}: name the new section.`); return }
      if (!t.unit_ids.length) { problems.push(`${loc.location_name}: pick a count unit.`); return }
      const key = String(t.template_id)
      if (byTemplate[key]) { byTemplate[key].stores.push(loc.location_name); return }   // shared template: added once
      byTemplate[key] = { stores: [loc.location_name] }
      adds.push({
        template_id: Number(t.template_id),
        section_id: t.section_id && t.section_id !== NEW_SECTION ? Number(t.section_id) : null,
        new_section_name: t.section_id === NEW_SECTION ? t.new_section_name.trim() : '',
        after_item_id: t.after_item_id ? Number(t.after_item_id) : null,
        unit_ids: t.unit_ids,
      })
    }))
    // Other stores a change also reaches (shared templates)
    const chosen = new Set(Object.keys(targets))
    const others = new Set()
    selLines.filter(x => remove.includes(x.item_id)).forEach(x => x.shared_with.forEach(s => others.add(s)))
    adds.forEach(a => {
      const loc = selLocs.find(l => l.templates.some(t => t.template_id === a.template_id))
      loc?.templates.find(t => t.template_id === a.template_id)?.shared_with.forEach(s => others.add(s))
    })
    chosen.forEach(id => others.delete(locById[id]?.abbreviation || locById[id]?.location_name))
    const shared = Object.values(byTemplate).filter(b => b.stores.length > 1)
    return {
      body: { remove_item_ids: remove, add: adds },
      removes: new Set(remove).size, adds: adds.length, others: [...others], shared,
      ok: problems.length === 0 && (remove.length > 0 || adds.length > 0),
      problem: problems[0] || null,
    }
  })()

  const apply = async () => {
    if (!plan?.ok) return
    setSaving(true)
    setError(null)
    try {
      const res = await axios.post(`/api/products/${productId}/count-sheets/apply`, plan.body)
      const r = res.data
      setMessage(mode === 'units'
        ? `Count units changed on ${r.units_changed} line${r.units_changed === 1 ? '' : 's'}.`
        : `Done: removed from ${r.removed} line${r.removed === 1 ? '' : 's'}, added to ${r.added.length} count sheet${r.added.length === 1 ? '' : 's'}. Check pars for any new count days; the vendor was not changed.`)
      setMode(null)
      setSelected(new Set())
      await load()
    } catch (e) {
      setError(e.response?.data?.error || 'Save failed. Nothing was changed.')
    } finally {
      setSaving(false)
    }
  }

  // ── Render helpers ────────────────────────────────────────────────────────
  const unitChips = (value, onChange) => (
    <div className="pcs-chips">
      {unitChoices.map(u => {
        const on = value.includes(u.id)
        return (
          <button key={u.id} type="button" className={`pcs-chip ${on ? 'on' : ''}`}
            onClick={() => onChange(on ? value.filter(v => v !== u.id) : [...value, u.id])}>
            {u.name}
          </button>
        )
      })}
    </div>
  )

  const targetRow = (loc) => {
    const rows = targets[loc.location_id] || []
    const opts = targetOptions(loc)
    const removeOnly = rows.length === 1 && rows[0].template_id === NO_ADD
    const picked = rows.map(r => String(r.template_id))
    const canAddRow = !removeOnly && opts.some(o => !picked.includes(String(o.template_id)))
    return (
      <div className="pcs-target" key={loc.location_id}>
        <div className="pcs-target-head">
          <span className="pcs-target-store">{loc.location_name}</span>
          {opts.length > 1 && (
            <button type="button" className="pcs-link" onClick={() => pickAll(loc)}>All its count sheets</button>
          )}
        </div>
        {rows.map((t, i) => {
          const tpl = loc.templates.find(x => String(x.template_id) === String(t.template_id))
          const secItems = (tplCache[t.template_id] || []).find(s => String(s.id) === String(t.section_id))?.items || []
          const others = picked.filter((_, k) => k !== i)
          return (
            <div className="pcs-target-sheet" key={i}>
              <div className="pcs-target-row">
                <select className="input" value={t.template_id} onChange={e => pickTemplate(loc, i, e.target.value)}>
                  <option value="">{opts.length ? 'Pick a count sheet…' : 'No other count sheets at this location'}</option>
                  {mode === 'move' && i === 0 && <option value={NO_ADD}>Don’t put it on anything (remove only)</option>}
                  {opts.filter(o => !others.includes(String(o.template_id))).map(o => (
                    <option key={o.template_id} value={o.template_id}>
                      {o.name} · {o.schedule.label}{o.shared_with.length ? ` · shared with ${o.shared_with.join(', ')}` : ''}
                    </option>
                  ))}
                </select>
                {rows.length > 1 && (
                  <button type="button" className="btn btn-ghost btn-sm pcs-row-x" aria-label="Remove this count sheet"
                    onClick={() => removeTargetRow(loc.location_id, i)}>✕</button>
                )}
              </div>
              {tpl && (
                <div className="pcs-target-row">
                  <select className="input" value={t.section_id}
                    onChange={e => setTarget(loc.location_id, i, { section_id: e.target.value, after_item_id: '' })}>
                    {tpl.sections.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
                    <option value={NEW_SECTION}>+ New section…</option>
                  </select>
                  {t.section_id === NEW_SECTION ? (
                    <input className="input" placeholder="New section name" value={t.new_section_name}
                      onChange={e => setTarget(loc.location_id, i, { new_section_name: e.target.value })} />
                  ) : (
                    <select className="input" value={t.after_item_id}
                      onChange={e => setTarget(loc.location_id, i, { after_item_id: e.target.value })}>
                      <option value="">End of section</option>
                      {secItems.filter(it => it.product_id !== Number(productId)).map(it => (
                        <option key={it.id} value={it.id}>After {it.product_name}</option>
                      ))}
                    </select>
                  )}
                </div>
              )}
              {tpl && unitChips(t.unit_ids || [], ids => setTarget(loc.location_id, i, { unit_ids: ids }))}
            </div>
          )
        })}
        {canAddRow && (
          <button type="button" className="pcs-link pcs-add-row" onClick={() => addTargetRow(loc)}>+ Another count sheet</button>
        )}
      </div>
    )
  }

  // ── Render ────────────────────────────────────────────────────────────────
  const summary = data
    ? `Counted at ${withLines.length} of ${locations.length} locations · on ${templateCount} count sheet${templateCount === 1 ? '' : 's'}`
      + (data.warnings.length ? ` · ${data.warnings.length} warning${data.warnings.length === 1 ? '' : 's'}` : '')
    : 'Loading…'

  const close = () => { if (!saving) { setOpen(false); setMode(null); setSelected(new Set()); setMessage(null) } }

  return (
    <>
      <button className="btn btn-secondary pcs-open-btn" onClick={() => setOpen(true)}
        title={data ? summary : 'Count sheets this product is on'}>
        Count Sheets
        {data && <span className="pcs-count">{templateCount}</span>}
        {data?.warnings.length > 0 && (
          <span className="pcs-warn-badge" title={`${data.warnings.length} same-day double count${data.warnings.length === 1 ? '' : 's'}`}>
            ⚠ {data.warnings.length}
          </span>
        )}
      </button>

      {open && (
        <div className="modal-overlay" onClick={close}>
          <div className="modal" style={{ maxWidth: '1100px', width: '95vw' }} onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <div>
                <h2 className="modal-title">Count Sheets{data ? ` — ${data.product.name}` : ''}</h2>
                <p className="page-subtitle" style={{ margin: 0 }}>{summary}</p>
              </div>
              <button className="btn btn-ghost" onClick={close}>✕</button>
            </div>
            <div className="modal-body pcs-body">
              {error && <div className="alert alert-error">{error}</div>}
              {!data && !error && <div className="spinner">Loading count sheets...</div>}
              {message && <div className="alert alert-success">{message}</div>}

              {data && (
                <>
                  <div className="pcs-toolbar">
                    <span className="pcs-muted">{selected.size ? `${selected.size} selected` : 'Tick stores to change'}</span>
                    <span className="pcs-spacer" />
                    <button className="btn btn-secondary btn-sm" disabled={!selected.size || saving} onClick={() => start('add')}>Add to stores…</button>
                    <button className="btn btn-secondary btn-sm" disabled={!selLines.length || saving} onClick={() => start('move')}>Move for stores…</button>
                    <button className="btn btn-secondary btn-sm" disabled={!selLines.length || saving} onClick={() => start('units')}>Change units…</button>
                  </div>

                  {data.warnings.length > 0 && (
                    <div className="alert alert-warning pcs-warning">
                      <strong>Counted twice on the same day</strong> (each sheet makes its own order):
                      <ul>
                        {(showAllWarn ? data.warnings : data.warnings.slice(0, 2)).map((w, i) => <li key={i}>{w.message}</li>)}
                      </ul>
                      {data.warnings.length > 2 && (
                        <button type="button" className="pcs-link" onClick={() => setShowAllWarn(v => !v)}>
                          {showAllWarn ? 'Show fewer' : `Show all ${data.warnings.length}`}
                        </button>
                      )}
                    </div>
                  )}

                  <div className="pcs-table-wrap">
                    <table className="pcs-table">
                      <thead>
                        <tr><th></th><th>Location</th><th>Count sheet</th><th>Counted</th><th>Section</th><th>Units</th><th>Ordered from</th></tr>
                      </thead>
                      <tbody>
                        {withLines.map(loc => loc.lines.map((x, i) => (
                          <tr key={`${loc.location_id}-${x.item_id}`}
                            className={`${i === 0 ? 'pcs-first' : ''} ${warnItems.has(x.item_id) ? 'pcs-warn-row' : ''} ${selected.has(loc.location_id) ? 'pcs-sel' : ''}`}>
                            <td>{i === 0 && (
                              <input type="checkbox" checked={selected.has(loc.location_id)}
                                disabled={!!mode} onChange={() => toggleLoc(loc.location_id)} aria-label={`Select ${loc.location_name}`} />
                            )}</td>
                            <td className="pcs-store">{i === 0 ? loc.location_name : ''}</td>
                            <td>
                              <Link to={`/sheet-templates/${x.template_id}`}>{x.template_name}</Link>
                              {x.shared_with.length > 0 && <span className="pcs-shared">shared: {x.shared_with.join(', ')}</span>}
                            </td>
                            <td>{x.schedule.label}</td>
                            <td>{x.section_name}</td>
                            <td>{unitNames(x.units)}</td>
                            <td className="pcs-vendor">{i === 0 && loc.vendor ? loc.vendor.vendor_name : ''}</td>
                          </tr>
                        )))}
                      </tbody>
                    </table>
                  </div>

                  {without.length > 0 && (
                    <div className="pcs-without">
                      <span className="pcs-muted">Not on any count sheet:</span>
                      {without.map(l => (
                        <label key={l.location_id} className="pcs-without-item">
                          <input type="checkbox" checked={selected.has(l.location_id)} disabled={!!mode} onChange={() => toggleLoc(l.location_id)} />
                          {l.location_name}
                        </label>
                      ))}
                    </div>
                  )}

                  {data.unassigned_lines.length > 0 && (
                    <div className="pcs-muted pcs-note">
                      Also on count sheets no location uses: {data.unassigned_lines.map(l => l.template_name).join(', ')}.
                    </div>
                  )}

                  {/* ── Action panel ── */}
                  {mode && (
                    <div className="pcs-panel" ref={panelRef}>
                      <div className="pcs-panel-title">
                        {mode === 'add' && `Add to ${selLocs.length} location${selLocs.length === 1 ? '' : 's'}`}
                        {mode === 'move' && `Move for ${selLocs.length} location${selLocs.length === 1 ? '' : 's'}`}
                        {mode === 'units' && 'Change count units'}
                      </div>

                      {mode === 'move' && (
                        <div className="pcs-panel-block">
                          <div className="form-label">Take off</div>
                          {selLines.map(x => (
                            <label key={`${x.location_id}-${x.item_id}`} className="pcs-takeoff">
                              <input type="checkbox" checked={takeOff.has(x.item_id)}
                                onChange={() => setTakeOff(s => { const n = new Set(s); n.has(x.item_id) ? n.delete(x.item_id) : n.add(x.item_id); return n })} />
                              <span><strong>{x.location_name}</strong> · {x.template_name} · {x.section_name} · {x.schedule.label}</span>
                              {x.shared_with.length > 0 && <span className="pcs-shared">also removes it for {x.shared_with.join(', ')}</span>}
                            </label>
                          ))}
                        </div>
                      )}

                      {(mode === 'add' || mode === 'move') && (
                        <div className="pcs-panel-block">
                          <div className="form-label">{mode === 'move' ? 'Put on' : 'Add to'}</div>
                          <div className="pcs-targets">
                            {selLocs.map(l => targetRow(l))}
                          </div>
                        </div>
                      )}

                      {mode === 'units' && (
                        <div className="pcs-panel-block">
                          {selLines.map(x => (
                            <div key={`${x.location_id}-${x.item_id}`} className="pcs-unit-line">
                              <span><strong>{x.location_name}</strong> · {x.template_name} · {x.section_name}
                                {x.shared_with.length > 0 && <span className="pcs-shared">shared: {x.shared_with.join(', ')}</span>}
                              </span>
                              {unitChips(unitEdit[x.item_id] || [],
                                ids => setUnitEdit(u => ({ ...u, [x.item_id]: ids })))}
                            </div>
                          ))}
                        </div>
                      )}

                      {plan && (
                        <div className="pcs-plan">
                          {mode === 'units'
                            ? `Changes units on ${plan.count} line${plan.count === 1 ? '' : 's'}.`
                            : `Removes ${plan.removes} line${plan.removes === 1 ? '' : 's'}, adds ${plan.adds}.`}
                          {plan.shared?.map((s, i) => <div key={i}>{s.stores.join(' and ')} share a count sheet: it's added once.</div>)}
                          {plan.others?.length > 0 && <div>Also changes the sheets of: {plan.others.join(', ')} (shared count sheets).</div>}
                          {mode !== 'units' && <div>Pars stay as set: check them for any new count day. The vendor is not changed.</div>}
                          {plan.problem && <div className="pcs-problem">{plan.problem}</div>}
                        </div>
                      )}

                      <div className="pcs-panel-actions">
                        <button className="btn btn-secondary btn-sm" onClick={() => setMode(null)} disabled={saving}>Cancel</button>
                        <button className="btn btn-primary btn-sm" onClick={apply} disabled={!plan?.ok || saving}>
                          {saving ? 'Saving…' : mode === 'move' ? 'Move' : mode === 'add' ? 'Add' : 'Save units'}
                        </button>
                      </div>
                    </div>
                  )}

                  <div className="pcs-muted pcs-note">
                    Count sheets decide where and when it’s counted. Who it’s ordered from is set in Location Assignments.
                  </div>
                </>
              )}
            </div>
            <div className="modal-footer">
              <button className="btn btn-secondary" onClick={close} disabled={saving}>Done</button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
