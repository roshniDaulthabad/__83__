import { useCallback, useEffect, useState } from "react";
import { authorizedFetch } from "../authClient";

export default function DepartmentTasksPanel({
  session,
  currentUser,
  sessionCallbacks,
  geoState = "",
  geoDistrict = "",
}) {
  const canCreate =
    currentUser.role === "ADMIN" || currentUser.role === "DISASTER_MANAGEMENT_OFFICER";

  const [tasks, setTasks] = useState([]);
  const [departments, setDepartments] = useState([]);
  const [taskStatuses, setTaskStatuses] = useState([]);
  const [allowedTransitions, setAllowedTransitions] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const [deptFilter, setDeptFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [selectedTask, setSelectedTask] = useState(null);
  const [history, setHistory] = useState([]);

  const [statusNote, setStatusNote] = useState("");
  const [nextStatus, setNextStatus] = useState("");
  const [feedback, setFeedback] = useState("");
  const [actionError, setActionError] = useState("");

  const [newIncidentId, setNewIncidentId] = useState("");
  const [newDept, setNewDept] = useState("Health");
  const [newTitle, setNewTitle] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [newPriority, setNewPriority] = useState("High");
  const [creating, setCreating] = useState(false);

  const loadTasks = useCallback(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (deptFilter) params.set("department", deptFilter);
    if (statusFilter) params.set("status", statusFilter);
    if (geoState) params.set("state", geoState);
    if (geoDistrict) params.set("district", geoDistrict);
    const qs = params.toString();

    authorizedFetch(`/api/tasks${qs ? `?${qs}` : ""}`, {}, session, sessionCallbacks)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          setTasks(data.tasks || []);
          setDepartments(data.metadata?.departments || []);
          setTaskStatuses(data.metadata?.task_statuses || []);
          setAllowedTransitions(data.metadata?.allowed_transitions || {});
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Failed to load department tasks.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [deptFilter, statusFilter, geoState, geoDistrict, session, sessionCallbacks]);

  useEffect(() => {
    return loadTasks();
  }, [loadTasks, refreshTick]);

  const handleSelectTask = (task) => {
    setSelectedTask(task);
    const options = allowedTransitions[task.status] || [];
    setNextStatus(options[0] || "");
    setFeedback("");
    setActionError("");
    authorizedFetch(
      `/api/tasks/${encodeURIComponent(task.task_id)}/history`,
      {},
      session,
      sessionCallbacks
    )
      .then(async (r) => {
        const d = await r.json();
        if (!r.ok || !d?.success) throw new Error(d?.error || `HTTP ${r.status}`);
        setHistory(d.history || []);
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to load task history.");
      });
  };

  const handleCreateTask = (e) => {
    e.preventDefault();
    setCreating(true);
    setFeedback("");
    setActionError("");

    authorizedFetch(
      "/api/tasks",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          incident_id: newIncidentId.trim(),
          department: newDept,
          title: newTitle,
          description: newDesc,
          priority: newPriority,
        }),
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
        setNewTitle("");
        setNewDesc("");
        setFeedback(`Assigned task ${data.task.task_id} to ${data.task.department}.`);
        setRefreshTick((t) => t + 1);
      })
      .catch((err) => {
        setActionError(err?.message || "Task creation failed.");
      })
      .finally(() => {
        setCreating(false);
      });
  };

  const handleStatusUpdate = (e) => {
    e.preventDefault();
    if (!selectedTask || !nextStatus) return;
    setFeedback("");
    setActionError("");

    authorizedFetch(
      `/api/tasks/${encodeURIComponent(selectedTask.task_id)}/status`,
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
    )
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        setStatusNote("");
        setFeedback(`Updated task status to ${data.task.status}.`);
        setRefreshTick((t) => t + 1);
        handleSelectTask(data.task);
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to update task status.");
      });
  };

  return (
    <section className="ops-section">
      <div className="ops-card">
        <div className="ops-header-row">
          <div>
            <h3>Inter-Department Task Coordination</h3>
            <p className="ops-subtitle">
              Role-scoped operational tasking across Health, Fire, Police, Public Works, Power, and District Administration.
            </p>
          </div>
          <span className="ops-count-badge">{tasks.length} Tasks</span>
        </div>

        <div className="ops-filter-bar">
          <select
            className="ops-select"
            value={deptFilter}
            onChange={(e) => setDeptFilter(e.target.value)}
          >
            <option value="">All Visible Departments</option>
            {departments.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All Statuses</option>
            {taskStatuses.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>

        {loading && <div className="ops-state-box">Loading department tasks...</div>}
        {error && <div className="ops-state-box ops-state-error">{error}</div>}

        {!loading && !error && (
          <div className="ops-split-layout">
            <div className="ops-list-pane">
              {tasks.length === 0 ? (
                <div className="ops-state-box">No tasks visible for your current role/filter.</div>
              ) : (
                tasks.map((task) => (
                  <button
                    type="button"
                    key={task.task_id}
                    className={`ops-list-item ${
                      selectedTask?.task_id === task.task_id ? "active" : ""
                    }`}
                    onClick={() => handleSelectTask(task)}
                  >
                    <div className="ops-item-top">
                      <span className="ops-id-tag">{task.task_id}</span>
                      <span className="ops-hazard-tag">{task.department}</span>
                      <span className="ops-id-tag">{task.status}</span>
                    </div>
                    <div className="ops-item-title">{task.title}</div>
                    <div className="ops-item-meta">
                      <span>Priority: {task.priority}</span>
                      <span>{task.incident_id || "Standalone"}</span>
                    </div>
                  </button>
                ))
              )}
            </div>

            <div className="ops-detail-pane">
              {selectedTask && (
                <div className="ops-detail-content">
                  <div className="ops-detail-header">
                    <div>
                      <div className="ops-item-badges">
                        <span className="ops-id-tag">{selectedTask.task_id}</span>
                        <span className="ops-hazard-tag">{selectedTask.department}</span>
                      </div>
                      <h4>{selectedTask.title}</h4>
                    </div>
                    <span className="sev-pill sev-moderate">{selectedTask.status}</span>
                  </div>
                  <p className="ops-description">{selectedTask.description}</p>

                  {(allowedTransitions[selectedTask.status] || []).length > 0 && (
                    <form className="ops-workflow-form" onSubmit={handleStatusUpdate}>
                      <h5>Update Task Status</h5>
                      <div className="ops-form-row">
                        <select
                          className="ops-select"
                          value={nextStatus}
                          onChange={(e) => setNextStatus(e.target.value)}
                        >
                          {(allowedTransitions[selectedTask.status] || []).map((st) => (
                            <option key={st} value={st}>
                              {st}
                            </option>
                          ))}
                        </select>
                        <input
                          type="text"
                          className="ops-input ops-input-wide"
                          placeholder="Action / completion note..."
                          value={statusNote}
                          onChange={(e) => setStatusNote(e.target.value)}
                          required
                        />
                      </div>
                      <button type="submit" className="btn-ops-primary">
                        Save Task Transition
                      </button>
                    </form>
                  )}

                  <div className="ops-history-block">
                    <h5>Task Audit History ({history.length})</h5>
                    <ul className="ops-timeline">
                      {history.map((h) => (
                        <li key={h.id}>
                          <div className="ops-timeline-top">
                            <strong>
                              {h.previous_status || "NEW"} → {h.new_status}
                            </strong>
                            <span>{h.changed_at}</span>
                          </div>
                          <div className="ops-timeline-meta">Actor: {h.actor_label}</div>
                          <div className="ops-timeline-note">{h.note}</div>
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}

              {feedback && <div className="ops-feedback ops-feedback-ok">{feedback}</div>}
              {actionError && <div className="ops-feedback ops-feedback-err">{actionError}</div>}

              {canCreate && (
                <form
                  className="ops-workflow-form"
                  onSubmit={handleCreateTask}
                  style={{ marginTop: "16px" }}
                >
                  <h5>Assign New Department Task</h5>
                  <div className="ops-form-row">
                    <select
                      className="ops-select"
                      value={newDept}
                      onChange={(e) => setNewDept(e.target.value)}
                    >
                      {(departments.length > 0
                        ? departments
                        : ["Health", "Fire and Emergency Services", "Police"]
                      ).map((d) => (
                        <option key={d} value={d}>
                          {d}
                        </option>
                      ))}
                    </select>
                    <select
                      className="ops-select"
                      value={newPriority}
                      onChange={(e) => setNewPriority(e.target.value)}
                    >
                      <option value="Low">Low</option>
                      <option value="Moderate">Moderate</option>
                      <option value="High">High</option>
                      <option value="Critical">Critical</option>
                    </select>
                    <input
                      type="text"
                      className="ops-input"
                      placeholder="Linked Incident ID (required, e.g. INC-...)"
                      value={newIncidentId}
                      onChange={(e) => setNewIncidentId(e.target.value)}
                      required
                    />
                  </div>
                  <input
                    type="text"
                    className="ops-input ops-input-wide"
                    placeholder="Task Title"
                    value={newTitle}
                    onChange={(e) => setNewTitle(e.target.value)}
                    required
                  />
                  <textarea
                    rows={2}
                    className="ops-textarea"
                    placeholder="Detailed inter-department instructions..."
                    value={newDesc}
                    onChange={(e) => setNewDesc(e.target.value)}
                    required
                  />
                  <button type="submit" className="btn-ops-primary" disabled={creating}>
                    {creating ? "Creating..." : "Create Department Task"}
                  </button>
                </form>
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
