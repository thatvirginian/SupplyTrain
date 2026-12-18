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
  { value: 'fulfilled', label: 'Received',  badge: 'badge-success' },   // the store signed it in (fulfilled_at)
  { value: 'cancelled', label: 'Cancelled', badge: 'badge-error' },
]
export const orderStatusBadge = (s) => ORDER_STATUSES.find(x => x.value === s)?.badge || 'badge-neutral'
export const orderStatusLabel = (s) => ORDER_STATUSES.find(x => x.value === s)?.label
  || (s ? s.charAt(0).toUpperCase() + s.slice(1) : '')

// Statuses in which a commissary order is picked on its pick screen
export const PICK_STATUSES = ['accepted', 'picking', 'picked']

// An order's NAME (server: order_names.py): the count sheet's name, or for an
// unscheduled order its list's name + " - A" for additional ("AR - CM - FOOD 1 - A", "- A2" for a second
// that day). Short on purpose: screens show the store, day and # around it.
// The vendor is worth showing only when it isn't the commissary.
// The day pair ("- WED for THU") and "- ADD 2" are kept on one line when a name wraps.
export const orderName = (o) => (o?.order_name || o?.sheet_name || o?.vendor_name || 'Order')
  .replace(/ - ([A-Z]{3}) for ([A-Z]{3})$/, '\u00a0-\u00a0$1\u00a0for\u00a0$2')
  .replace(/ - ADD( \d+)?$/, (m, n) => `\u00a0-\u00a0ADD${n ? '\u00a0' + n.trim() : ''}`)
// Short kind badges (user, Dec 17): CM = commissary order, VNDR = outside vendor
export const orderKindLabel = (o) => (o?.is_commissary ? 'CM' : 'VNDR')
export const vendorNote = (o) => (o && !o.is_commissary && o.vendor_name ? `from ${o.vendor_name}` : '')

// The last Incoming Orders address (filters kept), in sessionStorage: the pick
// screen returns there when you leave it (Back, or after Mark shipped).
export const LAST_INCOMING = 'st.lastIncomingOrders'
