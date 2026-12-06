import KAVACHLogo from "./KAVACHLogo";

const NAV_ITEMS = [
  { id: "overview", label: "Overview", path: "/", icon: "⌂" },
  { id: "hazards", label: "Hazard Intelligence", path: "/hazards/heatwave", icon: "◈" },
  { id: "alerts-incidents", label: "Alerts & Incidents", path: "/alerts-incidents", icon: "⚑" },
  { id: "response", label: "Response Operations", path: "/response", icon: "✚" },
  { id: "field-reports", label: "Field Reports", path: "/field-reports", icon: "✎" },
  { id: "notifications", label: "Notifications", path: "/notifications", icon: "🔔" },
  {
    id: "admin",
    label: "Administration",
    path: "/admin",
    icon: "⚙",
    roles: ["ADMIN", "DISASTER_MANAGEMENT_OFFICER"],
  },
];

export default function KAVACHSidebar({
  activeNavId,
  onNavigate,
  currentUser,
  collapsed,
  onToggleCollapse,
  unreadNotifications = 0,
  theme = "light",
}) {
  const role = currentUser?.role || "FIELD_RESPONDER";

  const visibleItems = NAV_ITEMS.filter((item) => !item.roles || item.roles.includes(role));

  return (
    <aside className={`kavach-sidebar ${collapsed ? "collapsed" : ""}`}>
      <div className="kavach-sidebar-top">
        <button
          type="button"
          className="kavach-sidebar-brand-btn"
          onClick={() => onNavigate("/")}
          title="KAVACH — National Multi-Hazard Intelligence & Response"
        >
          <KAVACHLogo
            variant={collapsed ? "mark" : theme === "dark" ? "white" : "color"}
            height={collapsed ? 34 : 40}
          />
        </button>
        <button
          type="button"
          className="sidebar-collapse-btn"
          onClick={onToggleCollapse}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
        >
          {collapsed ? "»" : "«"}
        </button>
      </div>

      {!collapsed && (
        <div className="sidebar-platform-caption">
          <span>National Disaster Intelligence</span>
        </div>
      )}

      <nav className="kavach-sidebar-nav" aria-label="Primary navigation">
        {visibleItems.map((item) => {
          const isActive = activeNavId === item.id;
          return (
            <button
              key={item.id}
              type="button"
              className={`kavach-nav-item ${isActive ? "active" : ""}`}
              onClick={() => onNavigate(item.path)}
              title={collapsed ? item.label : undefined}
            >
              <span className="kavach-nav-icon" aria-hidden="true">
                {item.icon}
              </span>
              {!collapsed && <span className="kavach-nav-label">{item.label}</span>}
              {item.id === "notifications" && unreadNotifications > 0 && (
                <span className="kavach-nav-badge">{unreadNotifications}</span>
              )}
            </button>
          );
        })}
      </nav>

      <div className="kavach-sidebar-footer">
        {!collapsed ? (
          <div className="sidebar-user-chip">
            <div className="sidebar-user-name">{currentUser?.full_name || currentUser?.username}</div>
            <div className="sidebar-user-role">{role.replace(/_/g, " ")}</div>
            {currentUser?.department && (
              <div className="sidebar-user-dept">{currentUser.department}</div>
            )}
          </div>
        ) : (
          <div className="sidebar-user-mini" title={`${currentUser?.full_name} (${role})`}>
            {(currentUser?.full_name || currentUser?.username || "U").slice(0, 2).toUpperCase()}
          </div>
        )}
      </div>
    </aside>
  );
}
