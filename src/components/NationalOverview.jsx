import { useEffect, useState } from "react";
import { API_BASE } from "../authClient";
import HazardGrid from "./HazardGrid";
import DisasterMapPanel from "./DisasterMapPanel";
import RecentActivityPanel from "./RecentActivityPanel";
import ResponseReadinessPanel from "./ResponseReadinessPanel";
import { formatIstTimestamp } from "../utils/formatTime";

export default function NationalOverview({
  onOpenHazard,
  onNavigate,
  syncTick = 0,
  geoState = "",
  geoDistrict = "",
  onChangeGeoScope,
  onResetGeoScope,
  onSelectLocationForWeather,
  session,
}) {
  const [overview, setOverview] = useState(null);
  const [freshness, setFreshness] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (geoState) params.set("state", geoState);
    if (geoDistrict) params.set("district", geoDistrict);
    const qs = params.toString();

    fetch(`${API_BASE}/api/hazards/overview${qs ? `?${qs}` : ""}`)
      .then(async (res) => {
        const d = await res.json();
        if (!res.ok || !d?.success) throw new Error(d?.error || `HTTP ${res.status}`);
        return d;
      })
      .then((ovData) => {
        if (!cancelled) {
          setOverview(ovData);
          setFreshness(ovData.freshness || null);
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Unable to load disaster intelligence overview.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [geoState, geoDistrict, syncTick]);

  const counts = overview?.summary_counts || {};
  const hazards = overview?.hazards || [];
  const readiness = overview?.readiness_breakdown || [];
  const unattributed = overview?.unattributed_counts || {};
  const actionsByStatus = counts.authority_actions_by_status || {};

  const scopeLabel = geoDistrict && geoState
    ? `${geoDistrict}, ${geoState}`
    : (geoState || "All India");

  const heroTitle = geoDistrict && geoState
    ? `${geoDistrict.toUpperCase()}, ${geoState.toUpperCase()} — DISTRICT DISASTER INTELLIGENCE`
    : geoState
    ? `${geoState.toUpperCase()} — STATE DISASTER INTELLIGENCE`
    : "KAVACH — NATIONAL DISASTER INTELLIGENCE";

  const heroKicker = geoDistrict
    ? "DISTRICT COMMAND VIEW"
    : geoState
    ? "STATE & UNION TERRITORY COMMAND VIEW"
    : "NATIONAL MULTI-HAZARD COMMAND";

  const hasUnattributed =
    Boolean(geoState) &&
    ((unattributed.events || 0) > 0 || (unattributed.alerts || 0) > 0 || (unattributed.incidents || 0) > 0);

  return (
    <div className="national-overview-stack">
      <section className="overview-hero-banner">
        <div>
          <span className="overview-kicker">{heroKicker}</span>
          <h1>{heroTitle}</h1>
          <p className="overview-lead">
            {geoState
              ? `Operational hazard situational overview, geospatial feeds, and response readiness strictly scoped to ${scopeLabel}.`
              : "Unified operational situational view across nine monitored natural hazards in India. Sources, ingestion freshness, and unconfigured feeds remain explicitly differentiated."}
          </p>
        </div>

        <div className="overview-filter-controls">
          {geoState && onResetGeoScope && (
            <button
              type="button"
              className="btn-ops-secondary"
              onClick={onResetGeoScope}
            >
              Reset to All India
            </button>
          )}
          <div className="overview-sync-meta">
            <span>Latest Feed Sync</span>
            <strong>{formatIstTimestamp(freshness?.latest_ingestion_at)}</strong>
          </div>
        </div>
      </section>

      {hasUnattributed && (
        <div className="ops-disclaimer-box">
          <strong>Geographic Attribution Transparency:</strong> {unattributed.events || 0} hazard
          event(s), {unattributed.alerts || 0} alert(s), and {unattributed.incidents || 0} incident(s)
          lack reliable state/district attribution and are strictly excluded from{" "}
          <strong>{scopeLabel}</strong> counts rather than arbitrarily assigned.
        </div>
      )}

      {error && <div className="ops-state-box ops-state-error">{error}</div>}

      {/* Section 4: Scope-Derived Summary Strip */}
      <section className="national-kpi-strip" aria-label={`${scopeLabel} situational metrics`}>
        <div className="national-kpi-card">
          <span className="kpi-label">Verified Official Warnings</span>
          <strong className="kpi-value">{counts.active_verified_warnings ?? 0}</strong>
          <small>Non-demo active warnings in {scopeLabel}</small>
        </div>

        <div className="national-kpi-card">
          <span className="kpi-label">Events Requiring Attention</span>
          <strong className="kpi-value">{counts.hazard_events_attention ?? 0}</strong>
          <small>Live ingested observations in {scopeLabel}</small>
        </div>

        <div className="national-kpi-card">
          <span className="kpi-label">Active Incidents</span>
          <strong className="kpi-value">{counts.active_incidents ?? 0}</strong>
          <small>
            <button type="button" className="inline-text-btn" onClick={() => onNavigate("/alerts-incidents")}>
              Incident desk ({scopeLabel}) →
            </button>
          </small>
        </div>

        <div className="national-kpi-card">
          <span className="kpi-label">Pending Alert Reviews</span>
          <strong className="kpi-value">{counts.pending_alert_reviews ?? 0}</strong>
          <small>
            <button type="button" className="inline-text-btn" onClick={() => onNavigate("/alerts-incidents")}>
              Review queue ({scopeLabel}) →
            </button>
          </small>
        </div>

        <div className="national-kpi-card">
          <span className="kpi-label">Available Resources</span>
          <strong className="kpi-value">{counts.available_registered_resources ?? 0}</strong>
          <small>{counts.available_resource_units ?? 0} units ready in {scopeLabel}</small>
        </div>

        <div className="national-kpi-card">
          <span className="kpi-label">Open Response Tasks</span>
          <strong className="kpi-value">{counts.open_tasks ?? 0}</strong>
          <small>
            <button type="button" className="inline-text-btn" onClick={() => onNavigate("/response")}>
              Tasks ({scopeLabel}) →
            </button>
          </small>
        </div>
      </section>

      {/* Section 3: Nine Geographically Responsive Hazard Cards */}
      <section className="section-block">
        <div className="section-heading-row">
          <div>
            <h2>Nine Primary Hazards — {scopeLabel}</h2>
            <p>
              Select any hazard module for detailed telemetry, forecast boundaries, prevention SOPs,
              and tracked authority implementation in <strong>{scopeLabel}</strong>.
            </p>
          </div>
          {geoState && onResetGeoScope && (
            <button
              type="button"
              className="btn-ops-secondary btn-sm"
              onClick={onResetGeoScope}
            >
              Reset to All India
            </button>
          )}
        </div>

        <HazardGrid
          hazards={hazards}
          loading={loading}
          onOpenHazard={onOpenHazard}
          geoState={geoState}
          geoDistrict={geoDistrict}
        />
      </section>

      {/* Section 2A: Synchronized Geographic Situation Map */}
      <section className="section-block">
        <DisasterMapPanel
          session={session}
          syncTick={syncTick}
          geoState={geoState}
          geoDistrict={geoDistrict}
          onChangeGeoScope={onChangeGeoScope}
          onSelectLocationForWeather={onSelectLocationForWeather}
        />
      </section>

      {/* Sections 2B & 2C: Recent Hazard Activity + Response Coordination Snapshot */}
      <section className="overview-lower-grid">
        <RecentActivityPanel
          geoState={geoState}
          geoDistrict={geoDistrict}
          onOpenHazard={onOpenHazard}
          onNavigate={onNavigate}
          syncTick={syncTick}
        />

        <div className="ops-card">
          <div className="ops-header-row">
            <div>
              <h3>Response Coordination Snapshot — {scopeLabel}</h3>
              <p className="ops-subtitle">
                Direct operational counts scoped strictly to <strong>{scopeLabel}</strong>
              </p>
            </div>
          </div>

          <div className="snapshot-links-list">
            <button type="button" className="snapshot-row-btn" onClick={() => onNavigate("/alerts-incidents")}>
              <div>
                <strong>Alert Review Status</strong>
                <span>Pending officer review in {scopeLabel}</span>
              </div>
              <span className="snapshot-count-badge">{counts.pending_alert_reviews ?? 0}</span>
            </button>

            <button type="button" className="snapshot-row-btn" onClick={() => onNavigate("/alerts-incidents")}>
              <div>
                <strong>Active Incidents</strong>
                <span>Open field &amp; response operations in {scopeLabel}</span>
              </div>
              <span className="snapshot-count-badge">{counts.active_incidents ?? 0}</span>
            </button>

            <button type="button" className="snapshot-row-btn" onClick={() => onNavigate("/response")}>
              <div>
                <strong>Available Response Resources</strong>
                <span>
                  {counts.available_registered_resources ?? 0} available / {counts.total_resources ?? 0} registered in {scopeLabel}
                </span>
              </div>
              <span className="snapshot-count-badge">{counts.available_registered_resources ?? 0}</span>
            </button>

            <button type="button" className="snapshot-row-btn" onClick={() => onNavigate("/response")}>
              <div>
                <strong>Open Department Tasks</strong>
                <span>Assigned tasks active in {scopeLabel}</span>
              </div>
              <span className="snapshot-count-badge">{counts.open_tasks ?? 0}</span>
            </button>

            <button type="button" className="snapshot-row-btn" onClick={() => onNavigate("/field-reports")}>
              <div>
                <strong>Pending Field Report Verification</strong>
                <span>
                  {counts.pending_field_reports ?? 0} unverified / {counts.total_field_reports ?? 0} total in {scopeLabel}
                </span>
              </div>
              <span className="snapshot-count-badge">{counts.pending_field_reports ?? 0}</span>
            </button>

            <button
              type="button"
              className="snapshot-row-btn"
              onClick={() => {
                const firstTracked = hazards.find((h) => (h?.authority_actions_summary?.total || 0) > 0);
                onOpenHazard(firstTracked?.slug || "heatwave");
              }}
            >
              <div>
                <strong>Authority Actions by Status ({counts.authority_actions_total ?? 0})</strong>
                <div className="action-status-chips">
                  <span>In Progress: {actionsByStatus["In Progress"] ?? 0}</span>
                  <span>Completed: {actionsByStatus["Completed"] ?? 0}</span>
                  <span>Verified: {actionsByStatus["Verified"] ?? 0}</span>
                  <span>Delayed: {actionsByStatus["Delayed"] ?? 0}</span>
                </div>
              </div>
              <span className="snapshot-count-badge">{counts.authority_actions_total ?? 0}</span>
            </button>
          </div>
        </div>
      </section>

      {/* Section 2D: Geographic Response Readiness */}
      <ResponseReadinessPanel
        scopeLabel={scopeLabel}
        readiness={readiness}
        totalResources={counts.total_resources ?? 0}
        availableResources={counts.available_registered_resources ?? 0}
        availableUnits={counts.available_resource_units ?? 0}
        onOpenResponse={() => onNavigate("/response")}
      />
    </div>
  );
}
