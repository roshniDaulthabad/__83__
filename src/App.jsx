import { useEffect, useMemo, useState } from "react";
import "./App.css";
import "./styles/primitives.css";
import "./styles/overview.css";
import "./styles/hazard-detail.css";
import "./styles/operations.css";
import { API_BASE, authorizedJson, readCookie, refreshSessionRequest } from "./authClient";
import AuthPanel from "./components/AuthPanel";
import KAVACHSidebar from "./components/KAVACHSidebar";
import KAVACHHeader from "./components/KAVACHHeader";
import NationalOverview from "./components/NationalOverview";
import HazardDetailLayout from "./components/HazardDetailLayout";
import UnifiedAlertCentre from "./components/UnifiedAlertCentre";
import IncidentManagement from "./components/IncidentManagement";
import ResourceManagementPanel from "./components/ResourceManagementPanel";
import DepartmentTasksPanel from "./components/DepartmentTasksPanel";
import FieldReportsPanel from "./components/FieldReportsPanel";
import NotificationsPanel from "./components/NotificationsPanel";
import SourceHealthPanel from "./components/SourceHealthPanel";
import AdminUsersPanel from "./components/AdminUsersPanel";
import HazardMonitoringPanel from "./components/HazardMonitoringPanel";
import BrandPreviewPanel from "./components/BrandPreviewPanel";
import { HAZARD_BY_SLUG } from "./data/hazardCatalog";

function parseRoute(pathname) {
  const clean = String(pathname || "/").replace(/\/+$/, "") || "/";
  if (clean.startsWith("/hazards/")) {
    const slug = decodeURIComponent(clean.slice("/hazards/".length));
    return { view: "hazard-detail", slug, navId: "hazards" };
  }
  switch (clean) {
    case "/alerts-incidents":
      return { view: "alerts-incidents", navId: "alerts-incidents" };
    case "/response":
      return { view: "response", navId: "response" };
    case "/field-reports":
      return { view: "field-reports", navId: "field-reports" };
    case "/notifications":
      return { view: "notifications", navId: "notifications" };
    case "/admin":
      return { view: "admin", navId: "admin" };
    case "/brand-preview":
      return { view: "brand-preview", navId: "overview" };
    default:
      return { view: "overview", navId: "overview" };
  }
}

