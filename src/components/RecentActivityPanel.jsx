import { useEffect, useState } from "react";
import { API_BASE } from "../authClient";
import DataFreshnessIndicator from "./DataFreshnessIndicator";
import { formatIstTimestamp } from "../utils/formatTime";
import { HAZARD_BY_TYPE } from "../data/hazardCatalog";

const HAZARDS = [
  "Heatwave",
  "Flood",
  "Cyclone",
  "Earthquake",
  "Landslide",
  "Drought",
  "Forest Fire",
  "Severe Storm",
  "Tsunami",
];
const SEVERITIES = ["Critical", "High", "Moderate", "Low"];

export default function RecentActivityPanel({
  geoState = "",
  geoDistrict = "",
  onOpenHazard,
  onNavigate,
  syncTick = 0,
}) {
  const [hazardFilter, setHazardFilter] = useState("");
  const [severityFilter, setSeverityFilter] = useState("");
  const [hoursFilter, setHoursFilter] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(8);

  const [events, setEvents] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [inspectedEvent, setInspectedEvent] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams({
      page: String(page),
      page_size: String(pageSize),
      inside_india_only: "true",
    });
    if (geoState) params.set("state", geoState);
    if (geoDistrict) params.set("district", geoDistrict);
    if (hazardFilter) params.set("hazard_type", hazardFilter);
    if (severityFilter) params.set("severity", severityFilter);
    if (hoursFilter) params.set("hours", hoursFilter);

    fetch(`${API_BASE}/api/hazard-events?${params.toString()}`)
      .then(async (res) => {
        const d = await res.json();
        if (!res.ok || !d?.success) throw new Error(d?.error || `HTTP ${res.status}`);
        return d;
      })
      .then((d) => {
        if (!cancelled) {
          setEvents(Array.isArray(d.events) ? d.events : []);
          setTotal(Number(d.total || 0));
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Unable to fetch hazard activity.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [geoState, geoDistrict, hazardFilter, severityFilter, hoursFilter, page, pageSize, syncTick]);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const scopeLabel = geoDistrict && geoState
    ? `${geoDistrict}, ${geoState}`
    : (geoState || "All India");

  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Recent Hazard Activity — {scopeLabel}</h3>
          <p className="ops-subtitle">
            Verified and ingested records filtered strictly by backend geography. Independent events
            preserve original source attribution and timestamps.
          </p>
        </div>
        <div className="ops-header-badges">
          <span className="ops-count-badge">{total} Total</span>
          <button
            type="button"
            className="btn-ops-secondary btn-sm"
            onClick={() => onNavigate("/alerts-incidents")}
          >
            Alerts &amp; Incidents
          </button>
        </div>
      </div>

      <div className="activity-filter-bar">
        <select
          className="ops-select"
          value={hazardFilter}
          onChange={(e) => {
            setHazardFilter(e.target.value);
            setPage(1);
          }}
        >
          <option value="">All 9 Hazards</option>
          {HAZARDS.map((h) => (
            <option key={h} value={h}>{h}</option>
          ))}
        </select>

        <select
          className="ops-select"
          value={severityFilter}
          onChange={(e) => {
            setSeverityFilter(e.target.value);
            setPage(1);
          }}
        >
          <option value="">All Severities</option>
          {SEVERITIES.map((s) => (
            <option key={s} value={s}>{s}</option>
          ))}
        </select>

        <select
          className="ops-select"
          value={hoursFilter}
          onChange={(e) => {
            setHoursFilter(e.target.value);
            setPage(1);
          }}
        >
          <option value="">All Time Windows</option>
          <option value="24">Last 24 Hours</option>
          <option value="72">Last 72 Hours</option>
          <option value="168">Last 7 Days</option>
        </select>

        <button
          type="button"
          className="btn-ops-secondary btn-sm"
          onClick={() => {
            setPageSize((prev) => (prev === 8 ? 25 : 8));
            setPage(1);
          }}
        >
          {pageSize === 8 ? "View More (25/pg)" : "Compact (8/pg)"}
        </button>
      </div>

      {error && <div className="ops-state-box ops-state-error">{error}</div>}

      {loading ? (
        <div className="ops-state-box">Loading recent hazard activity for {scopeLabel}...</div>
      ) : events.length === 0 ? (
        <div className="ops-state-box">
          No hazard events matched {scopeLabel} with the active filters.
          {geoState && " Records lacking verified state/district attribution are excluded from regional views."}
        </div>
      ) : (
        <>
          <div className="ops-table-wrap">
            <table className="ops-table activity-compact-table">
              <thead>
                <tr>
                  <th>Hazard &amp; Title</th>
                  <th>State / District</th>
                  <th>Severity &amp; Class</th>
                  <th>Issuing Source</th>
                  <th>Event / Sync Time</th>
                  <th>Inspect</th>
                </tr>
              </thead>
              <tbody>
                {events.map((ev) => {
                  const slug = HAZARD_BY_TYPE[ev.hazard_type]?.slug;
                  return (
                    <tr key={ev.event_id}>
                      <td>
                        <div className="activity-title-cell">
                          <span className="recent-event-type">{ev.hazard_type}</span>
                          <strong>{ev.title}</strong>
                          {ev.correlation_group_id && (
                            <span className="correlation-mini-tag">
                              Correlated group: {ev.correlation_group_id}
                            </span>
                          )}
                        </div>
                      </td>
                      <td>
                        <div>{ev.state || "India / Unattributed"}</div>
                        <div className="table-sub-text">
                          {ev.district || ev.location_description || "District not specified"}
                        </div>
                      </td>
                      <td>
                        <div className="activity-badges-stack">
                          <span className={`ops-badge sev-${String(ev.severity || "low").toLowerCase()}`}>
                            {ev.severity}
                          </span>
                          <DataFreshnessIndicator dataState={ev.data_classification} compact />
                        </div>
                      </td>
                      <td>
                        <div>{ev.issuing_authority}</div>
                        <div className="table-sub-text">{ev.source_name}</div>
                      </td>
                      <td>
                        <div>Orig: {formatIstTimestamp(ev.published_at)}</div>
                        <div className="table-sub-text">
                          Sync: {formatIstTimestamp(ev.ingested_at)}
                        </div>
                      </td>
                      <td>
                        <div className="activity-actions-cell">
                          <button
                            type="button"
                            className="btn-ops-secondary btn-sm"
                            onClick={() => setInspectedEvent(ev)}
                          >
                            Details
                          </button>
                          {slug && (
                            <button
                              type="button"
                              className="inline-text-btn"
                              onClick={() => onOpenHazard(slug)}
                            >
                              Module →
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="activity-pagination-bar">
            <span className="table-sub-text">
              Showing page {page} of {totalPages} ({total} matching events)
            </span>
            <div className="activity-page-btns">
              <button
                type="button"
                className="btn-ops-secondary btn-sm"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                ← Previous
              </button>
              <button
                type="button"
                className="btn-ops-secondary btn-sm"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              >
                Next →
              </button>
            </div>
          </div>
        </>
      )}

      {inspectedEvent && (
        <div className="tracker-detail-drawer">
          <div className="tracker-drawer-header">
            <div>
              <h4>
                {inspectedEvent.hazard_type}: {inspectedEvent.title}
              </h4>
              <p className="ops-subtitle">
                {inspectedEvent.issuing_authority} • Event ID: {inspectedEvent.event_id} •{" "}
                Geo Status: {inspectedEvent.geo_verification_status}
              </p>
            </div>
            <button
              type="button"
              className="btn-ops-secondary btn-sm"
              onClick={() => setInspectedEvent(null)}
            >
              Close
            </button>
          </div>
          <p className="hazard-event-desc">{inspectedEvent.description}</p>
          {inspectedEvent.correlation_note && (
            <div className="ops-disclaimer-box">{inspectedEvent.correlation_note}</div>
          )}
        </div>
      )}
    </div>
  );
}
