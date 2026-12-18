// =============================================================================
// core/components/useConfirm.jsx
// =============================================================================
// An "Are you sure?" box drawn inside the page, in place of the browser's
// confirm(). The browser's pop-up misbehaves in the iPad home-screen app (it can
// fail to show and leave the page waiting, which looks frozen).
//
//   const [confirmBox, ask] = useConfirm()
//   if (!(await ask('Accept this order?', { confirmLabel: 'Accept' }))) return
//   ...
//   return <>{confirmBox} ...page...</>
//
// ask(message, { title, confirmLabel, danger }) resolves true / false.
// =============================================================================
import { useState, useCallback, useRef, useEffect } from 'react'
import '../styles/shared-ui.css'

export function useConfirm() {
  const [req, setReq] = useState(null)     // { message, title, confirmLabel, danger }
  const resolver = useRef(null)
  const okRef    = useRef(null)

  const ask = useCallback((message, opts = {}) => new Promise(resolve => {
    resolver.current = resolve
    setReq({ message, ...opts })
  }), [])

  const answer = (v) => {
    const r = resolver.current
    resolver.current = null
    setReq(null)
    if (r) r(v)
  }

  useEffect(() => { if (req && okRef.current) okRef.current.focus() }, [req])

  const box = req && (
    <div className="modal-overlay" onClick={() => answer(false)}>
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="confirm-title"
        onClick={e => e.stopPropagation()}
        onKeyDown={e => { if (e.key === 'Escape') answer(false) }}>
        <div className="modal-header">
          <h2 className="modal-title" id="confirm-title" style={{ margin: 0 }}>{req.title || 'Please confirm'}</h2>
        </div>
        <div className="modal-body"><p style={{ margin: 0, whiteSpace: 'pre-line' }}>{req.message}</p></div>
        <div className="modal-footer">
          <button type="button" className="btn btn-secondary" style={{ minHeight: 44 }} onClick={() => answer(false)}>Cancel</button>
          <button type="button" ref={okRef} className={`btn ${req.danger ? 'btn-danger' : 'btn-primary'}`} style={{ minHeight: 44 }}
            onClick={() => answer(true)}>
            {req.confirmLabel || 'OK'}
          </button>
        </div>
      </div>
    </div>
  )

  return [box, ask]
}