export default function App() {
  const [theme, setTheme] = useState(() => {
    try {
      const saved = window.localStorage.getItem("kavach_theme");
      return saved === "dark" || saved === "light" ? saved : "light";
    } catch {
      return "light";
    }
  });
  const [currentPath, setCurrentPath] = useState(() => window.location.pathname || "/");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);

  const [geographyStates, setGeographyStates] = useState([]);
  const [geoScope, setGeoScope] = useState({ state: "", district: "" });

  const [authChecking, setAuthChecking] = useState(() => Boolean(readCookie("aaroh_csrf_token")));
  const [session, setSession] = useState(null);
  const [currentUser, setCurrentUser] = useState(null);
  const [sessionNotice, setSessionNotice] = useState("");

  const [incidentDraft, setIncidentDraft] = useState({
    hazardCategory: "Heatwave",
    severity: "Moderate",
    title: "",
    location: "",
    linkedAlertId: "",
  });

  const [liveHeatData, setLiveHeatData] = useState(null);
  const [loadingHeat, setLoadingHeat] = useState(true);
  const [forecast3dData, setForecast3dData] = useState(null);
  const [forecast3dLoading, setForecast3dLoading] = useState(true);
  const [forecast3dError, setForecast3dError] = useState("");
  const [weatherLocations, setWeatherLocations] = useState([
    {
      location_id: "yamnampet-tg",
      name: "Yamnampet, Ghatkesar, Telangana",
      state: "Telangana",
      district: "Medchal-Malkajgiri",
      model_location_match: true,
    },
  ]);
  const [selectedLocationId, setSelectedLocationId] = useState("yamnampet-tg");

  const [unreadNotifications, setUnreadNotifications] = useState(0);
  const [liveSyncTick, setLiveSyncTick] = useState(0);
  const [streamStatus, setStreamStatus] = useState("CONNECTING");
  const [streamFreshness, setStreamFreshness] = useState(null);

  const route = parseRoute(currentPath);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage.setItem("kavach_theme", theme);
    } catch {
      // Ignore storage quota / privacy mode errors
    }
  }, [theme]);

  const handleToggleTheme = () => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  };

  useEffect(() => {
    const onPopState = () => {
      setCurrentPath(window.location.pathname || "/");
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const navigateTo = (nextPath) => {
    const target = nextPath || "/";
    if (window.location.pathname !== target) {
      window.history.pushState({}, "", target);
    }
    setCurrentPath(target);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const handleBack = () => {
    if (window.history.length > 1 && route.view !== "overview") {
      window.history.back();
    } else {
      navigateTo("/");
    }
  };

  const handleChangeGeoScope = ({ state, district }) => {
    setGeoScope({ state: state || "", district: district || "" });
  };

  const handleResetGeoScope = () => {
    setGeoScope({ state: "", district: "" });
  };

  const sessionCallbacks = useMemo(
    () => ({
      onTokenRefreshed: (data) => {
        setSession({
          accessToken: data.access_token,
          csrfToken: data.csrf_token || "",
        });
        setCurrentUser(data.user);
      },
      onSessionExpired: (notice) => {
        setSession(null);
        setCurrentUser(null);
        setSessionNotice(notice || "Your session expired. Please sign in again.");
      },
    }),
    []
  );

  // Restore session, weather stations, and national India State/District hierarchy
  useEffect(() => {
    const csrfCookie = readCookie("aaroh_csrf_token");
    if (csrfCookie) {
      refreshSessionRequest(csrfCookie)
        .then((data) => {
          setSession({
            accessToken: data.access_token,
            csrfToken: data.csrf_token || csrfCookie,
          });
          setCurrentUser(data.user);
          setSessionNotice("");
          setAuthChecking(false);
        })
        .catch(() => {
          setSession(null);
          setCurrentUser(null);
          setAuthChecking(false);
        });
    }

    fetch(`${API_BASE}/api/geography/hierarchy`)
      .then((response) => response.json())
      .then((data) => {
        if (data?.success && Array.isArray(data.states)) {
          setGeographyStates(data.states);
        }
      })
      .catch(() => {});
  }, []);

  // Keep available monitoring locations strictly scoped to active geoScope
  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (geoScope.state) params.set("state", geoScope.state);
    if (geoScope.district) params.set("district", geoScope.district);
    const qs = params.toString();

    fetch(`${API_BASE}/api/weather/locations${qs ? `?${qs}` : ""}`)
      .then((response) => response.json())
      .then((data) => {
        if (!cancelled && data?.success && Array.isArray(data.locations) && data.locations.length > 0) {
          setWeatherLocations(data.locations);
          const nextId = data.default_location_id || data.locations[0].location_id;
          if (nextId) {
            setSelectedLocationId(nextId);
          }
        }
      })
      .catch(() => {});

    return () => {
      cancelled = true;
    };
  }, [geoScope.state, geoScope.district]);

  // Load Heatwave ML & 3-day telemetry (strictly respecting location & geoScope)
  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (selectedLocationId) params.set("location_id", selectedLocationId);
    if (geoScope.state) params.set("state", geoScope.state);
    if (geoScope.district) params.set("district", geoScope.district);
    const qs = params.toString() ? `?${params.toString()}` : "";

    fetch(`${API_BASE}/api/heat-risk${qs}`)
      .then((response) => response.json())
      .then((data) => {
        if (!cancelled) {
          setLiveHeatData(data);
          setLoadingHeat(false);
        }
      })
      .catch(() => {
        if (!cancelled) setLoadingHeat(false);
      });

    fetch(`${API_BASE}/api/heat-forecast${qs}`)
      .then(async (response) => {
        const data = await response.json();
        if (!response.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${response.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          setForecast3dData(data);
          setForecast3dError("");
          setForecast3dLoading(false);
        }
      })
      .catch((error) => {
        if (!cancelled) {
          setForecast3dError(error?.message || "3-day forecast service unavailable");
          setForecast3dLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [selectedLocationId, geoScope.state, geoScope.district]);

  // Live SSE / polling stream & unread notification badge sync
  useEffect(() => {
    if (!session?.accessToken) return undefined;

    let es = null;
    if (typeof EventSource !== "undefined") {
      es = new EventSource(`${API_BASE}/api/stream/updates`, { withCredentials: true });
      es.addEventListener("dashboard_update", (ev) => {
        try {
          const payload = JSON.parse(ev.data);
          setStreamFreshness(payload);
          setStreamStatus("LIVE_STREAM");
          setLiveSyncTick((t) => t + 1);
        } catch {
          // ignore malformed event frames
        }
      });
      es.addEventListener("heartbeat", (ev) => {
        try {
          const payload = JSON.parse(ev.data);
          setStreamFreshness((prev) => ({ ...(prev || {}), ...payload }));
          setStreamStatus("LIVE_STREAM");
        } catch {
          setStreamStatus("LIVE_STREAM");
        }
      });
      es.onerror = () => {
        setStreamStatus("POLLING_FALLBACK");
      };
    }

    const fallbackInterval = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        setLiveSyncTick((t) => t + 1);
      }
    }, 30000);

    return () => {
      if (es) es.close();
      window.clearInterval(fallbackInterval);
    };
  }, [session?.accessToken]);

  useEffect(() => {
    if (!session?.accessToken) return undefined;
    let cancelled = false;
    authorizedJson("/api/notifications?unread_only=true", { method: "GET" }, session, sessionCallbacks)
      .then((data) => {
        if (!cancelled && typeof data?.unread_count === "number") {
          setUnreadNotifications(data.unread_count);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [session, sessionCallbacks, liveSyncTick]);

  const handleAuthenticated = (data) => {
    setSession({
      accessToken: data.access_token,
      csrfToken: data.csrf_token || "",
    });
    setCurrentUser(data.user);
    setSessionNotice("");
  };

  const handleLogout = async () => {
    const csrf = session?.csrfToken || readCookie("aaroh_csrf_token");
    try {
      await fetch(`${API_BASE}/api/auth/logout`, {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          ...(csrf ? { "X-CSRF-Token": csrf } : {}),
        },
      });
    } catch {
      // ignore network error on sign out
    } finally {
      setSession(null);
      setCurrentUser(null);
      setSessionNotice("");
      setGeoScope({ state: "", district: "" });
      navigateTo("/");
    }
  };

  if (authChecking) {
    return (
      <div className="auth-shell">
        <div className="auth-card">
          <div className="ops-state-box">Verifying active KAVACH operational session...</div>
        </div>
      </div>
    );
  }

  if (!currentUser || !session) {
    return (
      <AuthPanel
        sessionNotice={sessionNotice}
        onAuthenticated={handleAuthenticated}
        theme={theme}
        onToggleTheme={handleToggleTheme}
      />
    );
  }

  const role = currentUser.role;
  const canAccessAlerts = role === "ADMIN" || role === "DISASTER_MANAGEMENT_OFFICER";
  const isAdmin = role === "ADMIN";
  const canAccessAdminPanel = role === "ADMIN" || role === "DISASTER_MANAGEMENT_OFFICER";

  const scopeDisplay = geoScope.district && geoScope.state
    ? `${geoScope.district}, ${geoScope.state}`
    : (geoScope.state || "All India");

  const breadcrumbs = [
    {
      label: geoScope.state ? scopeDisplay : "National Overview",
      path: "/",
    },
  ];
  if (route.view === "hazard-detail") {
    const hName = HAZARD_BY_SLUG[route.slug]?.hazardType || route.slug;
    breadcrumbs.push({ label: "Hazard Intelligence", path: "/hazards/heatwave" });
    breadcrumbs.push({ label: hName });
  } else if (route.view === "alerts-incidents") {
    breadcrumbs.push({ label: "Alerts & Incidents" });
  } else if (route.view === "response") {
    breadcrumbs.push({ label: "Response Operations" });
  } else if (route.view === "field-reports") {
    breadcrumbs.push({ label: "Field Reports" });
  } else if (route.view === "notifications") {
    breadcrumbs.push({ label: "Notifications" });
  } else if (route.view === "admin") {
    breadcrumbs.push({ label: "Administration" });
  } else if (route.view === "brand-preview") {
    breadcrumbs.push({ label: "Brand Specification" });
  }

  return (
    <div className={`kavach-shell ${sidebarCollapsed ? "sidebar-is-collapsed" : ""}`}>
      <KAVACHSidebar
        activeNavId={route.navId}
        onNavigate={navigateTo}
        currentUser={currentUser}
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
        unreadNotifications={unreadNotifications}
        theme={theme}
      />

      <div className="kavach-main-column">
        <KAVACHHeader
          breadcrumbs={breadcrumbs}
          onNavigate={navigateTo}
          onBack={handleBack}
          showBack={route.view !== "overview"}
          streamStatus={streamStatus}
          lastSyncAt={streamFreshness?.server_time || streamFreshness?.latest_ingestion_at}
          unreadNotifications={unreadNotifications}
          currentUser={currentUser}
          onLogout={handleLogout}
          geographyStates={geographyStates}
          geoState={geoScope.state}
          geoDistrict={geoScope.district}
          onChangeGeoScope={handleChangeGeoScope}
          onResetGeoScope={handleResetGeoScope}
          theme={theme}
          onToggleTheme={handleToggleTheme}
        />

        <main className="kavach-content">
          {route.view === "overview" && (
            <NationalOverview
              onOpenHazard={(slug) => navigateTo(`/hazards/${slug}`)}
              onNavigate={navigateTo}
              syncTick={liveSyncTick}
              geoState={geoScope.state}
              geoDistrict={geoScope.district}
              onChangeGeoScope={handleChangeGeoScope}
              onResetGeoScope={handleResetGeoScope}
              onSelectLocationForWeather={(locId) => {
                setSelectedLocationId(locId);
                navigateTo("/hazards/heatwave");
              }}
              session={session}
            />
          )}

          {route.view === "hazard-detail" && (
            <HazardDetailLayout
              slug={route.slug}
              onSelectHazard={(slug) => navigateTo(`/hazards/${slug}`)}
              onBackToOverview={() => navigateTo("/")}
              session={session}
              currentUser={currentUser}
              sessionCallbacks={sessionCallbacks}
              weatherLocations={weatherLocations}
              selectedLocationId={selectedLocationId}
              onChangeLocationId={setSelectedLocationId}
              liveHeatData={liveHeatData}
              loadingWeather={loadingHeat}
              forecast3dData={forecast3dData}
              loading3d={forecast3dLoading}
              forecast3dError={forecast3dError}
              syncTick={liveSyncTick}
              geoState={geoScope.state}
              geoDistrict={geoScope.district}
              onResetGeoScope={handleResetGeoScope}
            />
          )}

          {route.view === "alerts-incidents" && (
            <div className="workspace-stack">
              <div className="workspace-page-header">
                <h1>Alerts &amp; Incident Management — {scopeDisplay}</h1>
                <p>
                  Unified multi-source alert review queue and operational incident lifecycle desk
                  scoped to <strong>{scopeDisplay}</strong>.
                </p>
              </div>
              {canAccessAlerts && (
                <UnifiedAlertCentre
                  session={session}
                  currentUser={currentUser}
                  sessionCallbacks={sessionCallbacks}
                  syncTick={liveSyncTick}
                  geoState={geoScope.state}
                  geoDistrict={geoScope.district}
                  onCreateIncidentFromAlert={(alert) => {
                    setIncidentDraft({
                      hazardCategory: alert.hazard_type || alert.hazard_category || "Heatwave",
                      severity: alert.severity || "Moderate",
                      title: `Incident: ${alert.title || alert.hazard_category}`,
                      location: alert.region_name || alert.affected_location || "",
                      linkedAlertId: alert.alert_id || "",
                    });
                    document
                      .getElementById("incident-desk-section")
                      ?.scrollIntoView({ behavior: "smooth" });
                  }}
                />
              )}
              <div id="incident-desk-section">
                <IncidentManagement
                  session={session}
                  currentUser={currentUser}
                  sessionCallbacks={sessionCallbacks}
                  formDraft={incidentDraft}
                  onUpdateFormDraft={setIncidentDraft}
                  syncTick={liveSyncTick}
                  geoState={geoScope.state}
                  geoDistrict={geoScope.district}
                />
              </div>
            </div>
          )}

          {route.view === "response" && (
            <div className="workspace-stack">
              <div className="workspace-page-header">
                <h1>Response Operations — {scopeDisplay}</h1>
                <p>
                  Emergency resource inventory and inter-department task tracking scoped to{" "}
                  <strong>{scopeDisplay}</strong>.
                </p>
              </div>
              <ResourceManagementPanel
                session={session}
                currentUser={currentUser}
                sessionCallbacks={sessionCallbacks}
                geoState={geoScope.state}
                geoDistrict={geoScope.district}
              />
              <DepartmentTasksPanel
                session={session}
                currentUser={currentUser}
                sessionCallbacks={sessionCallbacks}
                geoState={geoScope.state}
                geoDistrict={geoScope.district}
              />
            </div>
          )}

          {route.view === "field-reports" && (
            <div className="workspace-stack">
              <div className="workspace-page-header">
                <h1>Field Reports &amp; Ground Evidence — {scopeDisplay}</h1>
                <p>
                  Responder situational submissions and verified attachments scoped to{" "}
                  <strong>{scopeDisplay}</strong>.
                </p>
              </div>
              <FieldReportsPanel
                session={session}
                currentUser={currentUser}
                sessionCallbacks={sessionCallbacks}
                geoState={geoScope.state}
                geoDistrict={geoScope.district}
              />
            </div>
          )}

          {route.view === "notifications" && (
            <div className="workspace-stack">
              <div className="workspace-page-header">
                <h1>Operational Notifications &amp; Channel Delivery</h1>
                <p>
                  In-app escalation notifications, channel preferences, and adapter dispatch logs.
                </p>
              </div>
              <NotificationsPanel
                session={session}
                currentUser={currentUser}
                sessionCallbacks={sessionCallbacks}
                onUnreadCountChange={setUnreadNotifications}
                syncTick={liveSyncTick}
              />
            </div>
          )}

          {route.view === "admin" && (
            canAccessAdminPanel ? (
              <div className="workspace-stack">
                <div className="workspace-page-header">
                  <h1>Administration &amp; Source Governance</h1>
                  <p>
                    Data source configuration, ingestion scheduling, regional summaries, and RBAC user management.
                  </p>
                </div>
                <SourceHealthPanel
                  session={session}
                  currentUser={currentUser}
                  sessionCallbacks={sessionCallbacks}
                  onAfterIngest={() => setLiveSyncTick((t) => t + 1)}
                  syncTick={liveSyncTick}
                />
                <HazardMonitoringPanel
                  selectedLocationId={selectedLocationId}
                  onChangeLocationId={setSelectedLocationId}
                  locations={weatherLocations}
                  liveData={liveHeatData}
                  forecast3dData={forecast3dData}
                  loadingWeather={loadingHeat}
                  syncTick={liveSyncTick}
                />
                {isAdmin && (
                  <AdminUsersPanel
                    session={session}
                    currentUser={currentUser}
                    sessionCallbacks={sessionCallbacks}
                  />
                )}
              </div>
            ) : (
              <div className="ops-card">
                <h3>Access Restricted</h3>
                <p className="ops-subtitle">
                  Administration &amp; source governance requires <strong>ADMIN</strong> or{" "}
                  <strong>DISASTER_MANAGEMENT_OFFICER</strong> role permissions.
                </p>
                <button type="button" className="btn-ops-primary" onClick={() => navigateTo("/")}>
                  Return to National Overview
                </button>
              </div>
            )
          )}

          {route.view === "brand-preview" && <BrandPreviewPanel />}
        </main>
      </div>
    </div>
  );
}
