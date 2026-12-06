import { useCallback, useEffect, useState } from "react";
import { authorizedFetch } from "../authClient";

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

const SEVERITIES = ["Low", "Moderate", "High", "Critical"];
const ALERT_STATUSES = ["New", "Under Review", "Approved", "Active", "Resolved", "Expired"];

const severityClass = (severity) => {
  const s = String(severity || "").toLowerCase();
  if (s === "critical") return "sev-critical";
  if (s === "high") return "sev-high";
  if (s === "moderate") return "sev-moderate";
  return "sev-low";
};

const alertStatusClass = (status) => {
  const s = String(status || "").toLowerCase().replace(/\s+/g, "-");
  return `ops-status-${s}`;
};

export default function UnifiedAlertCentre({
  session,
  currentUser,
  sessionCallbacks,
  onCreateIncidentFromAlert,
  syncTick = 0,
  geoState = "",
  geoDistrict = "",
}) {
  const [alerts, setAlerts] = useState([]);
  const [classCounts, setClassCounts] = useState({ total: 0, live: 0, stale: 0, historical: 0, demo: 0 });
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const [classificationFilter, setClassificationFilter] = useState("LIVE");
  const [hazardFilter, setHazardFilter] = useState("");
  const [severityFilter, setSeverityFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [locationFilter, setLocationFilter] = useState("");
  const [searchQuery, setSearchQuery] = useState("");

  const [selectedAlertId, setSelectedAlertId] = useState(null);
  const [selectedAlert, setSelectedAlert] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const [reason, setReason] = useState("");
  const [reviewSubmitting, setReviewSubmitting] = useState(false);
  const [reviewMessage, setReviewMessage] = useState("");
  const [reviewError, setReviewError] = useState("");

  const buildAlertsQuery = useCallback(() => {
    const params = new URLSearchParams();
    if (classificationFilter) params.set("classification", classificationFilter);
    if (hazardFilter) params.set("hazard", hazardFilter);
    if (severityFilter) params.set("severity", severityFilter);
    if (statusFilter) params.set("status", statusFilter);
    if (geoState) params.set("state", geoState);
    if (geoDistrict) params.set("district", geoDistrict);
    if (locationFilter.trim()) params.set("location", locationFilter.trim());
    if (searchQuery.trim()) params.set("q", searchQuery.trim());
    const qs = params.toString();
    return `/api/alerts${qs ? `?${qs}` : ""}`;
  }, [classificationFilter, hazardFilter, severityFilter, statusFilter, geoState, geoDistrict, locationFilter, searchQuery]);

  useEffect(() => {
    let cancelled = false;
    authorizedFetch(buildAlertsQuery(), {}, session, sessionCallbacks)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          setAlerts(data.alerts || []);
          if (data.classification_counts) {
            setClassCounts(data.classification_counts);
          }
          setNotice(data.notice || "");
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Failed to load alerts from KAVACH backend.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [buildAlertsQuery, refreshTick, syncTick, session, sessionCallbacks]);

  const handleSelectAlert = (alertId) => {
    setSelectedAlertId(alertId);
    setReviewMessage("");
    setReviewError("");
    setDetailLoading(true);
    authorizedFetch(
      `/api/alerts/${encodeURIComponent(alertId)}`,
      {},
      session,
      sessionCallbacks
    )
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        setSelectedAlert(data.alert);
        setDetailLoading(false);
      })
      .catch((err) => {
        setReviewError(err?.message || "Failed to load alert details.");
        setDetailLoading(false);
      });
  };

  const handleReviewAction = async (action) => {
    if (!selectedAlert) return;
    setReviewSubmitting(true);
    setReviewError("");
    setReviewMessage("");
    try {
      const resp = await authorizedFetch(
        `/api/alerts/${encodeURIComponent(selectedAlert.alert_id)}/review`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            action,
            reason,
          }),
        },
        session,
        sessionCallbacks
      );
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setSelectedAlert(data.alert);
      setReason("");
      setReviewMessage(
        `Action '${action}' recorded for ${data.alert.alert_id} (Status: ${data.alert.alert_status}).`
      );
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setReviewError(err?.message || "Unable to submit review action.");
    } finally {
      setReviewSubmitting(false);
    }
  };

  const resetFilters = () => {
    setLoading(true);
    setClassificationFilter("LIVE");
    setHazardFilter("");
    setSeverityFilter("");
    setStatusFilter("");
    setLocationFilter("");
    setSearchQuery("");
  };

  const getAvailableActions = (alert) => {
    if (!alert) return [];
    const s = alert.alert_status;
    if (s === "New") {
      return [
        { action: "start_review", label: "Start Officer Review", style: "btn-ops-secondary" },
        { action: "approve", label: "Approve Alert", style: "btn-ops-primary" },
        { action: "reject", label: "Reject Alert", style: "btn-ops-danger" },
      ];
    }
    if (s === "Under Review") {
      return [
        { action: "approve", label: "Approve Alert", style: "btn-ops-primary" },
        { action: "reject", label: "Reject Alert", style: "btn-ops-danger" },
      ];
    }
    if (s === "Approved") {
      return [
        {
          action: "activate_response",
          label: "Activate Internal KAVACH Response",
          style: "btn-ops-primary",
        },
        { action: "resolve", label: "Mark Resolved", style: "btn-ops-secondary" },
      ];
    }
    if (s === "Active") {
      return [{ action: "resolve", label: "Mark Resolved", style: "btn-ops-secondary" }];
    }
    return [];
  };

  const handleConvertToIncident = (alertObj) => {
    setReviewSubmitting(true);
    setReviewMessage("");
    setReviewError("");
    authorizedFetch(
      `/api/alerts/${encodeURIComponent(alertObj.alert_id)}/convert-to-incident`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      },
      session,
      sessionCallbacks
    )
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        setReviewMessage(
          `Converted to incident ${data.incident.incident_id}. Operational workflow moved to Incident Management.`
        );
        setRefreshTick((t) => t + 1);
        onCreateIncidentFromAlert?.(alertObj, data.incident);
      })
      .catch((err) => {
        setReviewError(err?.message || "Failed to convert alert to incident.");
      })
      .finally(() => {
        setReviewSubmitting(false);
      });
  };

  return (
    <section id="alerts" className="dashboard-section">
      <div className="section-divider">
        <span>02</span>
        <strong>UNIFIED ALERT CENTRE</strong>
      </div>

      <div className="card ops-card">
        <div className="card-header-with-badge">
          <div>
            <h3>MULTI-HAZARD ALERT TRIAGE &amp; OFFICER REVIEW</h3>
            <span className="card-subheading">
              Restricted to ADMIN and DISASTER_MANAGEMENT_OFFICER • Server-verified identity
            </span>
          </div>
          <span className="demo-data-badge">
            {classificationFilter === "DEMO"
              ? `DEMO SEEDS (${classCounts.demo})`
              : classificationFilter === "HISTORICAL"
              ? `HISTORICAL ARCHIVE (${classCounts.historical})`
              : classificationFilter === "STALE"
              ? `STALE / EXPIRED (${classCounts.stale})`
              : `LIVE OPERATIONAL (${classCounts.live})`}
          </span>
        </div>

        <div className="phase-tabs-row" role="tablist" aria-label="Alert classification filter">
          {[
            { key: "LIVE", label: `Live Operational (${classCounts.live})` },
            { key: "STALE", label: `Stale / Expired (${classCounts.stale})` },
            { key: "HISTORICAL", label: `Historical >14d (${classCounts.historical})` },
            { key: "DEMO", label: `DEMO Seeds (${classCounts.demo})` },
            { key: "", label: `All (${classCounts.total})` },
          ].map((tab) => (
            <button
              key={tab.key || "ALL"}
              type="button"
              role="tab"
              aria-selected={classificationFilter === tab.key}
              className={`btn-ops-secondary btn-sm ${classificationFilter === tab.key ? "active" : ""}`}
              onClick={() => {
                setSelectedAlertId(null);
                setSelectedAlert(null);
                setClassificationFilter(tab.key);
              }}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="ops-disclaimer-box">
          <strong>Operational Governance Notice:</strong>{" "}
          {notice ||
            "Incoming alerts represent informational telemetry only and do not issue government warnings."}
        </div>

        <div className="ops-filter-bar">
          <input
            type="text"
            className="ops-input"
            placeholder="Search ID, title, or description..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            aria-label="Search alerts"
          />
          <select
            className="ops-select"
            value={hazardFilter}
            onChange={(e) => setHazardFilter(e.target.value)}
            aria-label="Filter by hazard"
          >
            <option value="">All Hazards</option>
            {HAZARDS.map((h) => (
              <option key={h} value={h}>
                {h}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value)}
            aria-label="Filter by severity"
          >
            <option value="">All Severities</option>
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            aria-label="Filter by alert status"
          >
            <option value="">All Statuses</option>
            {ALERT_STATUSES.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>
          <input
            type="text"
            className="ops-input"
            placeholder="Filter location..."
            value={locationFilter}
            onChange={(e) => setLocationFilter(e.target.value)}
            aria-label="Filter by location"
          />
          <button type="button" className="btn-ops-secondary" onClick={resetFilters}>
            Reset
          </button>
        </div>

        {loading && <div className="ops-state-box">Loading alerts from KAVACH Alert Centre...</div>}

        {!loading && error && (
          <div className="ops-state-box ops-state-error">Unable to load alerts: {error}</div>
        )}

        {!loading && !error && alerts.length === 0 && (
          <div className="ops-state-box">
            No alerts match the selected filters. Adjust or reset filters to view records.
          </div>
        )}

        {!loading && !error && alerts.length > 0 && (
          <div className="ops-split-grid">
            <div className="ops-list-pane">
              {alerts.map((alert) => {
                const isSelected = selectedAlertId === alert.alert_id;
                return (
                  <button
                    type="button"
                    key={alert.alert_id}
                    className={`ops-list-item ${isSelected ? "selected" : ""}`}
                    onClick={() => handleSelectAlert(alert.alert_id)}
                  >
                    <div className="ops-item-top">
                      <div className="ops-item-badges">
                        <span className="ops-id-tag">{alert.alert_id}</span>
                        <span className="ops-hazard-tag">{alert.hazard_category}</span>
                        {(alert.is_demo || alert.record_classification === "DEMO") && (
                          <span className="demo-chip">DEMO DATA</span>
                        )}
                        {alert.record_classification === "HISTORICAL" && (
                          <span className="demo-chip">HISTORICAL</span>
                        )}
                        {alert.record_classification === "STALE" && (
                          <span className="demo-chip">STALE</span>
                        )}
                      </div>
                      <span className={`sev-pill ${severityClass(alert.severity)}`}>
                        {alert.severity}
                      </span>
                    </div>

                    <strong className="ops-item-title">{alert.title}</strong>
                    <span className="ops-item-meta">Location: {alert.affected_location}</span>

                    <div className="ops-item-bottom">
                      <span className={`ops-status-pill ${alertStatusClass(alert.alert_status)}`}>
                        Alert: {alert.alert_status}
                      </span>
                      <span className="ops-review-pill">
                        Review: {alert.officer_review_status}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>

            <div className="ops-detail-pane">
              {!selectedAlertId && (
                <div className="ops-state-box">
                  Select an alert from the list to inspect full details, view audit history, and perform officer review.
                </div>
              )}

              {selectedAlertId && detailLoading && (
                <div className="ops-state-box">Loading alert details...</div>
              )}

              {selectedAlert && !detailLoading && (
                <div className="ops-detail-content">
                  <div className="ops-detail-header">
                    <div>
                      <div className="ops-item-badges">
                        <span className="ops-id-tag">{selectedAlert.alert_id}</span>
                        <span className="ops-hazard-tag">{selectedAlert.hazard_category}</span>
                        <span className="demo-chip">
                          {selectedAlert.record_classification ||
                            selectedAlert.data_classification ||
                            (selectedAlert.is_demo ? "DEMO DATA" : "LIVE")}
                        </span>
                      </div>
                      <h4>{selectedAlert.title}</h4>
                    </div>
                    <span className={`sev-pill ${severityClass(selectedAlert.severity)}`}>
                      {selectedAlert.severity}
                    </span>
                  </div>

                  {(selectedAlert.record_classification === "HISTORICAL" ||
                    selectedAlert.record_classification === "DEMO" ||
                    selectedAlert.is_demo) && (
                    <div className="ops-disclaimer-box">
                      <strong>
                        {selectedAlert.record_classification === "HISTORICAL"
                          ? "Historical Archival Record:"
                          : "Demonstration Seed Record:"}
                      </strong>{" "}
                      {selectedAlert.record_classification === "HISTORICAL"
                        ? "This record is over 14 days old and preserved for authorized historical inspection only. It is excluded from active operational warnings."
                        : "This is a seeded demonstration record and does not represent a live disaster warning."}
                    </div>
                  )}

                  <div
                    className={`stage-banner ${
                      selectedAlert.operational_response_active ||
                      selectedAlert.officer_review_status === "Approved"
                        ? "stage-approved"
                        : "stage-incoming"
                    }`}
                  >
                    <strong>Stage:</strong> {selectedAlert.record_stage}
                  </div>

                  <p className="ops-description">{selectedAlert.description}</p>

                  <div className="ops-kv-grid">
                    <div>
                      <span>Affected Location</span>
                      <strong>{selectedAlert.affected_location}</strong>
                    </div>
                    <div>
                      <span>Source</span>
                      <strong>{selectedAlert.source}</strong>
                    </div>
                    <div>
                      <span>Alert Status</span>
                      <strong>{selectedAlert.alert_status}</strong>
                    </div>
                    <div>
                      <span>Officer Review Status</span>
                      <strong>{selectedAlert.officer_review_status}</strong>
                    </div>
                    <div>
                      <span>Created At</span>
                      <strong>{selectedAlert.created_at}</strong>
                    </div>
                    <div>
                      <span>Last Reviewed By</span>
                      <strong>
                        {selectedAlert.reviewed_by
                          ? `${selectedAlert.reviewed_by} (${selectedAlert.review_provenance}) @ ${selectedAlert.reviewed_at}`
                          : "Pending officer review"}
                      </strong>
                    </div>
                  </div>

                  {selectedAlert.review_reason && (
                    <div className="ops-reason-box">
                      <span>Latest Decision Reason:</span>
                      <strong>{selectedAlert.review_reason}</strong>
                    </div>
                  )}

                  <div className="ops-workflow-form">
                    <h5>
                      Officer Review Action (Authenticated as {currentUser.full_name} [
                      {currentUser.role}])
                    </h5>
                    <div className="ops-form-submit-row">
                      <input
                        type="text"
                        className="ops-input ops-input-wide"
                        placeholder="Required reason for review / approval / rejection..."
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                      />
                    </div>

                    <div className="ops-action-buttons" style={{ marginTop: "8px" }}>
                      {getAvailableActions(selectedAlert).map((btn) => (
                        <button
                          type="button"
                          key={btn.action}
                          className={btn.style}
                          disabled={reviewSubmitting}
                          onClick={() => handleReviewAction(btn.action)}
                        >
                          {btn.label}
                        </button>
                      ))}
                      <button
                        type="button"
                        className="btn-ops-secondary"
                        disabled={reviewSubmitting}
                        onClick={() => handleConvertToIncident(selectedAlert)}
                      >
                        Convert to Incident
                      </button>
                    </div>

                    {reviewMessage && (
                      <div className="ops-feedback ops-feedback-ok">{reviewMessage}</div>
                    )}
                    {reviewError && (
                      <div className="ops-feedback ops-feedback-err">{reviewError}</div>
                    )}
                  </div>

                  <div className="ops-history-block">
                    <h5>
                      Officer Review Audit History ({selectedAlert.review_history?.length || 0})
                    </h5>
                    {(!selectedAlert.review_history ||
                      selectedAlert.review_history.length === 0) && (
                      <small className="ops-muted">No review actions recorded yet.</small>
                    )}
                    {selectedAlert.review_history?.length > 0 && (
                      <ul className="ops-timeline">
                        {selectedAlert.review_history.map((entry) => (
                          <li key={entry.id}>
                            <div className="ops-timeline-top">
                              <strong>{entry.action}</strong>
                              <span>{entry.acted_at}</span>
                            </div>
                            <div className="ops-timeline-meta">
                              {entry.previous_alert_status} → {entry.new_alert_status} (Review:{" "}
                              {entry.new_review_status}) • Officer: {entry.actor} [
                              {entry.provenance}]
                            </div>
                            <div className="ops-timeline-note">{entry.reason}</div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
