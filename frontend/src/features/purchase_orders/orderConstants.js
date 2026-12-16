// orderConstants.js: reasons for unscheduled orders (match unscheduled_order_routes.py / the DB CHECK)

export const ORDER_REASONS = [
  { value: 'catering', label: 'Catering' },
  { value: 'event',    label: 'Event' },
  { value: 'special',  label: 'Special request' },
  { value: 'other',    label: 'Other' },
]

export const orderReasonLabel = (r) => ORDER_REASONS.find(x => x.value === r)?.label || 'Other'

// Order statuses, in lifecycle order. Commissary orders are picked between
// accepted and shipped (see backend order_pick_routes.py), then marked delivered
// at the store by the driver; fulfilled = received (see backend receiving.py).
export const ORDER_STATUSES = [
  { value: 'open',      label: 'Open',      badge: 'badge-warning' },
  { value: 'accepted',  label: 'Accepted',  badge: 'badge-info' },
  { value: 'picking',   label: 'Picking',   badge: 'badge-info' },
  { value: 'picked',    label: 'Picked',    badge: 'badge-info' },
  { value: 'shipped',   label: 'Shipped',   badge: 'badge-info' },
  { value: 'delivered', label: 'Delivered', badge: 'badge-warning' },
  { value: 'fulfilled', label: 'Fulfilled', badge: 'badge-success' },
  { value: 'cancelled', label: 'Cancelled', badge: 'badge-error' },
]
export const orderStatusBadge = (s) => ORDER_STATUSES.find(x => x.value === s)?.badge || 'badge-neutral'
export const orderStatusLabel = (s) => ORDER_STATUSES.find(x => x.value === s)?.label
  || (s ? s.charAt(0).toUpperCase() + s.slice(1) : '')

// Statuses in which a commissary order is picked on its pick screen
export const PICK_STATUSES = ['accepted', 'picking', 'picked']
