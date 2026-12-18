import { useState, useEffect, useRef, Children, isValidElement, cloneElement } from 'react'
import { Outlet, NavLink, useLocation } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext.js'
import './Layout.css'
import { OperatorProvider, OperatorBar } from '../operators/OperatorContext.jsx'

// end: only highlight on this exact URL (not on pages under it, e.g. /usage vs /usage/par-check)
function NavItem({ to, label, icon, collapsed, end = false }) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) => `nav-item ${isActive ? 'nav-item--active' : ''}`}
      title={collapsed ? label : undefined}
    >
      <span className="nav-icon">{icon}</span>
      {!collapsed && <span className="nav-label">{label}</span>}
    </NavLink>
  )
}

// True on phone-width screens, where the sidebar becomes the top bar
// (same 768px breakpoint as Layout.css).
function useIsPhone() {
  const query = '(max-width: 768px)'
  const [isPhone, setIsPhone] = useState(() => window.matchMedia(query).matches)
  useEffect(() => {
    const mq = window.matchMedia(query)
    const onChange = () => setIsPhone(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])
  return isPhone
}

// Phones: the group is one item in the top bar; tapping it drops a menu of its
// pages below the bar. Fixed position, because the bar scrolls sideways and
// would clip anything hanging out of it.
function NavGroupDropdown({ label, icon, collapsed, onChild, children }) {
  const { pathname } = useLocation()
  const buttonRef = useRef(null)
  const menuRef   = useRef(null)
  const [pos, setPos] = useState(null)        // {top, left} while open, null when closed

  useEffect(() => { setPos(null) }, [pathname])   // picked a page: close

  useEffect(() => {
    if (!pos) return
    const close = (e) => {
      if (menuRef.current?.contains(e.target) || buttonRef.current?.contains(e.target)) return
      setPos(null)
    }
    const closeNow = () => setPos(null)
    document.addEventListener('mousedown', close)
    document.addEventListener('touchstart', close)
    window.addEventListener('resize', closeNow)
    window.addEventListener('scroll', closeNow, true)   // incl. the top bar scrolling sideways
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('touchstart', close)
      window.removeEventListener('resize', closeNow)
      window.removeEventListener('scroll', closeNow, true)
    }
  }, [pos])

  const toggle = () => {
    if (pos) return setPos(null)
    const r = buttonRef.current.getBoundingClientRect()
    const menuWidth = 220
    setPos({ top: r.bottom + 6, left: Math.max(8, Math.min(r.left, window.innerWidth - menuWidth - 8)) })
  }

  return (
    <>
      <button type="button" ref={buttonRef}
        className={`nav-item nav-group-header ${onChild ? 'nav-item--active' : ''}`}
        onClick={toggle} aria-expanded={!!pos} aria-haspopup="menu">
        <span className="nav-icon">{icon}</span>
        {!collapsed && <span className="nav-label">{label}</span>}
        <span className="nav-group-caret">▾</span>
      </button>
      {pos && (
        <div className="nav-dropdown" ref={menuRef} role="menu" style={{ top: pos.top, left: pos.left }}>
          {Children.map(children, c => isValidElement(c) ? cloneElement(c, { collapsed: false }) : c)}
        </div>
      )}
    </>
  )
}

// A fold-open group of nav items (e.g. Catalog).
//   Sidebar:           header + indented pages. Opens by itself when you are on one of
//                      its pages; otherwise click the header to open / close (remembered).
//   Collapsed sidebar: no header; the pages show as plain icons.
//   Phones:            one top-bar item that drops a menu of the pages.
function NavGroup({ id, label, icon, collapsed, children, paths }) {
  const { pathname } = useLocation()
  const isPhone = useIsPhone()
  const onChild = paths.some(p => pathname === p || pathname.startsWith(p + '/'))
  const [open, setOpen] = useState(() => localStorage.getItem(`nav-group-${id}`) === 'true')

  useEffect(() => {
    localStorage.setItem(`nav-group-${id}`, open)
  }, [id, open])

  if (isPhone) {
    return <NavGroupDropdown label={label} icon={icon} collapsed={collapsed} onChild={onChild}>{children}</NavGroupDropdown>
  }
  if (collapsed) return <>{children}</>

  const isOpen = open || onChild
  return (
    <div className={`nav-group ${isOpen ? 'nav-group--open' : ''}`}>
      <button type="button"
        className={`nav-item nav-group-header ${onChild ? 'nav-group-header--current' : ''}`}
        onClick={() => setOpen(!isOpen)}
        aria-expanded={isOpen}>
        <span className="nav-icon">{icon}</span>
        <span className="nav-label">{label}</span>
        <span className="nav-group-caret">{isOpen ? '▾' : '▸'}</span>
      </button>
      <div className="nav-group-items">{children}</div>
    </div>
  )
}

