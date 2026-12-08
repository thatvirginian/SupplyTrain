// =============================================================================
// features/transfers/components/TransferItemsEditor.jsx
// =============================================================================
// The item lines of a transfer (new page and editing an open transfer):
//   • Vendor filter: pick a vendor to list the products the RECEIVING store
//     orders from that vendor (its own vendor item, else the active one, for
//     products on its count sheets). "All products" = the normal search.
//   • On hand: the receiving store's on hand, typed per line, kept as a record.
// =============================================================================
import { useState, useEffect } from 'react'
import axios from 'axios'
import LineItemEditor from '../../../core/components/LineItemEditor.jsx'

export const ON_HAND_FIELD = { key: 'on_hand', label: 'On hand' }

export default function TransferItemsEditor({ lines, onChange, toLocationId, toName }) {
  const [vendors,  setVendors]  = useState([])
  const [vendorId, setVendorId] = useState('')

  useEffect(() => {
    setVendorId('')
    if (!toLocationId) { setVendors([]); return }
    let cancelled = false
    axios.get('/api/transfers/vendors', { params: { location_id: toLocationId } })
      .then(res => { if (!cancelled) setVendors(res.data || []) })
      .catch(() => { if (!cancelled) setVendors([]) })
    return () => { cancelled = true }
  }, [toLocationId])

  const byVendor = !!(vendorId && toLocationId)

  return (
    <>
      <div className="xfer-vendor-filter">
        <label className="form-label" htmlFor="xfer-vendor">Vendor</label>
        <select id="xfer-vendor" className="input" value={vendorId}
          disabled={!toLocationId} onChange={e => setVendorId(e.target.value)}>
          <option value="">{toLocationId ? 'All products (search)' : 'Pick the receiving store first'}</option>
          {vendors.map(v => (
            <option key={v.id} value={v.id}>{v.name} ({v.product_count})</option>
          ))}
        </select>
        {byVendor && (
          <span className="xfer-vendor-hint">
            What {toName || 'the receiving store'} orders from this vendor. Click to add.
          </span>
        )}
      </div>

      <LineItemEditor
        lines={lines}
        onChange={onChange}
        searchUrl="/api/transfers/products"
        searchParams={byVendor ? { vendor_id: vendorId, location_id: toLocationId } : {}}
        browse={byVendor}
        extraField={ON_HAND_FIELD}
        metaFor={p => [p.category_name, p.base_unit && `base: ${p.base_unit}`].filter(Boolean).join(' · ')}
      />
      <p className="xfer-onhand-note">
        On hand = what {toName || 'the receiving store'} has right now, in the line's unit. Optional; kept as a record.
      </p>
    </>
  )
}
