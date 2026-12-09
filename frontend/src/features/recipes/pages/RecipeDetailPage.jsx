// =============================================================================
// features/recipes/pages/RecipeDetailPage.jsx       URL: /recipes/:id   (admins)
// =============================================================================
// One recipe: its details (name, tags, makes product, notes), the version in
// use today, the DRAFT editor, publishing, version history and the change log.
//
// Editing always happens on a draft (one per recipe). "Edit recipe" copies the
// current version into the editor; "Save draft" stores it; "Publish" gives it a
// start date (default today):
//   - the version in use before ends the day before
//   - a start date in the past backdates it (reports pulled afterwards use it)
//   - the same start date as a published version corrects that version
// Lines: a product or another recipe, an amount and a unit. Lines the import
// could not use keep their note ("to fix") until someone picks a product /
// unit for them; they are saved as they were until then.
// Data: GET/PUT /api/recipes/:id, PUT/DELETE /api/recipes/:id/draft,
//       POST /api/recipes/:id/draft/publish, PUT /api/recipes/versions/:vid/dates,
//       GET /api/recipes/:id/log, GET /api/recipes/line-options, GET /api/units
// =============================================================================
import { useState, useEffect, useCallback } from 'react'
import { useParams, useNavigate, Link } from 'react-router-dom'
import axios from 'axios'
import LinePicker from '../components/LinePicker.jsx'
import '../../../core/styles/shared-ui.css'
import './RecipesPage.css'

const errText = (e) => [e.response?.data?.error || 'Something went wrong.', ...(e.response?.data?.errors || [])].join(' ')
const num = (v) => (v === null || v === undefined || v === '') ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 })
const today = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
const dayBefore = (s) => {
  const d = new Date(`${s}T12:00:00`)
  d.setDate(d.getDate() - 1)
  return d.toISOString().slice(0, 10)
}
let keySeq = 0
const nextKey = () => `l${++keySeq}`

// A version from the API -> the editor's model (with each line's unit choices).
async function toModel(v) {
  const pids = [...new Set(v.lines.filter(l => l.product_id).map(l => l.product_id))]
  const rids = [...new Set(v.lines.filter(l => l.sub_recipe_id).map(l => l.sub_recipe_id))]
  let pu = {}, ru = {}
  if (pids.length || rids.length) {
    const r = await axios.get('/api/recipes/line-options', { params: { product_ids: pids.join(','), recipe_ids: rids.join(',') } })
    pu = r.data.product_units; ru = r.data.recipe_units
  }
  return {
    yield_qty: String(v.yield_qty ?? ''),
    yield_unit_id: v.yield_unit_id ? String(v.yield_unit_id) : '',
    alt_yields: (v.alt_yields || []).map(a => ({ key: nextKey(), qty: String(a.qty), unit_id: String(a.unit_id) })),
    lines: v.lines.map(l => ({
      key: nextKey(),
      kind: l.product_id ? 'product' : l.sub_recipe_id ? 'recipe' : null,
      id: l.product_id || l.sub_recipe_id || null,
      name: l.product_name || l.sub_recipe_name || '',
      quantity: String(l.entered_quantity ?? ''),
      unit_id: l.entered_unit_id ? String(l.entered_unit_id) : '',
      units: (l.product_id ? pu[String(l.product_id)] : l.sub_recipe_id ? ru[String(l.sub_recipe_id)] : null) || [],
      note: l.note || null,
      unresolved: !!l.note,
    })),
  }
}

const emptyLine = () => ({ key: nextKey(), kind: null, id: null, name: '', quantity: '', unit_id: '', units: [], note: null, unresolved: false })