export default function Layout() {
  const { user, isAdmin, isCommGM, isStoreUser, isCommUser, isManager } = useAuth()

  // Commissary users (commissary, commissary GM; not admin) get the commissary
  // layout: their orders and inventories in the Commissary section instead of the
  // store-side sections. A commissary is a store with more features, so its login
  // may also have a store role: then it also gets the store's own ordering pages
  // (Scheduled / Unscheduled Order, e.g. its own PFG orders) under "Our Orders".
  const isCommissaryLayout = isCommUser && !isAdmin
  const ordersForItself    = isCommissaryLayout && isStoreUser

  // Persist collapsed state in localStorage
  const [collapsed, setCollapsed] = useState(() => {
    return localStorage.getItem('sidebar-collapsed') === 'true'
  })

  useEffect(() => {
    localStorage.setItem('sidebar-collapsed', collapsed)
  }, [collapsed])

  return (
    // Operator sign-in (name + PIN on a shared login): commissary and store logins
    <OperatorProvider enabled={isCommUser || isStoreUser}>
    <div className={`app-shell ${collapsed ? 'sidebar-collapsed' : ''}`}>

      {/* ── Sidebar ── */}
      <aside className="sidebar">
        <div className="sidebar-header">
          {!collapsed && (
            <div className="sidebar-header-text">
              <span className="sidebar-logo">Anita's</span>
              <span className="sidebar-sub">Inventory</span>
            </div>
          )}
          <button
            className="sidebar-toggle"
            onClick={() => setCollapsed(c => !c)}
            title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}>
            {collapsed ? '→' : '←'}
          </button>
        </div>

        <nav className="sidebar-nav">
          {isAdmin && <>
            {!collapsed && <div className="nav-section-label">Admin</div>}
            <NavItem to="/dashboard"             label="Dashboard"       icon="◈" collapsed={collapsed} />
            <NavGroup id="templates" label="Templates" icon="◧" collapsed={collapsed}
              paths={['/sheet-templates', '/inventory-templates', '/production-templates', '/comm-order-templates']}>
              <NavItem to="/sheet-templates"      label="Count Sheets"      icon="☰" collapsed={collapsed} />
              <NavItem to="/inventory-templates"  label="Inventory"         icon="⧈" collapsed={collapsed} />
              <NavItem to="/production-templates" label="Production"        icon="⊠" collapsed={collapsed} />
              <NavItem to="/comm-order-templates" label="Commissary Orders" icon="⊡" collapsed={collapsed} />
            </NavGroup>
            <NavGroup id="catalog" label="Catalog" icon="◰" collapsed={collapsed}
              paths={['/products', '/vendor-items', '/vendors', '/categories', '/units']}>
              <NavItem to="/products"            label="Products"        icon="⊞" collapsed={collapsed} />
              <NavItem to="/vendor-items"        label="Vendor Items"    icon="⊟" collapsed={collapsed} />
              <NavItem to="/vendors"             label="Vendors"         icon="▣" collapsed={collapsed} />
              <NavItem to="/categories"          label="Categories"      icon="◫" collapsed={collapsed} />
              <NavItem to="/units"               label="Units"           icon="⚖" collapsed={collapsed} />
            </NavGroup>
            <NavGroup id="setup" label="Setup" icon="⚙" collapsed={collapsed}
              paths={['/par-levels', '/storage-areas', '/operators', '/store-settings', '/recipes', '/mapping']}>
              <NavItem to="/par-levels"           label="Par Levels"        icon="⌆" collapsed={collapsed} />
              <NavItem to="/storage-areas"        label="Storage Areas"     icon="⌂" collapsed={collapsed} />
              <NavItem to="/operators"            label="Employee PINs"     icon="☺" collapsed={collapsed} />
              <NavItem to="/store-settings"       label="Store Settings"    icon="⏱" collapsed={collapsed} />
              <NavItem to="/recipes"              label="Recipes"           icon="☰" collapsed={collapsed} />
              <NavItem to="/mapping"              label="Toast Mapping"     icon="⇄" collapsed={collapsed} />
            </NavGroup>
          </>}

          {isCommUser && <>
            {!collapsed && <div className="nav-section-label">Commissary</div>}
            {isCommissaryLayout && (
              <NavItem to="/commissary-dashboard" label="Dashboard"    icon="◈" collapsed={collapsed} />
            )}
            <NavItem to="/production"            label="Production"      icon="⚒" collapsed={collapsed} />
            <NavItem to="/production-plan"       label="Production Plan" icon="▤" collapsed={collapsed} />
            <NavItem to="/commissary-stock"      label="CM Stock"      icon="▥" collapsed={collapsed} />
            {/* Admins: the commissary's order list (ship a truck there); staff get it below */}
            {isAdmin && (
              <NavItem to="/orders/incoming"     label="Incoming Orders" icon="◷" collapsed={collapsed} />
            )}
            {/* Admins reach templates and Storage Areas under Admin → Templates / Setup */}
            {isCommGM && !isAdmin && (
              <NavItem to="/production-templates" label="Prod Templates" icon="⊠" collapsed={collapsed} />
            )}
            {isCommissaryLayout && <>
              <NavItem to="/orders/incoming"   label="Incoming Orders"   icon="◷" collapsed={collapsed} />
              <NavItem to="/transfers"         label="Transfers"         icon="⇆" collapsed={collapsed} />
              <NavItem to="/inventory"         label="Take Inventory"    icon="⧉" collapsed={collapsed} end />
              <NavItem to="/inventory/history" label="Inventory History" icon="▧" collapsed={collapsed} />
              <NavItem to="/inventory/daily"   label="Daily Inventory"   icon="▦" collapsed={collapsed} />
            </>}
          </>}

          {/* Grouped by what things are. A scheduled order is the count sheet: submitting it
              creates the orders (order_type 'scheduled') and saves the count as an inventory. */}
          {ordersForItself && <>
            {!collapsed && <div className="nav-section-label">Our Orders</div>}
            <NavItem to="/count-sheets"   label="Scheduled Order"   icon="≡" collapsed={collapsed} />
            <NavItem to="/orders/new"     label="Unscheduled Order" icon="✚" collapsed={collapsed} />
            <NavItem to="/orders/ours"    label="Order History"     icon="◷" collapsed={collapsed} />
          </>}

          {!isCommissaryLayout && <>
            {!collapsed && <div className="nav-section-label">Orders</div>}
            <NavItem to="/count-sheets"   label="Scheduled Order"   icon="≡" collapsed={collapsed} />
            {isStoreUser && (
              <NavItem to="/orders/new"   label="Unscheduled Order" icon="✚" collapsed={collapsed} />
            )}
            <NavItem to="/orders/history" label="Order History"     icon="◷" collapsed={collapsed} />
            <NavItem to="/transfers"      label="Transfers"         icon="⇆" collapsed={collapsed} />

            {!collapsed && <div className="nav-section-label">Inventory</div>}
            <NavItem to="/inventory"         label="Take Inventory"    icon="⧉" collapsed={collapsed} end />
            <NavItem to="/inventory/history" label="Inventory History" icon="▧" collapsed={collapsed} />
            <NavItem to="/inventory/daily"   label="Daily Inventory"   icon="▦" collapsed={collapsed} />
          </>}

          {isManager && <>
            {!collapsed && <div className="nav-section-label">Reports</div>}
            <NavItem to="/usage"           label="Usage Report"   icon="∿" collapsed={collapsed} end />
            <NavItem to="/usage/par-check" label="Par Check"      icon="⊿" collapsed={collapsed} />
          </>}

          {/* Phones: the sidebar footer is hidden, so Account sits in the nav row */}
          <div className="nav-mobile-only">
            <NavItem to="/account" label="Account" icon="◉" collapsed={collapsed} />
          </div>
        </nav>

        {/* Click the name to open the Account page (with Log out) */}
        <NavLink
          to="/account"
          className={({ isActive }) => `sidebar-footer ${isActive ? 'sidebar-footer--active' : ''}`}
          title={collapsed ? `${user.username} · Account` : 'Account'}
        >
          {collapsed ? (
            <span className="sidebar-avatar">{(user.username || '?').charAt(0).toUpperCase()}</span>
          ) : (
            <>
              <span className="sidebar-user">{user.username}</span>
              <span className="sidebar-role">
                {isAdmin ? 'Admin' : 'Staff'}
              </span>
            </>
          )}
        </NavLink>
      </aside>

      {/* ── Main content ── */}
      <main className="main-content">
        <OperatorBar />
        <Outlet />
      </main>

    </div>
    </OperatorProvider>
  )
}
