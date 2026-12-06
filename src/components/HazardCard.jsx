import HazardIcon from "./HazardIcon";
import DataFreshnessIndicator from "./DataFreshnessIndicator";
import { formatIstTimestamp } from "../utils/formatTime";

const SEVERITY_BADGE = {
  Critical: { label: "CRITICAL", className: "sev-critical" },
  High: { label: "HIGH", className: "sev-high" },
  Moderate: { label: "MODERATE", className: "sev-moderate" },
  Low: { label: "LOW", className: "sev-low" },
};

const CONDITION_BADGE = {
  VERIFIED_WARNING: { text: "Verified Active Warning", cls: "cond-warning" },
  LIVE_OBSERVATIONS: { text: "Available Live Observations", cls: "cond-live" },
  STALE: { text: "Stale Information", cls: "cond-stale" },
  NO_CURRENT_EVENT: { text: "No Current Event Found", cls: "cond-clear" },
  SOURCE_NOT_CONFIGURED: { text: "Source Not Configured", cls: "cond-unconf" },
  NOT_MONITORED: { text: "Not Currently Monitored", cls: "cond-unconf" },
};

export default function HazardCard({
  hazard,
  onOpenHazard,
  geoState = "",
  geoDistrict = "",
}) {
  const {
    slug,
    hazard_type: hazardType,
    data_state: dataState,
    condition_status: conditionStatus,
    condition_label: conditionLabel,
    monitoring_label: monitoringLabel,
    highest_severity: highestSeverity,
    live_events_count: liveCount = 0,
    active_alerts_count: activeAlertsCount = 0,
    verified_warnings_count: verifiedWarningsCount = 0,
    affected_states: affectedStates = [],
    affected_districts: affectedDistricts = [],
    latest_event_at: latestEventAt,
    last_source_sync: lastSourceSync,
    authority_actions_summary: actionsSummary = {},
  } = hazard;

  const sevMeta = highestSeverity ? SEVERITY_BADGE[highestSeverity] : null;
  const condMeta = CONDITION_BADGE[conditionStatus] || {
    text: conditionLabel || monitoringLabel,
    cls: "cond-unconf",
  };
  const totalActions = actionsSummary.total || 0;
  const completedOrVerified = (actionsSummary.completed || 0) + (actionsSummary.verified || 0);
  const scopeTitle = geoDistrict && geoState ? `${geoDistrict}, ${geoState}` : (geoState || "All India");

  return (
    <button
      type="button"
      className="hazard-grid-card"
      onClick={() => onOpenHazard(slug)}
      data-hazard-slug={slug}
    >
      <div className="hazard-card-top">
        <div className="hazard-title-group">
          <span className={`hazard-icon-box hazard-accent-${slug}`}>
            <HazardIcon slug={slug} size={20} />
          </span>
          <div>
            <h4>{hazardType}</h4>
            <span className={`hazard-condition-tag ${condMeta.cls}`}>
              {conditionLabel || condMeta.text}
            </span>
          </div>
        </div>
        <DataFreshnessIndicator dataState={dataState} compact />
      </div>

      <div className="hazard-card-mid">
        <div className="hazard-metric-cell">
          <span className="hazard-metric-label">Severity Tier</span>
          {sevMeta ? (
            <span className={`ops-badge ${sevMeta.className}`}>{sevMeta.label}</span>
          ) : (
            <span className="hazard-metric-na">
              {conditionStatus === "NO_CURRENT_EVENT" ? "No Active Event" : "Unavailable"}
            </span>
          )}
        </div>

        <div className="hazard-metric-cell">
          <span className="hazard-metric-label">Events / Alerts</span>
          <strong className="hazard-metric-value">
            {liveCount} / {activeAlertsCount}
          </strong>
        </div>

        <div className="hazard-metric-cell">
          <span className="hazard-metric-label">Actions Tracked</span>
          <strong className="hazard-metric-value">
            {totalActions > 0 ? `${completedOrVerified}/${totalActions}` : "0 logged"}
          </strong>
        </div>
      </div>

      <div className="hazard-card-regions">
        {slug === "heatwave" && geoState ? (
          <span>
            {scopeTitle} • ML calibrated only for Yamnampet pilot site
          </span>
        ) : verifiedWarningsCount > 0 ? (
          <span>
            {verifiedWarningsCount} verified official warning{verifiedWarningsCount !== 1 ? "s" : ""} in {scopeTitle}
          </span>
        ) : geoState ? (
          affectedDistricts.length > 0 ? (
            <span>Districts in {geoState}: {affectedDistricts.slice(0, 3).join(", ")}</span>
          ) : (
            <span>
              {conditionStatus === "NO_CURRENT_EVENT"
                ? `No attributed ${hazardType} events in ${scopeTitle}`
                : `${scopeTitle}: ${monitoringLabel}`}
            </span>
          )
        ) : affectedStates.length > 0 ? (
          <span>
            States: {affectedStates.slice(0, 3).join(", ")}
            {affectedStates.length > 3 ? ` +${affectedStates.length - 3}` : ""}
          </span>
        ) : (
          <span>
            {conditionStatus === "NO_CURRENT_EVENT"
              ? "All-India feeds active • No current events found"
              : "Configure authoritative feed for regional triggers"}
          </span>
        )}
      </div>

      <div className="hazard-card-footer">
        <span className="hazard-sync-ts">
          {latestEventAt
            ? `Event: ${formatIstTimestamp(latestEventAt)}`
            : lastSourceSync
            ? `Synced: ${formatIstTimestamp(lastSourceSync)}`
            : "No feed sync recorded"}
        </span>
        <span className="hazard-open-link">Open Intelligence →</span>
      </div>
    </button>
  );
}
