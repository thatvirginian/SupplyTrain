import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import { useState, useEffect } from 'react'
import axios from 'axios'
import { AuthContext } from './core/auth/AuthContext.js'
import Layout from './core/layout/Layout.jsx'
import ProductListPage from './features/catalog/pages/ProductListPage.jsx'
import ProductDetailPage from './features/catalog/pages/ProductDetailPage.jsx'
import ToastMappingPage from './features/toast_mapping/pages/ToastMappingPage.jsx'
import RecipeListPage from './features/recipes/pages/RecipeListPage.jsx'
import RecipeDetailPage from './features/recipes/pages/RecipeDetailPage.jsx'
import PurchaseOrderHistoryPage from './features/purchase_orders/pages/PurchaseOrderHistoryPage.jsx'
import IncomingOrdersPage from './features/purchase_orders/pages/IncomingOrdersPage.jsx'
import PurchaseOrderDetailPage from './features/purchase_orders/pages/PurchaseOrderDetailPage.jsx'
import PickOrderPage               from './features/purchase_orders/pages/PickOrderPage.jsx'
import ReceiveOrderPage            from './features/purchase_orders/pages/ReceiveOrderPage.jsx'
import CommissaryDashboardPage    from './features/commissary/pages/CommissaryDashboardPage.jsx'
import DashboardPage from './features/dashboard/pages/DashboardPage.jsx'
import VendorItemsPage from './features/catalog/pages/VendorItemsPage.jsx'
import VendorsPage     from './features/catalog/pages/VendorsPage.jsx'
import CategoriesPage  from './features/catalog/pages/CategoriesPage.jsx'
import UnitsPage       from './features/catalog/pages/UnitsPage.jsx'
import OrderTemplateListPage      from './features/order_sheets/pages/OrderTemplateListPage.jsx'
import OrderTemplateDetailPage from './features/order_sheets/pages/OrderTemplateDetailPage.jsx'
import OrderSheetHomePage from './features/order_sheets/pages/OrderSheetHomePage.jsx'
import OrderSheetPage     from './features/order_sheets/pages/OrderSheetPage.jsx'
import ParLevelsPage from './features/par_levels/pages/ParLevelsPage.jsx'
import CommissaryTemplateListPage      from './features/commissary/pages/CommissaryTemplateListPage.jsx'
import CommissaryTemplateDetailPage from './features/commissary/pages/CommissaryTemplateDetailPage.jsx'
import ProductionHomePage           from './features/commissary/pages/ProductionHomePage.jsx'
import ProductionRunPage            from './features/commissary/pages/ProductionRunPage.jsx'
import ProductionPlanPage           from './features/commissary/pages/ProductionPlanPage.jsx'
import CommissaryStockPage          from './features/commissary/pages/CommissaryStockPage.jsx'
import StorageAreasPage             from './features/commissary/pages/StorageAreasPage.jsx'
import OperatorsPage                from './features/operators/pages/OperatorsPage.jsx'
import StoreSettingsPage            from './features/locations/pages/StoreSettingsPage.jsx'
import ProductionTemplateListPage   from './features/commissary/pages/ProductionTemplateListPage.jsx'
import ProductionTemplateDetailPage from './features/commissary/pages/ProductionTemplateDetailPage.jsx'
import InventoryHomePage           from './features/inventory/pages/InventoryHomePage.jsx'
import InventoryHistoryPage        from './features/inventory/pages/InventoryHistoryPage.jsx'
import InventoryDetailPage         from './features/inventory/pages/InventoryDetailPage.jsx'
import InventoryDailyPage          from './features/inventory/pages/InventoryDailyPage.jsx'
import InventoryCountSheetPage          from './features/inventory/pages/InventoryCountSheetPage.jsx'
import InventoryTemplateListPage      from './features/inventory/pages/InventoryTemplateListPage.jsx'
import InventoryTemplateDetailPage from './features/inventory/pages/InventoryTemplateDetailPage.jsx'
import UnscheduledOrderNewPage     from './features/purchase_orders/pages/UnscheduledOrderNewPage.jsx'
import TransferListPage            from './features/transfers/pages/TransferListPage.jsx'
import TransferNewPage             from './features/transfers/pages/TransferNewPage.jsx'
import TransferDetailPage          from './features/transfers/pages/TransferDetailPage.jsx'
import UsagePage                   from './features/usage/pages/UsagePage.jsx'
import ParCheckPage                from './features/usage/pages/ParCheckPage.jsx'
import AccountPage                 from './features/account/pages/AccountPage.jsx'

