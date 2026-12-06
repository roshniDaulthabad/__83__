import { formatIstTimestamp } from "../utils/formatTime";

const STATE_META = {
  LIVE: { label: "Live Data", className: "state-badge-live" },
  "STALE DATA": { label: "Stale Data", className: "state-badge-stale" },
  "DATA UNAVAILABLE": { label: "Data Unavailable", className: "state-badge-unavailable" },
  "SOURCE NOT CONFIGURED": {
    label: "Source Not Configured",
    className: "state-badge-unconfigured",
  },
  "NOT CURRENTLY MONITORED": {
    label: "Not Currently Monitored",
    className: "state-badge-unconfigured",
  },
  DEMO: { label: "Demo Data", className: "state-badge-demo" },
  HISTORICAL: { label: "Historical", className: "state-badge-historical" },
};

export default function DataFreshnessIndicator({
  dataState = "DATA UNAVAILABLE",
  lastUpdated = null,
  compact = false,
}) {
  const key = String(dataState || "DATA UNAVAILABLE").toUpperCase();
  const meta = STATE_META[key] || STATE_META["DATA UNAVAILABLE"];

  return (
    <span className={`freshness-pill ${meta.className}`}>
      <span className="freshness-dot" aria-hidden="true" />
      <span>{meta.label}</span>
      {!compact && lastUpdated && (
        <span className="freshness-ts">• {formatIstTimestamp(lastUpdated)}</span>
      )}
    </span>
  );
}
