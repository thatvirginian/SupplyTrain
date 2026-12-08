// transferConstants.js: transfer statuses and reasons (match transfer_routes.py / the DB CHECKs)

export const TRANSFER_STATUS_BADGE = {
  open:      'badge-warning',
  sent:      'badge-info',
  received:  'badge-success',
  cancelled: 'badge-error',
}

// Reasons that can be picked. 'overstock' is no longer offered (2026-12-08);
// old transfers keep it, so it still has a label.
export const TRANSFER_REASONS = [
  { value: 'shortage',  label: 'Ran short' },
  { value: 'catering',  label: 'Catering' },
  { value: 'event',     label: 'Event' },
  { value: 'other',     label: 'Other' },
]
const LEGACY_REASONS = [
  { value: 'overstock', label: 'Overstock' },
]
export const reasonLabel = (r) => [...TRANSFER_REASONS, ...LEGACY_REASONS].find(x => x.value === r)?.label || ''

export const capitalize = (s) => s ? s.charAt(0).toUpperCase() + s.slice(1) : ''
