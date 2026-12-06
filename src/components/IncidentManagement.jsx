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
const INCIDENT_STATUSES = [
  "Reported",
  "Verified",
  "Response Initiated",
  "In Progress",
  "Resolved",
  "Closed",
];

const severityClass = (severity) => {
  const s = String(severity || "").toLowerCase();
  if (s === "critical") return "sev-critical";
  if (s === "high") return "sev-high";
  if (s === "moderate") return "sev-moderate";
  return "sev-low";
};

export default function IncidentManagement({
  session,
  currentUser,
  sessionCallbacks,
  formDraft,
  onUpdateFormDraft,
  syncTick = 0,
  geoState = "",
  geoDistrict = "",
}) {
  const canManageLifecycle =
    currentUser.role === "ADMIN" || currentUser.role === "DISASTER_MANAGEMENT_OFFICER";
  const canCreateIncident =
    canManageLifecycle || currentUser.role === "FIELD_RESPONDER";

  const [incidents, setIncidents] = useState([]);
  const [allowedTransitions, setAllowedTransitions] = useState({});
  const [assignees, setAssignees] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const [searchQuery, setSearchQuery] = useState("");
  const [locationFilter, setLocationFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [hazardFilter, setHazardFilter] = useState("");

  const [description, setDescription] = useState("");
  const [assignedDepartment, setAssignedDepartment] = useState("");
  const [creating, setCreating] = useState(false);
  const [createFeedback, setCreateFeedback] = useState("");
  const [createError, setCreateError] = useState("");

  const [selectedIncidentId, setSelectedIncidentId] = useState(null);
  const [selectedIncident, setSelectedIncident] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [nextStatus, setNextStatus] = useState("");
  const [statusNote, setStatusNote] = useState("");
  const [updatingStatus, setUpdatingStatus] = useState(false);
  const [statusFeedback, setStatusFeedback] = useState("");
  const [statusError, setStatusError] = useState("");

  const [assignDept, setAssignDept] = useState("");
  const [assignUserId, setAssignUserId] = useState("");
  const [assignNote, setAssignNote] = useState("");

  const [updateType, setUpdateType] = useState(
    currentUser.role === "DEPARTMENT_OFFICER" ? "DEPARTMENT_UPDATE" : "FIELD_REPORT"
  );
  const [progressNote, setProgressNote] = useState("");

  const buildIncidentsQuery = useCallback(() => {
    const params = new URLSearchParams();
    if (hazardFilter) params.set("hazard", hazardFilter);
    if (statusFilter) params.set("status", statusFilter);
    if (geoState) params.set("state", geoState);
    if (geoDistrict) params.set("district", geoDistrict);
    if (locationFilter.trim()) params.set("location", locationFilter.trim());
    if (searchQuery.trim()) params.set("q", searchQuery.trim());
    const qs = params.toString();
    return `/api/incidents${qs ? `?${qs}` : ""}`;
  }, [hazardFilter, statusFilter, geoState, geoDistrict, locationFilter, searchQuery]);

  useEffect(() => {
    let cancelled = false;
    authorizedFetch(buildIncidentsQuery(), {}, session, sessionCallbacks)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          setIncidents(data.incidents || []);
          setAllowedTransitions(data.metadata?.allowed_transitions || {});
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Failed to load incidents.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [buildIncidentsQuery, refreshTick, syncTick, session, sessionCallbacks]);

  useEffect(() => {
    if (!canManageLifecycle) return undefined;
    let cancelled = false;
    authorizedFetch("/api/users/assignees", {}, session, sessionCallbacks)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) return [];
        return data.assignees || [];
      })
      .then((list) => {
        if (!cancelled) {
          setAssignees(list);
        }
      })
      .catch(() => {
        // Optional lookup; manual user ID entry remains available
      });
    return () => {
      cancelled = true;
    };
  }, [canManageLifecycle, session, sessionCallbacks]);

  const handleSelectIncident = (incidentId) => {
    setSelectedIncidentId(incidentId);
    setStatusFeedback("");
    setStatusError("");
    setDetailLoading(true);
    authorizedFetch(
      `/api/incidents/${encodeURIComponent(incidentId)}`,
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
        setSelectedIncident(data.incident);
        setAssignDept(data.incident.assigned_department || "");
        setAssignUserId(data.incident.assigned_user_id || "");
        const nextOpts = data.allowed_next_statuses || [];
        setNextStatus(nextOpts[0] || "");
        setDetailLoading(false);
      })
      .catch((err) => {
        setStatusError(err?.message || "Failed to load incident details.");
        setDetailLoading(false);
      });
  };

  const handleCreateIncident = async (e) => {
    e.preventDefault();
    setCreating(true);
    setCreateFeedback("");
    setCreateError("");
    try {
      const payload = {
        hazard_category: formDraft.hazardCategory,
        severity: formDraft.severity,
        title: formDraft.title,
        location: formDraft.location,
        description,
      };
      if (geoState) payload.state = geoState;
      if (geoDistrict) payload.district = geoDistrict;
      if (canManageLifecycle && formDraft.linkedAlertId.trim()) {
        payload.linked_alert_id = formDraft.linkedAlertId.trim();
      }
      if (canManageLifecycle && assignedDepartment.trim()) {
        payload.assigned_department = assignedDepartment.trim();
      }

      const resp = await authorizedFetch(
        "/api/incidents",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        },
        session,
        sessionCallbacks
      );
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      onUpdateFormDraft({
        hazardCategory: "Heatwave",
        severity: "Moderate",
        title: "",
        location: "",
        linkedAlertId: "",
      });
      setDescription("");
      setAssignedDepartment("");
      setCreateFeedback(`Incident ${data.incident.incident_id} registered.`);
      setRefreshTick((t) => t + 1);
      handleSelectIncident(data.incident.incident_id);
    } catch (err) {
      setCreateError(err?.message || "Failed to register incident.");
    } finally {
      setCreating(false);
    }
  };

  const handleUpdateStatus = async (e) => {
    e.preventDefault();
    if (!selectedIncident || !nextStatus) return;
    setUpdatingStatus(true);
    setStatusFeedback("");
    setStatusError("");
    try {
      const resp = await authorizedFetch(
        `/api/incidents/${encodeURIComponent(selectedIncident.incident_id)}/status`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            status: nextStatus,
            note: statusNote,
          }),
        },
        session,
        sessionCallbacks
      );
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setSelectedIncident(data.incident);
      const nextOpts = data.allowed_next_statuses || [];
      setNextStatus(nextOpts[0] || "");
      setStatusNote("");
      setStatusFeedback(
        `Status updated to '${data.incident.status}' for ${data.incident.incident_id}.`
      );
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setStatusError(err?.message || "Failed to update incident status.");
    } finally {
      setUpdatingStatus(false);
    }
  };

  const handleAssignIncident = async (e) => {
    e.preventDefault();
    if (!selectedIncident) return;
    setStatusFeedback("");
    setStatusError("");
    try {
      const resp = await authorizedFetch(
        `/api/incidents/${encodeURIComponent(selectedIncident.incident_id)}/assign`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            assigned_department: assignDept.trim() || null,
            assigned_user_id: assignUserId.trim() || null,
            note: assignNote,
          }),
        },
        session,
        sessionCallbacks
      );
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setSelectedIncident(data.incident);
      setAssignNote("");
      setStatusFeedback(`Assignment updated for ${data.incident.incident_id}.`);
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setStatusError(err?.message || "Failed to assign incident.");
    }
  };

  const handleProgressUpdate = async (e) => {
    e.preventDefault();
    if (!selectedIncident) return;
    setStatusFeedback("");
    setStatusError("");
    try {
      const resp = await authorizedFetch(
        `/api/incidents/${encodeURIComponent(selectedIncident.incident_id)}/updates`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            update_type: updateType,
            note: progressNote,
          }),
        },
        session,
        sessionCallbacks
      );
      const data = await resp.json();
      if (!resp.ok || !data?.success) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      setSelectedIncident(data.incident);
      setProgressNote("");
      setStatusFeedback(`Progress update recorded (${updateType}).`);
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setStatusError(err?.message || "Failed to submit update.");
    }
  };

  const resetFilters = () => {
    setSearchQuery("");
    setLocationFilter("");
    setHazardFilter("");
    setStatusFilter("");
  };

  const availableNextStatuses = selectedIncident
    ? allowedTransitions[selectedIncident.status] || []
    : [];

  return (
    <section id="incidents" className="dashboard-section">
      <div className="section-divider">
        <span>03</span>
        <strong>INCIDENT MANAGEMENT</strong>
      </div>

      <div className="card ops-card">
        <div className="card-header-with-badge">
          <div>
            <h3>FIELD INCIDENT REGISTRATION &amp; RESPONSE TRACKING</h3>
            <span className="card-subheading">
              Role-scoped operational incident ledger • Authenticated actor: {currentUser.full_name} (
              {currentUser.role})
            </span>
          </div>
          <span className="command-badge">INCIDENT WORKFLOW</span>
        </div>

        {canCreateIncident && (
          <form className="ops-create-form" onSubmit={handleCreateIncident}>
            <h5>
              {canManageLifecycle ? "Register New Incident" : "Submit Field Incident Report"}
            </h5>
            <div className="ops-form-grid">
              <select
                className="ops-select"
                value={formDraft.hazardCategory}
                onChange={(e) =>
                  onUpdateFormDraft({ ...formDraft, hazardCategory: e.target.value })
                }
                aria-label="Incident hazard category"
              >
                {HAZARDS.map((h) => (
                  <option key={h} value={h}>
                    {h}
                  </option>
                ))}
              </select>
              <select
                className="ops-select"
                value={formDraft.severity}
                onChange={(e) => onUpdateFormDraft({ ...formDraft, severity: e.target.value })}
                aria-label="Incident severity"
              >
                {SEVERITIES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
              <input
                type="text"
                className="ops-input"
                placeholder="Incident title (min 3 chars)"
                aria-label="Incident title"
                value={formDraft.title}
                onChange={(e) => onUpdateFormDraft({ ...formDraft, title: e.target.value })}
                required
              />
              <input
                type="text"
                className="ops-input"
                placeholder="Affected location"
                aria-label="Incident location"
                value={formDraft.location}
                onChange={(e) => onUpdateFormDraft({ ...formDraft, location: e.target.value })}
                required
              />
              {canManageLifecycle && (
                <>
                  <input
                    type="text"
                    className="ops-input"
                    placeholder="Linked Alert ID (optional)"
                    aria-label="Linked Alert ID"
                    value={formDraft.linkedAlertId}
                    onChange={(e) =>
                      onUpdateFormDraft({ ...formDraft, linkedAlertId: e.target.value })
                    }
                  />
                  <input
                    type="text"
                    className="ops-input"
                    placeholder="Assign department (optional)"
                    aria-label="Assign department"
                    value={assignedDepartment}
                    onChange={(e) => setAssignedDepartment(e.target.value)}
                  />
                </>
              )}
            </div>
            <div className="ops-form-submit-row">
              <input
                type="text"
                className="ops-input ops-input-wide"
                placeholder="Operational description (min 5 chars)"
                aria-label="Incident description"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                required
              />
              <button type="submit" className="btn-ops-primary" disabled={creating}>
                {creating ? "Saving..." : "Register Incident"}
              </button>
            </div>
            {createFeedback && <div className="ops-feedback ops-feedback-ok">{createFeedback}</div>}
            {createError && <div className="ops-feedback ops-feedback-err">{createError}</div>}
          </form>
        )}

        <div className="ops-filter-bar">
          <input
            type="text"
            className="ops-input"
            placeholder="Search ID, title, or description..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            aria-label="Search incidents"
          />
          <select
            className="ops-select"
            value={hazardFilter}
            onChange={(e) => setHazardFilter(e.target.value)}
            aria-label="Filter incidents by hazard"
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
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            aria-label="Filter incidents by status"
          >
            <option value="">All Statuses</option>
            {INCIDENT_STATUSES.map((st) => (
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
            aria-label="Filter incidents by location"
          />
          <button type="button" className="btn-ops-secondary" onClick={resetFilters}>
            Reset
          </button>
        </div>

        {loading && <div className="ops-state-box">Loading incidents...</div>}

        {!loading && error && (
          <div className="ops-state-box ops-state-error">Unable to load incidents: {error}</div>
        )}

        {!loading && !error && incidents.length === 0 && (
          <div className="ops-state-box">
            No incidents visible for your role and current filters.
          </div>
        )}

        {!loading && !error && incidents.length > 0 && (
          <div className="ops-split-grid">
            <div className="ops-list-pane">
              {incidents.map((inc) => {
                const isSelected = selectedIncidentId === inc.incident_id;
                return (
                  <button
                    type="button"
                    key={inc.incident_id}
                    className={`ops-list-item ${isSelected ? "selected" : ""}`}
                    onClick={() => handleSelectIncident(inc.incident_id)}
                  >
                    <div className="ops-item-top">
                      <div className="ops-item-badges">
                        <span className="ops-id-tag">{inc.incident_id}</span>
                        <span className="ops-hazard-tag">{inc.hazard_category}</span>
                      </div>
                      <span className={`sev-pill ${severityClass(inc.severity)}`}>
                        {inc.severity}
                      </span>
                    </div>
                    <strong className="ops-item-title">{inc.title}</strong>
                    <span className="ops-item-meta">Location: {inc.location}</span>
                    <div className="ops-item-bottom">
                      <span className="ops-status-pill">Status: {inc.status}</span>
                      <span className="ops-review-pill">
                        {inc.assigned_department ? `Dept: ${inc.assigned_department}` : `By: ${inc.reported_by}`}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>

            <div className="ops-detail-pane">
              {!selectedIncidentId && (
                <div className="ops-state-box">
                  Select an incident to inspect details, view history, and submit permitted updates.
                </div>
              )}

              {selectedIncidentId && detailLoading && (
                <div className="ops-state-box">Loading incident details...</div>
              )}

              {selectedIncident && !detailLoading && (
                <div className="ops-detail-content">
                  <div className="ops-detail-header">
                    <div>
                      <div className="ops-item-badges">
                        <span className="ops-id-tag">{selectedIncident.incident_id}</span>
                        <span className="ops-hazard-tag">{selectedIncident.hazard_category}</span>
                      </div>
                      <h4>{selectedIncident.title}</h4>
                    </div>
                    <span className={`sev-pill ${severityClass(selectedIncident.severity)}`}>
                      {selectedIncident.severity}
                    </span>
                  </div>

                  <p className="ops-description">{selectedIncident.description}</p>

                  <div className="ops-kv-grid">
                    <div>
                      <span>Location</span>
                      <strong>{selectedIncident.location}</strong>
                    </div>
                    <div>
                      <span>Current Status</span>
                      <strong>{selectedIncident.status}</strong>
                    </div>
                    <div>
                      <span>Reported By</span>
                      <strong>
                        {selectedIncident.reported_by} ({selectedIncident.provenance})
                      </strong>
                    </div>
                    <div>
                      <span>Assigned Dept / Responder</span>
                      <strong>
                        {selectedIncident.assigned_department || "Unassigned"} /{" "}
                        {selectedIncident.assigned_user_id || "Unassigned"}
                      </strong>
                    </div>
                    <div>
                      <span>Linked Alert</span>
                      <strong>{selectedIncident.linked_alert_id || "None"}</strong>
                    </div>
                    <div>
                      <span>Updated At</span>
                      <strong>{selectedIncident.updated_at}</strong>
                    </div>
                  </div>

                  {canManageLifecycle && (
                    <>
                      <form className="ops-workflow-form" onSubmit={handleUpdateStatus}>
                        <h5>Update Incident Lifecycle Status</h5>
                        {availableNextStatuses.length === 0 ? (
                          <small className="ops-muted">
                            Incident is Closed; no further status transitions allowed.
                          </small>
                        ) : (
                          <>
                            <div className="ops-form-row">
                              <select
                                className="ops-select"
                                value={nextStatus}
                                onChange={(e) => setNextStatus(e.target.value)}
                                aria-label="Next incident status"
                              >
                                {availableNextStatuses.map((st) => (
                                  <option key={st} value={st}>
                                    {st}
                                  </option>
                                ))}
                              </select>
                              <input
                                type="text"
                                className="ops-input"
                                placeholder="Status update note (min 3 chars)"
                                aria-label="Status update note"
                                value={statusNote}
                                onChange={(e) => setStatusNote(e.target.value)}
                                required
                              />
                            </div>
                            <button
                              type="submit"
                              className="btn-ops-primary"
                              disabled={updatingStatus}
                            >
                              {updatingStatus ? "Updating..." : "Update Status"}
                            </button>
                          </>
                        )}
                      </form>

                      <form className="ops-workflow-form" onSubmit={handleAssignIncident}>
                        <h5>Assign Department / Responder</h5>
                        <div className="ops-form-row">
                          <input
                            type="text"
                            className="ops-input"
                            placeholder="Department (e.g. Health, Power)"
                            aria-label="Assigned department"
                            value={assignDept}
                            onChange={(e) => setAssignDept(e.target.value)}
                          />
                          {assignees.length > 0 ? (
                            <select
                              className="ops-select"
                              value={assignUserId}
                              onChange={(e) => setAssignUserId(e.target.value)}
                              aria-label="Assigned responder or officer"
                            >
                              <option value="">Unassigned (or select active user)</option>
                              {assignees.map((u) => (
                                <option key={u.user_id} value={u.user_id}>
                                  {u.full_name} ({u.role}
                                  {u.department ? ` - ${u.department}` : ""})
                                </option>
                              ))}
                            </select>
                          ) : (
                            <input
                              type="text"
                              className="ops-input"
                              placeholder="Assignee User ID (e.g. USR-...)"
                              aria-label="Assignee User ID"
                              value={assignUserId}
                              onChange={(e) => setAssignUserId(e.target.value)}
                            />
                          )}
                        </div>
                        <div className="ops-form-submit-row">
                          <input
                            type="text"
                            className="ops-input ops-input-wide"
                            placeholder="Assignment note (min 3 chars)"
                            aria-label="Assignment note"
                            value={assignNote}
                            onChange={(e) => setAssignNote(e.target.value)}
                            required
                          />
                          <button type="submit" className="btn-ops-secondary">
                            Save Assignment
                          </button>
                        </div>
                      </form>
                    </>
                  )}

                  {selectedIncident.status !== "Closed" && (
                    <form className="ops-workflow-form" onSubmit={handleProgressUpdate}>
                      <h5>
                        {currentUser.role === "DEPARTMENT_OFFICER"
                          ? "Submit Departmental Progress Update"
                          : "Submit Field Report / Evidence"}
                      </h5>
                      <div className="ops-form-submit-row">
                        <select
                          className="ops-select"
                          style={{ maxWidth: "200px" }}
                          value={updateType}
                          onChange={(e) => setUpdateType(e.target.value)}
                          aria-label="Update type"
                        >
                          {currentUser.role === "DEPARTMENT_OFFICER" ? (
                            <option value="DEPARTMENT_UPDATE">DEPARTMENT_UPDATE</option>
                          ) : currentUser.role === "FIELD_RESPONDER" ? (
                            <>
                              <option value="FIELD_REPORT">FIELD_REPORT</option>
                              <option value="EVIDENCE">EVIDENCE</option>
                            </>
                          ) : (
                            <>
                              <option value="DEPARTMENT_UPDATE">DEPARTMENT_UPDATE</option>
                              <option value="FIELD_REPORT">FIELD_REPORT</option>
                              <option value="EVIDENCE">EVIDENCE</option>
                            </>
                          )}
                        </select>
                        <input
                          type="text"
                          className="ops-input ops-input-wide"
                          placeholder="Observation, evidence note, or task progress (min 3 chars)"
                          aria-label="Progress update note"
                          value={progressNote}
                          onChange={(e) => setProgressNote(e.target.value)}
                          required
                        />
                        <button type="submit" className="btn-ops-secondary">
                          Submit Update
                        </button>
                      </div>
                    </form>
                  )}

                  {statusFeedback && (
                    <div className="ops-feedback ops-feedback-ok">{statusFeedback}</div>
                  )}
                  {statusError && (
                    <div className="ops-feedback ops-feedback-err">{statusError}</div>
                  )}

                  <div className="ops-history-block" style={{ marginTop: "12px" }}>
                    <h5>Incident History ({selectedIncident.history?.length || 0})</h5>
                    {selectedIncident.history?.length > 0 && (
                      <ul className="ops-timeline">
                        {selectedIncident.history.map((h) => (
                          <li key={h.id}>
                            <div className="ops-timeline-top">
                              <strong>
                                {h.previous_status && h.previous_status !== h.new_status
                                  ? `${h.previous_status} → ${h.new_status}`
                                  : `${h.action} (${h.update_type})`}
                              </strong>
                              <span>{h.changed_at}</span>
                            </div>
                            <div className="ops-timeline-meta">
                              Actor: {h.actor} [{h.provenance}]
                            </div>
                            <div className="ops-timeline-note">{h.note}</div>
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
