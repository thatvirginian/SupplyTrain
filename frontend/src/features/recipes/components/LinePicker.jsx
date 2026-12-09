// =============================================================================
// features/recipes/components/LinePicker.jsx
// =============================================================================
// Search box for what goes on a recipe line: a product or another recipe.
// Each result comes with the units it can be entered in (a product: its base
// unit + units with a conversion to it; a recipe: its yield units + units with
// a global conversion to them).
//   <LinePicker value="Chile Flake, Hot" onPick={item => ...} kinds={['product', 'recipe']} />
//   item = {kind: 'product'|'recipe', id, name, units: [{id, name, is_base|is_yield}]}
// Data: GET /api/recipes/line-options?q=
// =============================================================================
import { useState, useEffect, useRef } from 'react'
import axios from 'axios'
import { useDebounce } from '../../../core/hooks/useDebounce.js'

export default function LinePicker({ value, onPick, kinds = ['product', 'recipe'], placeholder = 'Find a product or recipe…', autoFocus = false }) {
  const [text, setText] = useState(value || '')
  const [open, setOpen] = useState(false)
  const [results, setResults] = useState([])
  const debounced = useDebounce(text, 250)
  const box = useRef(null)

  useEffect(() => { setText(value || '') }, [value])

  useEffect(() => {
    if (!open || !debounced.trim() || debounced === value) { setResults([]); return }
    let live = true
    axios.get('/api/recipes/line-options', { params: { q: debounced } }).then(r => {
      if (!live) return
      setResults([
        ...(kinds.includes('product') ? r.data.products : []),
        ...(kinds.includes('recipe') ? r.data.recipes : []),
      ])
    }).catch(() => live && setResults([]))
    return () => { live = false }
  }, [debounced, open])   // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const close = (e) => { if (box.current && !box.current.contains(e.target)) { setOpen(false); setText(value || '') } }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [value])

  const pick = (item) => {
    setOpen(false)
    setResults([])
    setText(item.name)
    onPick(item)
  }

  return (
    <div className="rc-picker" ref={box}>
      <input className="input" value={text} placeholder={placeholder} autoFocus={autoFocus}
        onFocus={() => setOpen(true)}
        onChange={e => { setText(e.target.value); setOpen(true) }}
        onKeyDown={e => { if (e.key === 'Enter' && results[0]) { e.preventDefault(); pick(results[0]) }
                          if (e.key === 'Escape') { setOpen(false); setText(value || '') } }} />
      {open && results.length > 0 && (
        <div className="rc-picker-list">
          {results.map(it => (
            <button type="button" key={`${it.kind}:${it.id}`} className="rc-picker-item" onClick={() => pick(it)}>
              <span>{it.name}</span>
              <span className={`rc-kind is-${it.kind}`}>{it.kind === 'recipe' ? 'recipe' : (it.base_unit || 'product')}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