function LinesTable({ lines }) {
  if (!lines.length) return <p className="rc-muted">No lines.</p>
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Uses</th><th className="rc-num">Amount</th><th /></tr></thead>
        <tbody>
          {lines.map(l => (
            <tr key={l.id} className={l.note ? 'rc-row-fix' : ''}>
              <td>
                {l.sub_recipe_id
                  ? <><Link to={`/recipes/${l.sub_recipe_id}`}>{l.sub_recipe_name}</Link> <span className="rc-kind is-recipe">recipe</span></>
                  : (l.product_name || <span className="rc-muted">(no product)</span>)}
                {l.note && <div className="rc-fix">To fix: {l.note}</div>}
              </td>
              <td className="rc-num">{num(l.entered_quantity)} {l.entered_unit || ''}</td>
              <td className="rc-muted rc-num">{l.base_quantity !== null && l.base_unit && l.base_unit !== l.entered_unit ? `= ${num(l.base_quantity)} ${l.base_unit}` : ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function DetailsModal({ recipe, onClose, onSaved }) {
  const [form, setForm] = useState({
    name: recipe.name, tags: (recipe.tags || []).join(', '), notes: recipe.notes || '', active: recipe.active,
    makes_product_id: recipe.makes_product_id, makes_product: recipe.makes_product || '',
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const save = async () => {
    setBusy(true); setError(null)
    try {
      await axios.put(`/api/recipes/${recipe.id}`, {
        name: form.name.trim(), notes: form.notes || null, active: form.active,
        tags: form.tags.split(',').map(t => t.trim()).filter(Boolean),
        makes_product_id: form.makes_product_id || null,
      })
      onSaved()
    } catch (e) { setError(errText(e)); setBusy(false) }
  }
  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">Recipe details</h2>
          <button className="btn btn-ghost" onClick={onClose}>✕</button>
        </div>
        <div className="modal-body">
          {error && <div className="alert alert-error">{error}</div>}
          <div className="form-group">
            <label className="form-label">Name *</label>
            <input className="input" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} />
          </div>
          <div className="form-group">
            <label className="form-label">Tags</label>
            <input className="input" value={form.tags} placeholder="Sauce, Prep …" onChange={e => setForm({ ...form, tags: e.target.value })} />
            <p className="rc-help">Separate tags with commas.</p>
          </div>
          <div className="form-group">
            <label className="form-label">Makes product</label>
            <div className="rc-inline">
              <LinePicker kinds={['product']} value={form.makes_product} placeholder="Only for recipes that make a stocked product…"
                onPick={p => setForm({ ...form, makes_product_id: p.id, makes_product: p.name })} />
              {form.makes_product_id && (
                <button className="btn btn-ghost btn-sm" onClick={() => setForm({ ...form, makes_product_id: null, makes_product: '' })}>Clear</button>
              )}
            </div>
            <p className="rc-help">Set it when this recipe makes something you stock (M- products). The commissary view then breaks that product down through this recipe.</p>
          </div>
          <div className="form-group">
            <label className="form-label">Notes</label>
            <textarea className="input" rows={3} value={form.notes} onChange={e => setForm({ ...form, notes: e.target.value })} />
          </div>
          <label className="rc-check">
            <input type="checkbox" checked={form.active} onChange={e => setForm({ ...form, active: e.target.checked })} /> Active
          </label>
        </div>
        <div className="modal-footer">
          <button className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" onClick={save} disabled={busy || !form.name.trim()}>{busy ? 'Saving…' : 'Save'}</button>
        </div>
      </div>
    </div>
  )
}

export default function RecipeDetailPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const [recipe, setRecipe] = useState(null)
  const [log, setLog] = useState([])
  const [units, setUnits] = useState([])
  const [edit, setEdit] = useState(null)          // the editor's model, or null when not editing
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [publishDate, setPublishDate] = useState(null)   // non-null = publish panel open
  const [showDetails, setShowDetails] = useState(false)
  const [openVersion, setOpenVersion] = useState(null)
  const [moving, setMoving] = useState(null)      // {id, date}
  const [showAllLog, setShowAllLog] = useState(false)

  const load = useCallback(async () => {
    try {
      const [r, l] = await Promise.all([axios.get(`/api/recipes/${id}`), axios.get(`/api/recipes/${id}/log`)])
      setRecipe(r.data)
      setLog(l.data.log)
      setEdit(r.data.draft ? await toModel(r.data.draft) : null)
      setDirty(false)
      setError(null)
    } catch (e) { setError(errText(e)) }
  }, [id])

  useEffect(() => { load() }, [load])
  useEffect(() => { axios.get('/api/units').then(r => setUnits(r.data)).catch(() => {}) }, [])
  useEffect(() => {
    const warn = (e) => { if (dirty) { e.preventDefault(); e.returnValue = '' } }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])

  if (error && !recipe) return <div className="page"><div className="alert alert-error">{error}</div></div>
  if (!recipe) return <div className="page"><p className="rc-muted">Loading…</p></div>

  const published = recipe.versions.filter(v => v.status === 'published')
  const history = recipe.versions.filter(v => v.status !== 'draft')
  const current = recipe.versions.find(v => v.id === recipe.current_version_id)
  const latest = current || published[0] || null
  const unitName = (uid) => units.find(u => String(u.id) === String(uid))?.name || ''

  // ── editor ────────────────────────────────────────────────────────────────
  const change = (fn) => { setEdit(m => fn({ ...m })); setDirty(true); setNotice(null) }
  const setLine = (key, patch) => change(m => ({ ...m, lines: m.lines.map(l => l.key === key ? { ...l, ...patch } : l) }))
  const startEditing = async () => {
    setError(null)
    setEdit(latest ? await toModel(latest) : { yield_qty: '1', yield_unit_id: '', alt_yields: [], lines: [] })
    setDirty(true)
  }
  const body = () => ({
    yield_qty: Number(edit.yield_qty), yield_unit_id: Number(edit.yield_unit_id),
    alt_yields: edit.alt_yields.filter(a => Number(a.qty) > 0 && a.unit_id).map(a => ({ qty: Number(a.qty), unit_id: Number(a.unit_id) })),
    lines: edit.lines.filter(l => l.id || l.unresolved).map(l => ({
      product_id: l.kind === 'product' ? l.id : null, sub_recipe_id: l.kind === 'recipe' ? l.id : null,
      quantity: l.quantity === '' ? null : Number(l.quantity), unit_id: l.unit_id ? Number(l.unit_id) : null,
      note: l.unresolved ? l.note : null, unresolved: l.unresolved,
    })),
  })
  const saveDraft = async (quiet = false) => {
    setBusy(true); setError(null)
    try {
      await axios.put(`/api/recipes/${id}/draft`, body())
      setDirty(false)
      if (!quiet) { setNotice('Draft saved. Nothing changes in reports until you publish it.'); await load() }
      return true
    } catch (e) { setError(errText(e)); return false } finally { setBusy(false) }
  }
  const discard = async () => {
    if (recipe.draft) {
      setBusy(true)
      try { await axios.delete(`/api/recipes/${id}/draft`) } catch (e) { setError(errText(e)) }
      setBusy(false)
      setNotice('Draft discarded.')
      await load()
    } else {
      setEdit(null); setDirty(false)
    }
  }
  const publish = async () => {
    if (dirty && !(await saveDraft(true))) return
    setBusy(true); setError(null)
    try {
      const r = await axios.post(`/api/recipes/${id}/draft/publish`, { effective_from: publishDate })
      setPublishDate(null)
      setNotice(r.data.kind === 'correction'
        ? `Published as a correction from ${r.data.effective_from}: it replaces the version that started that day.`
        : `Published from ${r.data.effective_from}.` + (r.data.kind === 'backdated' ? ' Reports for those days now use it.' : ''))
      await load()
    } catch (e) { setError(errText(e)) } finally { setBusy(false) }
  }
  // What publishing on publishDate will do, in words.
  const publishEffect = () => {
    if (!publishDate) return ''
    const same = published.find(v => v.effective_from === publishDate)
    if (same) return `A version already starts ${publishDate} (v${same.version_no}). This corrects it: reports use the new one for its days.`
    const before = published.find(v => v.effective_from < publishDate && (!v.effective_to || v.effective_to >= publishDate))
    const after = published.filter(v => v.effective_from > publishDate).sort((a, b) => a.effective_from.localeCompare(b.effective_from))[0]
    const parts = [`Used from ${publishDate}${after ? ` until ${dayBefore(after.effective_from)} (v${after.version_no} starts ${after.effective_from})` : ' on'}.`]
    if (before) parts.push(`v${before.version_no} ends ${dayBefore(publishDate)}.`)
    if (publishDate < today()) parts.push('The start is in the past, so reports pulled from now on use it for those days.')
    if (!published.length) parts.push('This is the first version.')
    return parts.join(' ')
  }

  // ── version dates ───────────────────────────────────────────────────────────
  const moveStart = async () => {
    setBusy(true); setError(null)
    try {
      await axios.put(`/api/recipes/versions/${moving.id}/dates`, { effective_from: moving.date })
      setNotice(`Start moved to ${moving.date}.`)
      setMoving(null)
      await load()
    } catch (e) { setError(errText(e)) } finally { setBusy(false) }
  }

  const toFix = edit ? edit.lines.filter(l => l.unresolved).length : 0

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <button className="btn btn-ghost btn-sm rc-back" onClick={() => navigate('/recipes')}>← Recipes</button>
          <h1 className="page-title">{recipe.name}{!recipe.active && <span className="badge badge-neutral rc-title-badge">inactive</span>}</h1>
          <p className="page-subtitle">
            {latest ? `Makes ${num(latest.yield_qty)} ${latest.yield_unit}` : 'Not published yet'}
            {recipe.makes_product && <> · makes product <b>{recipe.makes_product}</b></>}
            {recipe.tags?.length > 0 && <span className="rc-tags">{recipe.tags.map(t => <span key={t} className="rc-tag">{t}</span>)}</span>}
          </p>
        </div>
        <button className="btn btn-secondary" onClick={() => setShowDetails(true)}>Edit details</button>
      </div>
      {recipe.notes && <p className="rc-notes">{recipe.notes}</p>}
      {notice && <div className="alert alert-success">{notice}</div>}
      {error && <div className="alert alert-error">{error}</div>}

      {/* ── the draft editor ── */}
      {edit ? (
        <div className="card rc-card rc-editor">
          <div className="rc-card-head">
            <h2 className="rc-h2">{recipe.draft ? `Draft (v${recipe.draft.version_no})` : 'Editing (not saved yet)'}</h2>
            <span className="rc-muted">{dirty ? 'Unsaved changes' : 'Saved'} · reports don't use a draft until it's published</span>
          </div>

          <div className="rc-yield">
            <label className="form-label">Makes</label>
            <div className="rc-inline">
              <input className="input rc-qty" inputMode="decimal" value={edit.yield_qty}
                onChange={e => change(m => ({ ...m, yield_qty: e.target.value.replace(/[^0-9.]/g, '') }))} />
              <select className="input rc-unit" value={edit.yield_unit_id} onChange={e => change(m => ({ ...m, yield_unit_id: e.target.value }))}>
                <option value="">unit…</option>
                {units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
              </select>
            </div>
            {edit.alt_yields.map(a => (
              <div key={a.key} className="rc-inline rc-alt">
                <span className="rc-muted">also</span>
                <input className="input rc-qty" inputMode="decimal" value={a.qty}
                  onChange={e => change(m => ({ ...m, alt_yields: m.alt_yields.map(x => x.key === a.key ? { ...x, qty: e.target.value.replace(/[^0-9.]/g, '') } : x) }))} />
                <select className="input rc-unit" value={a.unit_id}
                  onChange={e => change(m => ({ ...m, alt_yields: m.alt_yields.map(x => x.key === a.key ? { ...x, unit_id: e.target.value } : x) }))}>
                  <option value="">unit…</option>
                  {units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
                </select>
                <button className="btn btn-ghost btn-sm" title="Remove" onClick={() => change(m => ({ ...m, alt_yields: m.alt_yields.filter(x => x.key !== a.key) }))}>✕</button>
              </div>
            ))}
            <button className="btn btn-ghost btn-sm" onClick={() => change(m => ({ ...m, alt_yields: [...m.alt_yields, { key: nextKey(), qty: '', unit_id: '' }] }))}>
              + Another way to measure the batch
            </button>
            <p className="rc-help">E.g. 2 gallon, also 270 oz. A line that uses this recipe can be in any of these units.</p>
          </div>

          <div className="rc-lines">
            <div className="rc-line rc-line-head"><span>Uses</span><span>Amount</span><span>Unit</span><span /></div>
            {edit.lines.map(l => (
              <div key={l.key} className={`rc-line-wrap ${l.unresolved ? 'is-fix' : ''}`}>
                <div className="rc-line">
                  <LinePicker value={l.name} onPick={it => setLine(l.key, {
                    kind: it.kind, id: it.id, name: it.name, units: it.units, unresolved: false, note: null,
                    unit_id: String((it.units.find(u => u.is_base || u.is_yield) || it.units[0] || {}).id || ''),
                  })} />
                  <input className="input rc-qty" inputMode="decimal" value={l.quantity} placeholder="0"
                    onChange={e => setLine(l.key, { quantity: e.target.value.replace(/[^0-9.]/g, ''), unresolved: false })} />
                  <select className="input rc-unit" value={l.unit_id} onChange={e => setLine(l.key, { unit_id: e.target.value, unresolved: false })}>
                    <option value="">unit…</option>
                    {l.units.map(u => <option key={u.id} value={u.id}>{u.name}</option>)}
                    {l.unit_id && !l.units.some(u => String(u.id) === String(l.unit_id)) &&
                      <option value={l.unit_id}>{(unitName(l.unit_id) || 'unit') + (l.kind === 'product' && !l.unresolved ? ' (no conversion)' : '')}</option>}
                  </select>
                  <button className="btn btn-ghost btn-sm" title="Remove line" onClick={() => change(m => ({ ...m, lines: m.lines.filter(x => x.key !== l.key) }))}>✕</button>
                </div>
                {l.unresolved && <div className="rc-fix">To fix: {l.note}. Pick the product and unit, or remove the line.</div>}
                {l.kind === 'product' && l.id && l.units.length === 0 && (
                  <div className="rc-fix">This product has no units set up. <Link to={`/products/${l.id}`}>Open the product</Link> to add a conversion.</div>
                )}
              </div>
            ))}
            <button className="btn btn-ghost btn-sm" onClick={() => change(m => ({ ...m, lines: [...m.lines, emptyLine()] }))}>+ Add a line</button>
            <p className="rc-help">
              A unit is only listed if it converts to the product's base unit (or the recipe's yield). Missing one? Add the
              conversion on the product page.{toFix > 0 && ` ${toFix} line${toFix === 1 ? '' : 's'} still to fix; they are kept as they are until fixed.`}
            </p>
          </div>

          <div className="rc-actions">
            <button className="btn btn-secondary" onClick={() => saveDraft()} disabled={busy || !dirty}>Save draft</button>
            <button className="btn btn-primary" onClick={() => setPublishDate(today())} disabled={busy}>Publish…</button>
            <button className="btn btn-ghost" onClick={discard} disabled={busy}>{recipe.draft ? 'Discard draft' : 'Cancel'}</button>
          </div>

          {publishDate !== null && (
            <div className="rc-publish">
              <div className="rc-inline">
                <label className="form-label">Use it from</label>
                <input className="input rc-date" type="date" value={publishDate} onChange={e => setPublishDate(e.target.value)} />
                <button className="btn btn-primary" onClick={publish} disabled={busy || !publishDate}>{busy ? 'Publishing…' : 'Publish'}</button>
                <button className="btn btn-ghost" onClick={() => setPublishDate(null)}>Cancel</button>
              </div>
              <p className="rc-help">{publishEffect()}</p>
            </div>
          )}
        </div>
      ) : (
        <div className="card rc-card">
          <div className="rc-card-head">
            <h2 className="rc-h2">{current ? `In use today: v${current.version_no}` : latest ? `v${latest.version_no}` : 'No version yet'}</h2>
            {latest && <span className="rc-muted">from {latest.effective_from}{latest.effective_to ? ` to ${latest.effective_to}` : ''}</span>}
            <button className="btn btn-primary rc-push" onClick={startEditing}>Edit recipe</button>
          </div>
          {latest && (
            <>
              <p className="rc-muted">
                Makes {num(latest.yield_qty)} {latest.yield_unit}
                {latest.alt_yields.length > 0 && ` (also ${latest.alt_yields.map(a => `${num(a.qty)} ${a.unit}`).join(', ')})`}
              </p>
              <LinesTable lines={latest.lines} />
            </>
          )}
        </div>
      )}

      {/* ── where it is used ── */}
      {(recipe.used_by_recipes.length > 0 || recipe.used_by_mappings.length > 0) && (
        <div className="card rc-card">
          <h2 className="rc-h2">Used by</h2>
          {recipe.used_by_recipes.length > 0 && (
            <p>Recipes: {recipe.used_by_recipes.map((r, i) => <span key={r.id}>{i > 0 && ', '}<Link to={`/recipes/${r.id}`}>{r.name}</Link></span>)}</p>
          )}
          {recipe.used_by_mappings.length > 0 && (
            <p>Toast mappings: {recipe.used_by_mappings.map(m => m.toast_name || m.toast_guid).join(', ')}</p>
          )}
        </div>
      )}

      {/* ── versions ── */}
      {history.length > 0 && (
        <div className="card rc-card">
          <h2 className="rc-h2">Versions</h2>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Version</th><th>Used</th><th className="rc-num">Makes</th><th className="rc-num">Lines</th><th>Published</th><th /></tr></thead>
              <tbody>
                {history.map(v => (
                  <tr key={v.id} className={v.status === 'replaced' ? 'rc-row-old' : ''}>
                    <td>
                      <button className="btn btn-ghost btn-sm" onClick={() => setOpenVersion(openVersion === v.id ? null : v.id)}>
                        {openVersion === v.id ? '▾' : '▸'} v{v.version_no}
                      </button>
                      {v.id === recipe.current_version_id && <span className="badge badge-neutral">today</span>}
                      {v.status === 'replaced' && <span className="rc-muted"> replaced (corrected)</span>}
                    </td>
                    <td>
                      {moving?.id === v.id ? (
                        <span className="rc-inline">
                          <input className="input rc-date" type="date" value={moving.date} onChange={e => setMoving({ ...moving, date: e.target.value })} />
                          <button className="btn btn-primary btn-sm" onClick={moveStart} disabled={busy || !moving.date}>Save</button>
                          <button className="btn btn-ghost btn-sm" onClick={() => setMoving(null)}>Cancel</button>
                        </span>
                      ) : (
                        <>{v.effective_from || '—'}{v.effective_to ? ` – ${v.effective_to}` : (v.effective_from ? ' on' : '')}</>
                      )}
                    </td>
                    <td className="rc-num">{num(v.yield_qty)} {v.yield_unit}</td>
                    <td className="rc-num">{v.lines.length}</td>
                    <td className="rc-muted">{v.published_by || ''}</td>
                    <td>
                      {v.status === 'published' && moving?.id !== v.id && (
                        <button className="btn btn-ghost btn-sm" onClick={() => setMoving({ id: v.id, date: v.effective_from })}>Change start</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {moving && <p className="rc-help">Moving a start date earlier backdates this version; the version before it then ends the day before. Reports pulled afterwards use the new dates.</p>}
          {openVersion && (() => {
            const v = history.find(x => x.id === openVersion)
            return v ? <div className="rc-version-lines"><LinesTable lines={v.lines} /></div> : null
          })()}
        </div>
      )}

      {/* ── change log ── */}
      {log.length > 0 && (
        <div className="card rc-card">
          <h2 className="rc-h2">Changes</h2>
          <ul className="rc-log">
            {(showAllLog ? log : log.slice(0, 8)).map(x => (
              <li key={x.id}>
                <span className="rc-muted">{new Date(x.changed_at).toLocaleString()} · {x.changed_by || 'import'}</span>
                <span>{x.summary}</span>
              </li>
            ))}
          </ul>
          {log.length > 8 && !showAllLog && <button className="btn btn-ghost btn-sm" onClick={() => setShowAllLog(true)}>Show all {log.length}</button>}
        </div>
      )}

      {showDetails && <DetailsModal recipe={recipe} onClose={() => setShowDetails(false)}
        onSaved={async () => { setShowDetails(false); setNotice('Details saved.'); await load() }} />}
    </div>
  )
}
