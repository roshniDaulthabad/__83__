import KAVACHLogo from "./KAVACHLogo";
import { formatIstTimestamp } from "../utils/formatTime";

export default function KAVACHHeader({
  breadcrumbs = [],
  onNavigate,
  onBack,
  showBack = false,
  streamStatus,
  lastSyncAt,
  unreadNotifications = 0,
  currentUser,
  onLogout,
  geographyStates = [],
  geoState = "",
  geoDistrict = "",
  onChangeGeoScope,
  onResetGeoScope,
  theme = "light",
  onToggleTheme,
}) {
  const statusLabel =
    streamStatus === "LIVE_STREAM"
      ? "Live Stream Connected"
      : streamStatus === "POLLING_FALLBACK"
      ? "Polling Active"
      : "Synchronizing";

  const selectedStateObj = geographyStates.find(
    (s) => s.name.toLowerCase() === String(geoState || "").toLowerCase()
  );
  const districtOptions = selectedStateObj?.districts || [];

  const scopeBadgeText = geoDistrict && geoState
    ? `${geoDistrict.toUpperCase()}, ${geoState.toUpperCase()} / DISTRICT VIEW`
    : geoState
    ? `${geoState.toUpperCase()} / STATE DISASTER INTELLIGENCE`
    : "INDIA / NATIONAL OVERVIEW";

  return (
    <header className="kavach-topbar">
      <div className="kavach-topbar-main">
        <div className="kavach-topbar-left">
          <div className="kavach-topbar-brand-mobile">
            <KAVACHLogo variant="color" height={34} />
          </div>
          <div className="kavach-title-stack">
            <div className="kavach-eyebrow">
              <span className={`scope-pill ${geoState ? "scoped" : ""}`}>{scopeBadgeText}</span>
              <span className="tagline-inline">
                ONE NATION. ONE VIEW. COORDINATED RESPONSE.
              </span>
            </div>
            {breadcrumbs.length > 0 && (
              <nav className="kavach-breadcrumbs" aria-label="Breadcrumb">
                {showBack && (
                  <button type="button" className="breadcrumb-back-btn" onClick={onBack}>
                    ← Back
                  </button>
                )}
                {breadcrumbs.map((bc, idx) => {
                  const isLast = idx === breadcrumbs.length - 1;
                  return (
                    <span key={`${bc.label}-${idx}`} className="breadcrumb-segment">
                      {idx > 0 && <span className="breadcrumb-sep">/</span>}
                      {bc.path && !isLast ? (
                        <button
                          type="button"
                          className="breadcrumb-link"
                          onClick={() => onNavigate(bc.path)}
                        >
                          {bc.label}
                        </button>
                      ) : (
                        <span className={isLast ? "breadcrumb-current" : ""}>{bc.label}</span>
                      )}
                    </span>
                  );
                })}
              </nav>
            )}
          </div>
        </div>

        <div className="kavach-topbar-right">
          <div className="topbar-sync-box" title={lastSyncAt ? `Last sync: ${lastSyncAt}` : "Sync status"}>
            <span
              className={`sync-indicator-dot ${
                streamStatus === "LIVE_STREAM" ? "live" : "poll"
              }`}
              aria-hidden="true"
            />
            <div className="topbar-sync-text">
              <strong>{statusLabel}</strong>
              <span>{lastSyncAt ? formatIstTimestamp(lastSyncAt) : "Awaiting initial poll"}</span>
            </div>
          </div>

          <button
            type="button"
            className="topbar-notif-btn"
            onClick={() => onNavigate("/notifications")}
            title="Open operational notifications"
          >
            <span>Notifications</span>
            <span className={`topbar-notif-count ${unreadNotifications > 0 ? "has-unread" : ""}`}>
              {unreadNotifications}
            </span>
          </button>

          <div className="topbar-profile-box">
            <button
              type="button"
              className="theme-toggle-btn"
              onClick={onToggleTheme}
              aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
              aria-pressed={theme === "dark"}
              title={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
              data-testid="theme-toggle-btn"
            >
              <span className="theme-toggle-icon" aria-hidden="true">
                {theme === "dark" ? "☀" : "☾"}
              </span>
              <span className="theme-toggle-label">
                {theme === "dark" ? "Light" : "Dark"}
              </span>
            </button>
            <span className="topbar-profile-name">
              {currentUser?.full_name || currentUser?.username}
            </span>
            <button type="button" className="btn-ops-secondary btn-sm" onClick={onLogout}>
              Sign Out
            </button>
          </div>
        </div>
      </div>

      {/* Global Three-Tier Geographic Command Filter Bar */}
      <div className="global-geo-bar" role="region" aria-label="Global geographic filter">
        <span className="geo-bar-label">Jurisdiction Scope:</span>
        <select
          className="ops-select geo-select"
          value={geoState}
          onChange={(e) => onChangeGeoScope({ state: e.target.value, district: "" })}
          aria-label="Select State or Union Territory"
          data-testid="global-state-select"
        >
          <option value="">All India (National View)</option>
          {geographyStates.map((st) => (
            <option key={st.name} value={st.name}>
              {st.name}
            </option>
          ))}
        </select>

        <select
          className="ops-select geo-select"
          value={geoDistrict}
          disabled={!geoState || districtOptions.length === 0}
          onChange={(e) => onChangeGeoScope({ state: geoState, district: e.target.value })}
          aria-label="Select District"
          data-testid="global-district-select"
        >
          <option value="">
            {geoState ? `All Districts in ${geoState}` : "Select a State first"}
          </option>
          {districtOptions.map((dist) => (
            <option key={dist} value={dist}>
              {dist}
            </option>
          ))}
        </select>

        {(geoState || geoDistrict) && (
          <button
            type="button"
            className="btn-ops-secondary btn-sm"
            onClick={onResetGeoScope}
            data-testid="global-geo-reset"
          >
            Reset to All India
          </button>
        )}
      </div>
    </header>
  );
}
