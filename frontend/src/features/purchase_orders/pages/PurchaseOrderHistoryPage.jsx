import { useNavigate } from 'react-router-dom'
import { useAuth } from '../../../core/auth/AuthContext.js'
import { useOrderList, OrderListView, STATUSES_COMMISSARY, STATUSES_STORE } from '../components/OrderList.jsx'

// =============================================================================
// features/purchase_orders/pages/PurchaseOrderHistoryPage.jsx
// =============================================================================
// Order History:
//   /orders/history    admins every order (commissary + outside vendors), stores
//                      their own
//   /orders/ours       the login's own location's orders (the commissary's own PFG /
//                      Leonard orders, "Our Orders")
// The list itself is components/OrderList.jsx, shared with Incoming Orders
// (pages/IncomingOrdersPage.jsx: the commissary's view, where picked orders are
// shipped together). Split from one page Dec 18; nothing ships from here.
// =============================================================================

export default function PurchaseOrderHistoryPage({ scope }) {
  const navigate = useNavigate()
  const { isStoreUser, isCommUser, isAdmin } = useAuth()
  const list = useOrderList({ scope })

  // A commissary login (not admin) on /orders/history sees the commissary's orders
  const commView = isCommUser && !isAdmin && !scope

  return (
    <OrderListView
      list={list}
      title="Order History"
      headerAction={isStoreUser && (
        <button className="btn btn-secondary" onClick={() => navigate('/orders/new')}>+ Unscheduled order</button>
      )}
      commView={commView}
      statusBase={commView ? STATUSES_COMMISSARY : STATUSES_STORE}
      filters={{ store: isAdmin || (isCommUser && !scope), vendor: true, kind: !scope && !commView }}
    />
  )
}
