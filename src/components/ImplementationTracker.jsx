import { useCallback, useEffect, useState } from "react";
import { authorizedJson } from "../authClient";
import { formatIstTimestamp } from "../utils/formatTime";

const STATUS_BADGE_MAP = {
  "Not Started": "status-pending",
  "In Progress": "status-progress",
  Completed: "status-complete",
  "Pending Verification": "status-review",
  Verified: "status-verified",
  Delayed: "status-delayed",
};

const VERIFICATION_BADGE_STYLE = {
  "Administrator Recorded": "vbadge-admin",
  "Evidence Submitted": "vbadge-evidence",
  "Officer Verified": "vbadge-officer",
  "Official Source Confirmed": "vbadge-official",
};

function ImplementationCreateForm({
  hazardType,
  prefillRec,
  allowedStatuses,
  departments,
  priorities,
  session,
  sessionCallbacks,
  onClearPrefill,
  onCreated,
  onError,
  geoState = "",
  geoDistrict = "",
}) {
  const [actionTitle, setActionTitle] = useState(prefillRec?.title || "");
  const [purpose, setPurpose] = useState(prefillRec?.purpose || "");
  const [recommendedCode, setRecommendedCode] = useState(prefillRec?.code || "");
  const [department, setDepartment] = useState(
    prefillRec?.department || "District Collectorate / Revenue"
  );
  const [stateName, setStateName] = useState(geoState || "");
  const [districtName, setDistrictName] = useState(geoDistrict || "");
  const [priority, setPriority] = useState(prefillRec?.priority || "High");
  const [dueDate, setDueDate] = useState("");
  const [implStatus, setImplStatus] = useState("Not Started");
  const [evidence, setEvidence] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const handleCreate = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    onError("");
    try {
      const data = await authorizedJson(
        "/api/authority-actions",
        {
          method: "POST",
          body: JSON.stringify({
            hazard_type: hazardType,
            recommended_action_code: recommendedCode || null,
            action_title: actionTitle,
            purpose,
            responsible_department: department,
            state: stateName || null,
            district: districtName || null,
            priority,
            due_date: dueDate || null,
            implementation_status: implStatus,
            supporting_evidence: evidence || null,
          }),
        },
        session,
        sessionCallbacks
      );
      setActionTitle("");
      setPurpose("");
      setRecommendedCode("");
      setStateName("");
      setDistrictName("");
      setDueDate("");
      setImplStatus("Not Started");
      setEvidence("");
      if (onClearPrefill) onClearPrefill();
      onCreated(data.action);
    } catch (err) {
      onError(err?.message || "Failed to log authority action.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form className="tracker-create-form" onSubmit={handleCreate}>
      <div className="tracker-create-header">
        <h4>Log New Authority Implementation Record ({hazardType})</h4>
        {prefillRec && (
          <button
            type="button"
            className="btn-ops-secondary btn-sm"
            onClick={() => {
              setActionTitle("");
              setPurpose("");
              setRecommendedCode("");
              if (onClearPrefill) onClearPrefill();
            }}
          >
            Clear Recommended Prefill
          </button>
        )}
      </div>
      <div className="ops-form-grid">
        <label className="span-2">
          <span>Action Title *</span>
          <input
            type="text"
            className="ops-input"
            value={actionTitle}
            onChange={(e) => setActionTitle(e.target.value)}
            placeholder="e.g. Deploy 12 mobile ORS & cooling stations at block markets"
            required
          />
        </label>
        <label className="span-2">
          <span>Operational Purpose *</span>
          <input
            type="text"
            className="ops-input"
            value={purpose}
            onChange={(e) => setPurpose(e.target.value)}
            placeholder="Specify risk-reduction objective and target sector..."
            required
          />
        </label>
        <label>
          <span>Responsible Department *</span>
          <select
            className="ops-select"
            value={department}
            onChange={(e) => setDepartment(e.target.value)}
          >
            {(departments.length > 0
              ? departments
              : [
                  "District Collectorate / Revenue",
                  "Health & Medical Services",
                  "SDRF / Civil Defence",
                  "Fire & Emergency Services",
                  "Municipal / Urban Local Body",
                  "Public Works Department (PWD)",
                  "Irrigation / Water Resources",
                  "Forest & Wildlife Department",
                  "Agriculture & Rural Development",
                ]
            ).map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Priority</span>
          <select
            className="ops-select"
            value={priority}
            onChange={(e) => setPriority(e.target.value)}
          >
            {priorities.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>State (Optional)</span>
          <input
            type="text"
            className="ops-input"
            value={stateName}
            onChange={(e) => setStateName(e.target.value)}
            placeholder="e.g. Telangana, Odisha"
          />
        </label>
        <label>
          <span>District (Optional)</span>
          <input
            type="text"
            className="ops-input"
            value={districtName}
            onChange={(e) => setDistrictName(e.target.value)}
            placeholder="e.g. Khordha"
          />
        </label>
        <label>
          <span>Initial Status</span>
          <select
            className="ops-select"
            value={implStatus}
            onChange={(e) => setImplStatus(e.target.value)}
          >
            {allowedStatuses
              .filter((st) => st !== "Verified")
              .map((st) => (
                <option key={st} value={st}>
                  {st}
                </option>
              ))}
          </select>
        </label>
        <label>
          <span>Due Date (Optional)</span>
          <input
            type="date"
            className="ops-input"
            value={dueDate}
            onChange={(e) => setDueDate(e.target.value)}
          />
        </label>
        <label className="span-2">
          <span>Supporting Evidence / Order Reference (Optional)</span>
          <input
            type="text"
            className="ops-input"
            value={evidence}
            onChange={(e) => setEvidence(e.target.value)}
            placeholder="Memo / circular ID or field proof reference"
          />
        </label>
      </div>
      <div className="tracker-form-actions">
        <button type="submit" className="btn-ops-primary" disabled={submitting}>
          {submitting ? "Saving..." : "Log Authority Action"}
        </button>
      </div>
    </form>
  );
}

export default function ImplementationTracker({
  hazardType,
  session,
  currentUser,
  sessionCallbacks,
  prefillRec = null,
  onClearPrefill,
  syncTick = 0,
  geoState = "",
  geoDistrict = "",
}) {
  const role = currentUser?.role || "FIELD_RESPONDER";
  const canCreate = role === "ADMIN" || role === "DISASTER_MANAGEMENT_OFFICER";
  const canVerify = canCreate;
  const isDeptOfficer = role === "DEPARTMENT_OFFICER";

  const [actions, setActions] = useState([]);
  const [allowedStatuses, setAllowedStatuses] = useState([
    "Not Started",
    "In Progress",
    "Completed",
    "Pending Verification",
    "Verified",
    "Delayed",
  ]);
  const [departments, setDepartments] = useState([]);
  const [priorities, setPriorities] = useState(["Low", "Moderate", "High", "Critical"]);

  const [statusFilter, setStatusFilter] = useState("");
  const [deptFilter, setDeptFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);
  const [updating, setUpdating] = useState(false);

  const [selectedAction, setSelectedAction] = useState(null);
  const [historyRows, setHistoryRows] = useState([]);
  const [editStatus, setEditStatus] = useState("");
  const [editBadge, setEditBadge] = useState("");
  const [editRemarks, setEditRemarks] = useState("");
  const [editEvidence, setEditEvidence] = useState("");

  const loadActions = useCallback(() => {
    if (!session?.accessToken) return;
    const params = new URLSearchParams({ hazard_type: hazardType });
    if (statusFilter) params.set("status", statusFilter);
    if (deptFilter) params.set("department", deptFilter);
    if (geoState) params.set("state", geoState);
    if (geoDistrict) params.set("district", geoDistrict);

    authorizedJson(
      `/api/authority-actions?${params.toString()}`,
      { method: "GET" },
      session,
      sessionCallbacks
    )
      .then((data) => {
        setActions(Array.isArray(data?.actions) ? data.actions : []);
        if (Array.isArray(data?.allowed_statuses)) setAllowedStatuses(data.allowed_statuses);
        if (Array.isArray(data?.departments) && data.departments.length > 0) {
          setDepartments(data.departments);
        }
        if (Array.isArray(data?.priorities)) setPriorities(data.priorities);
        setError("");
        setLoading(false);
      })
      .catch((err) => {
        setError(err?.message || "Unable to load authority action implementation records.");
        setLoading(false);
      });
  }, [session, sessionCallbacks, hazardType, statusFilter, deptFilter, geoState, geoDistrict]);

  useEffect(() => {
    loadActions();
  }, [loadActions, refreshTick, syncTick]);

  const loadHistory = (action) => {
    setSelectedAction(action);
    setEditStatus(action.implementation_status);
    setEditBadge(action.verification_badge);
    setEditRemarks(action.progress_remarks || "");
    setEditEvidence(action.supporting_evidence || "");

    authorizedJson(
      `/api/authority-actions/${encodeURIComponent(action.action_id)}/history`,
      { method: "GET" },
      session,
      sessionCallbacks
    )
      .then((data) => {
        setHistoryRows(Array.isArray(data?.history) ? data.history : []);
      })
      .catch(() => setHistoryRows([]));
  };

  const handleUpdate = async (e) => {
    e.preventDefault();
    if (!selectedAction) return;
    setUpdating(true);
    setFeedback("");
    setError("");
    try {
      const payload = {
        implementation_status: editStatus,
        progress_remarks: editRemarks,
        supporting_evidence: editEvidence,
      };
      if (canVerify && editBadge) {
        payload.verification_badge = editBadge;
      }
      const data = await authorizedJson(
        `/api/authority-actions/${encodeURIComponent(selectedAction.action_id)}`,
        {
          method: "PATCH",
          body: JSON.stringify(payload),
        },
        session,
        sessionCallbacks
      );
      setFeedback(
        `Updated '${data.action.action_id}' -> ${data.action.implementation_status} (${data.action.verification_badge}).`
      );
      setRefreshTick((t) => t + 1);
      loadHistory(data.action);
    } catch (err) {
      setError(err?.message || "Failed to update authority action.");
    } finally {
      setUpdating(false);
    }
  };

  const canModifyRow = (row) => {
    if (canVerify) return true;
    if (isDeptOfficer) {
      return (
        String(currentUser?.department || "").trim().toLowerCase() ===
        String(row.responsible_department || "").trim().toLowerCase()
      );
    }
    return false;
  };

  const summary = {
    total: actions.length,
    completed: actions.filter((a) => a.implementation_status === "Completed").length,
    verified: actions.filter((a) => a.implementation_status === "Verified").length,
    delayed: actions.filter((a) => a.implementation_status === "Delayed").length,
  };

  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Authority Implementation Tracker (Audited Records)</h3>
          <p className="ops-subtitle">
            Tracks actual implementation actions recorded inside KAVACH. Completing a record sets{" "}
            <strong>Administrator Recorded</strong> or <strong>Evidence Submitted</strong> — external
            official confirmation requires verifiable bulletin/order evidence.
          </p>
        </div>
        <div className="tracker-mini-stats">
          <span>Total: <strong>{summary.total}</strong></span>
          <span>Completed: <strong>{summary.completed}</strong></span>
          <span>Verified: <strong>{summary.verified}</strong></span>
          <span>Delayed: <strong>{summary.delayed}</strong></span>
        </div>
      </div>

      {feedback && <div className="ops-feedback ops-feedback-ok">{feedback}</div>}
      {error && <div className="ops-feedback ops-feedback-err">{error}</div>}

      <div className="tracker-filter-bar">
        <select
          className="ops-select"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          <option value="">All Implementation Statuses</option>
          {allowedStatuses.map((s) => (
            <option key={s} value={s}>{s}</option>
          ))}
        </select>

        <input
          type="text"
          className="ops-input"
          placeholder="Filter by responsible department..."
          value={deptFilter}
          onChange={(e) => setDeptFilter(e.target.value)}
        />
      </div>

      {loading ? (
        <div className="ops-state-box">Loading authority implementation tracker...</div>
      ) : actions.length === 0 ? (
        <div className="ops-state-box">
          No implementation actions logged yet for <strong>{hazardType}</strong>.
        </div>
      ) : (
        <div className="ops-table-wrap">
          <table className="ops-table">
            <thead>
              <tr>
                <th>Action ID &amp; Title</th>
                <th>Jurisdiction &amp; Lead Dept</th>
                <th>Status</th>
                <th>Verification Indicator</th>
                <th>Due / Modified</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {actions.map((row) => (
                <tr key={row.action_id}>
                  <td>
                    <div className="table-primary-text">{row.action_title}</div>
                    <div className="table-sub-text">
                      {row.action_id}
                      {row.recommended_action_code ? ` • ${row.recommended_action_code}` : ""}
                      {" • "}Priority: {row.priority}
                    </div>
                  </td>
                  <td>
                    <div>{row.responsible_department}</div>
                    <div className="table-sub-text">
                      {[row.district, row.state].filter(Boolean).join(", ") || "All-India / Unspecified"}
                    </div>
                  </td>
                  <td>
                    <span className={`tracker-status-pill ${STATUS_BADGE_MAP[row.implementation_status] || ""}`}>
                      {row.implementation_status}
                    </span>
                  </td>
                  <td>
                    <span className={`vbadge-pill ${VERIFICATION_BADGE_STYLE[row.verification_badge] || ""}`}>
                      {row.verification_badge}
                    </span>
                  </td>
                  <td>
                    <div>{row.due_date || "No due date"}</div>
                    <div className="table-sub-text">
                      {row.last_modified_by_label} • {formatIstTimestamp(row.updated_at)}
                    </div>
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn-ops-secondary btn-sm"
                      onClick={() => loadHistory(row)}
                    >
                      {canModifyRow(row) ? "Inspect / Update" : "Inspect Audit"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {selectedAction && (
        <div className="tracker-detail-drawer">
          <div className="tracker-drawer-header">
            <div>
              <h4>
                {selectedAction.action_id}: {selectedAction.action_title}
              </h4>
              <p className="ops-subtitle">{selectedAction.purpose}</p>
            </div>
            <button
              type="button"
              className="btn-ops-secondary btn-sm"
              onClick={() => setSelectedAction(null)}
            >
              Close
            </button>
          </div>

          {canModifyRow(selectedAction) ? (
            <form className="tracker-update-form" onSubmit={handleUpdate}>
              <div className="ops-form-grid">
                <label>
                  <span>Implementation Status</span>
                  <select
                    className="ops-select"
                    value={editStatus}
                    onChange={(e) => setEditStatus(e.target.value)}
                  >
                    {allowedStatuses
                      .filter((st) => canVerify || st !== "Verified")
                      .map((st) => (
                        <option key={st} value={st}>{st}</option>
                      ))}
                  </select>
                </label>

                {canVerify && (
                  <label>
                    <span>Verification Indicator</span>
                    <select
                      className="ops-select"
                      value={editBadge}
                      onChange={(e) => setEditBadge(e.target.value)}
                    >
                      <option value="Administrator Recorded">Administrator Recorded</option>
                      <option value="Evidence Submitted">Evidence Submitted</option>
                      <option value="Officer Verified">Officer Verified</option>
                      <option value="Official Source Confirmed">Official Source Confirmed</option>
                    </select>
                  </label>
                )}

                <label className="span-2">
                  <span>Progress Remarks</span>
                  <input
                    type="text"
                    className="ops-input"
                    value={editRemarks}
                    onChange={(e) => setEditRemarks(e.target.value)}
                    placeholder="Record operational steps completed or blockers..."
                  />
                </label>

                <label className="span-2">
                  <span>Supporting Evidence / Official Order Reference</span>
                  <input
                    type="text"
                    className="ops-input"
                    value={editEvidence}
                    onChange={(e) => setEditEvidence(e.target.value)}
                    placeholder="e.g. Memo #Revenue/HW/2026-14, field photo log ID, or official URL"
                  />
                </label>
              </div>
              <div className="tracker-form-actions">
                <button type="submit" className="btn-ops-primary" disabled={updating}>
                  {updating ? "Saving Update..." : "Save Implementation Update"}
                </button>
              </div>
            </form>
          ) : (
            <div className="ops-disclaimer-box">
              Read-only view for your role ({role.replace(/_/g, " ")}). Modifications require an authorized officer for{" "}
              <strong>{selectedAction.responsible_department}</strong> or Administrator / DMO.
            </div>
          )}

          <div className="tracker-history-box">
            <h5>Append-Only Implementation Audit Trail ({historyRows.length})</h5>
            {historyRows.length === 0 ? (
              <p className="table-sub-text">No history events recorded.</p>
            ) : (
              <ul className="tracker-history-list">
                {historyRows.map((h) => (
                  <li key={h.id}>
                    <strong>{h.event_action}</strong>:{" "}
                    {h.previous_status ? `${h.previous_status} → ` : ""}
                    {h.new_status} [{h.verification_badge}] • {h.actor_label} •{" "}
                    {formatIstTimestamp(h.changed_at)}
                    {h.remarks ? ` — "${h.remarks}"` : ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}

      {canCreate && (
        <ImplementationCreateForm
          key={`${prefillRec?.code || "blank"}-${geoState}-${geoDistrict}`}
          hazardType={hazardType}
          prefillRec={prefillRec}
          allowedStatuses={allowedStatuses}
          departments={departments}
          priorities={priorities}
          session={session}
          sessionCallbacks={sessionCallbacks}
          onClearPrefill={onClearPrefill}
          geoState={geoState}
          geoDistrict={geoDistrict}
          onError={setError}
          onCreated={(action) => {
            setFeedback(`Action '${action.action_id}' logged (${action.verification_badge}).`);
            setRefreshTick((t) => t + 1);
          }}
        />
      )}
    </div>
  );
}