function App() {
  const [user, setUser]     = useState(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    axios.get('/api/auth/me')
      .then(res => setUser(res.data))
      .catch(() => setUser(null))
      .finally(() => setLoading(false))
  }, [])

  if (loading) {
    return (
      <div style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        height: '100vh',
        background: '#0f1117',
        color: '#e2e8f0',
        fontFamily: 'system-ui, sans-serif',
        fontSize: '1rem',
        letterSpacing: '0.05em',
      }}>
        Loading...
      </div>
    )
  }

  if (!user) {
    return (
      <div style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        height: '100vh',
        background: '#0f1117',
        color: '#e2e8f0',
        fontFamily: 'system-ui, sans-serif',
      }}>
        <p>Unable to load user. Please refresh.</p>
      </div>
    )
  }

  const roles       = user.roles || []
  const isAdmin     = roles.includes('admin')
  const isGM        = roles.includes('gm')
  const isStore     = roles.includes('store')
  const isComm      = roles.includes('commissary')
  const isCommGM    = roles.includes('commissary_gm')
  const isReadonly  = roles.includes('readonly')

  // Composite helpers
  const isStoreUser = isAdmin || isGM || isStore          // store-side access
  const isCommUser  = isAdmin || isCommGM || isComm       // commissary-side access
  const isManager   = isAdmin || isGM || isCommGM         // can edit orders
  const isAnyStaff  = isStoreUser || isCommUser           // any active role

  return (
    <AuthContext.Provider value={{
      user, roles,
      isAdmin, isGM, isStore, isComm, isCommGM, isReadonly,
      isStoreUser, isCommUser, isManager, isAnyStaff,
      // legacy alias
      isStaff: isAnyStaff,
    }}>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<Layout />}>
            {/* Default redirect */}
            <Route index element={
              isAdmin
                ? <Navigate to="/dashboard" replace />
                : isCommUser                       // a commissary login, even with a store role too
                  ? <Navigate to="/commissary-dashboard" replace />
                  : isGM
                    ? <Navigate to="/dashboard" replace />
                    : <Navigate to="/count-sheets" replace />
            } />

            {/* Admin only routes */}
            {isAdmin && <>
              <Route path="dashboard"                        element={<DashboardPage />} />
              <Route path="products"                         element={<ProductListPage />} />
              <Route path="products/:id"                     element={<ProductDetailPage />} />
              <Route path="mapping"                          element={<ToastMappingPage />} />
              <Route path="recipes"                          element={<RecipeListPage />} />
              <Route path="recipes/:id"                      element={<RecipeDetailPage />} />
              <Route path="operators"                        element={<OperatorsPage />} />
              <Route path="store-settings"                   element={<StoreSettingsPage />} />
              <Route path="vendor-items"                     element={<VendorItemsPage />} />
              <Route path="vendors"                          element={<VendorsPage />} />
              <Route path="categories"                       element={<CategoriesPage />} />
              <Route path="units"                            element={<UnitsPage />} />
              <Route path="sheet-templates"                  element={<OrderTemplateListPage />} />
              <Route path="sheet-templates/:id"              element={<OrderTemplateDetailPage />} />
              <Route path="par-levels"                       element={<ParLevelsPage />} />
              <Route path="comm-order-templates"             element={<CommissaryTemplateListPage />} />
              <Route path="comm-order-templates/:id"         element={<CommissaryTemplateDetailPage />} />
              <Route path="inventory-templates"      element={<InventoryTemplateListPage />} />
              <Route path="inventory-templates/:id"  element={<InventoryTemplateDetailPage />} />
            </>}

            {/* Store-side routes (admin, gm, store) */}
            {isStoreUser && <>
              <Route path="count-sheets"                     element={<OrderSheetHomePage />} />
              <Route path="count-sheet/:submissionId"        element={<OrderSheetPage />} />
              <Route path="orders/new"                       element={<UnscheduledOrderNewPage key="new" />} />
              <Route path="orders/:id/change"                element={<UnscheduledOrderNewPage key="change" />} />
            </>}

            {/* Orders — store side and commissary side */}
            {isAnyStaff && <>
              <Route path="orders/history"                   element={<PurchaseOrderHistoryPage key="all" />} />
              <Route path="orders/ours"                      element={<PurchaseOrderHistoryPage key="ours" scope="ours" />} />
              <Route path="orders/:id"                       element={<PurchaseOrderDetailPage />} />
              <Route path="orders/:id/receive"               element={<ReceiveOrderPage />} />
              <Route path="inventory"                element={<InventoryHomePage />} />
              <Route path="inventory/history"        element={<InventoryHistoryPage />} />
              <Route path="inventory/daily"          element={<InventoryDailyPage />} />
              <Route path="inventory/entry/:submissionId" element={<InventoryCountSheetPage />} />
              <Route path="inventory/:id"            element={<InventoryDetailPage />} />
              <Route path="transfers"                element={<TransferListPage />} />
              <Route path="transfers/new"            element={<TransferNewPage />} />
              <Route path="transfers/:id"            element={<TransferDetailPage />} />
            </>}

            {/* Commissary: production (admin, commissary gm, commissary staff) */}
            {isCommUser && <>
              <Route path="production"                element={<ProductionHomePage />} />
              <Route path="orders/:id/pick"           element={<PickOrderPage />} />
              <Route path="orders/incoming"           element={<IncomingOrdersPage />} />
              <Route path="commissary-dashboard"      element={<CommissaryDashboardPage />} />
              <Route path="production/run/:runId"     element={<ProductionRunPage />} />
              <Route path="production-plan"           element={<ProductionPlanPage />} />
              <Route path="commissary-stock"          element={<CommissaryStockPage />} />
            </>}
            {isAdmin && (
              <Route path="storage-areas"             element={<StorageAreasPage />} />
            )}
            {isAdmin && <>   {/* templates are admin-only (Dec 21) */}
              <Route path="production-templates"      element={<ProductionTemplateListPage />} />
              <Route path="production-templates/:id"  element={<ProductionTemplateDetailPage />} />
            </>}

            {/* Usage: managers (admin, gm, commissary gm) */}
            {isManager && <>
              <Route path="usage"                    element={<UsagePage />} />
              <Route path="usage/par-check"          element={<ParCheckPage />} />
            </>}

            {/* Account: everyone signed in (so anyone can log out) */}
            <Route path="account"                    element={<AccountPage />} />

            {/* 404 */}
            <Route path="*" element={
              <div className="page-empty">
                <h2>Page not found</h2>
                <p>Check the URL or use the navigation to find what you need.</p>
              </div>
            } />
          </Route>
        </Routes>
      </BrowserRouter>
    </AuthContext.Provider>
  )
}

export default App
