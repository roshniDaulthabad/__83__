import { useEffect, useState } from "react";
import { API_BASE } from "../authClient";
import { HAZARD_BY_SLUG, HAZARD_CATALOG } from "../data/hazardCatalog";
import HazardIcon from "./HazardIcon";
import DataFreshnessIndicator from "./DataFreshnessIndicator";
import CurrentConditions from "./CurrentConditions";
import FutureOutlook from "./FutureOutlook";
import ImpactAssessment from "./ImpactAssessment";
import PreventionGuidance from "./PreventionGuidance";
import AuthorityActionPlan from "./AuthorityActionPlan";
import ImplementationTracker from "./ImplementationTracker";
import SourcesMethodologyPanel from "./SourcesMethodologyPanel";

export default function HazardDetailLayout({
  slug,
  onSelectHazard,
  onBackToOverview,
  session,
  currentUser,
  sessionCallbacks,
  weatherLocations,
  selectedLocationId,
  onChangeLocationId,
  liveHeatData,
  loadingWeather,
  forecast3dData,
  loading3d,
  forecast3dError,
  syncTick = 0,
  geoState = "",
  geoDistrict = "",
  onResetGeoScope,
}) {
  const hazardConfig = HAZARD_BY_SLUG[slug];
  const [detail, setDetail] = useState(null);
  const [loadingDetail, setLoadingDetail] = useState(true);
  const [detailError, setDetailError] = useState("");
  const [prefillRec, setPrefillRec] = useState(null);

  useEffect(() => {
    if (!hazardConfig) return undefined;
    let cancelled = false;
    const params = new URLSearchParams();
    if (geoState) params.set("state", geoState);
    if (geoDistrict) params.set("district", geoDistrict);
    const qs = params.toString();

    fetch(`${API_BASE}/api/hazards/${encodeURIComponent(slug)}${qs ? `?${qs}` : ""}`)
      .then(async (res) => {
        const d = await res.json();
        if (!res.ok || !d?.success) throw new Error(d?.error || `HTTP ${res.status}`);
        return d;
      })
      .then((d) => {
        if (!cancelled) {
          setDetail(d);
          setDetailError("");
          setLoadingDetail(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setDetailError(err?.message || "Unable to load hazard detail.");
          setLoadingDetail(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [slug, geoState, geoDistrict, syncTick, hazardConfig]);

  if (!hazardConfig) {
    return (
      <div className="ops-card">
        <h3>Hazard Module Not Found</h3>
        <p className="ops-subtitle">Requested hazard &ldquo;{slug}&rdquo; is not in KAVACH catalog.</p>
        <button type="button" className="btn-ops-primary" onClick={onBackToOverview}>
          Return to National Overview
        </button>
      </div>
    );
  }

  const hazardMeta = detail?.hazard;
  const role = currentUser?.role || "FIELD_RESPONDER";
  const canCreateActions = role === "ADMIN" || role === "DISASTER_MANAGEMENT_OFFICER";
  const selectedLocationMeta = weatherLocations.find((l) => l.location_id === selectedLocationId);
  const scopeLabel = geoDistrict && geoState
    ? `${geoDistrict}, ${geoState}`
    : (geoState || "All India (National View)");

  return (
    <div className="hazard-detail-page">
      {/* Quick Hazard Switcher Strip */}
      <div className="hazard-switcher-strip" role="navigation" aria-label="Switch hazard intelligence page">
        <button
          type="button"
          className="hazard-switch-pill back-pill"
          onClick={onBackToOverview}
        >
          ← All 9 Hazards
        </button>
        {HAZARD_CATALOG.map((item) => (
          <button
            key={item.slug}
            type="button"
            className={`hazard-switch-pill ${item.slug === slug ? "active" : ""}`}
            onClick={() => onSelectHazard(item.slug)}
          >
            <HazardIcon slug={item.slug} size={15} />
            <span>{item.hazardType}</span>
          </button>
        ))}
      </div>

      {/* Section A: Hazard Overview */}
      <section className="hazard-hero-card">
        <div className="hazard-hero-top">
          <div className="hazard-hero-title-group">
            <span className={`hazard-hero-icon hazard-accent-${slug}`}>
              <HazardIcon slug={slug} size={28} />
            </span>
            <div>
              <div className="hazard-hero-eyebrow">
                <span>SECTION A — HAZARD INTELLIGENCE MODULE</span>
                <span>• {hazardConfig.category}</span>
                <span>• SCOPE: {scopeLabel.toUpperCase()}</span>
              </div>
              <h1>{hazardConfig.hazardType}</h1>
            </div>
          </div>

          <div className="hazard-hero-status-box">
            {hazardMeta && (
              <DataFreshnessIndicator
                dataState={hazardMeta.data_state}
                lastUpdated={hazardMeta.latest_event_at || hazardMeta.last_source_sync}
              />
            )}
            <div className="hazard-hero-submetrics">
              <span>Live Events: <strong>{hazardMeta?.live_events_count ?? 0}</strong></span>
              <span>Active Alerts: <strong>{hazardMeta?.active_alerts_count ?? 0}</strong></span>
              <span>
                Status: <strong>{hazardMeta?.condition_label || "Unavailable"}</strong>
              </span>
            </div>
          </div>
        </div>

        <p className="hazard-hero-summary">{hazardConfig.summary}</p>

        {geoState && (
          <div className="hazard-hero-filter-row">
            <span className="table-sub-text">
              Active geographic filter: <strong>{scopeLabel}</strong> (use header selector to change scope)
            </span>
            {onResetGeoScope && (
              <button
                type="button"
                className="btn-ops-secondary btn-sm"
                onClick={onResetGeoScope}
              >
                Reset to All India
              </button>
            )}
          </div>
        )}
      </section>

      {detailError && <div className="ops-state-box ops-state-error">{detailError}</div>}
      {loadingDetail && !detail && (
        <div className="ops-state-box">Synchronizing {hazardConfig.hazardType} telemetry...</div>
      )}

      {/* Section B: Current Conditions */}
      <CurrentConditions
        hazardDetail={detail}
        hazardConfig={hazardConfig}
        weatherLocations={weatherLocations}
        selectedLocationId={selectedLocationId}
        onChangeLocationId={onChangeLocationId}
        liveHeatData={liveHeatData}
        loadingWeather={loadingWeather}
      />

      {/* Section C: Future Conditions & Limitations */}
      <FutureOutlook
        hazardConfig={hazardConfig}
        hazardDetail={detail}
        liveHeatData={liveHeatData}
        forecast3dData={forecast3dData}
        loading3d={loading3d}
        forecast3dError={forecast3dError}
        selectedLocationName={selectedLocationMeta?.name || "Yamnampet, Telangana"}
      />

      {/* Section D: Risk & Impact */}
      <ImpactAssessment hazardConfig={hazardConfig} hazardDetail={detail} />

      {/* Section E: Prevention & Preparedness */}
      <PreventionGuidance hazardConfig={hazardConfig} />

      {/* Section F: Recommended Authority Action Plan & Implementation Tracker */}
      <div className="section-f-stack">
        <AuthorityActionPlan
          hazardConfig={hazardConfig}
          canCreateActions={canCreateActions}
          onPrefillTracker={(rec) => {
            setPrefillRec(rec);
            document.getElementById("kavach-impl-tracker")?.scrollIntoView({ behavior: "smooth" });
          }}
        />

        <div id="kavach-impl-tracker">
          <ImplementationTracker
            hazardType={hazardConfig.hazardType}
            session={session}
            currentUser={currentUser}
            sessionCallbacks={sessionCallbacks}
            prefillRec={prefillRec}
            onClearPrefill={() => setPrefillRec(null)}
            syncTick={syncTick}
            geoState={geoState}
            geoDistrict={geoDistrict}
          />
        </div>
      </div>

      {/* Provenance, Model Registry & Limitations Drawer */}
      <SourcesMethodologyPanel hazardDetail={detail} hazardConfig={hazardConfig} />
    </div>
  );
}
