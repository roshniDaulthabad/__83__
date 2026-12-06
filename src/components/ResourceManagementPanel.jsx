import { useCallback, useEffect, useState } from "react";
import { authorizedFetch } from "../authClient";

export default function ResourceManagementPanel({
  session,
  currentUser,
  sessionCallbacks,
  geoState = "",
  geoDistrict = "",
}) {
  const canCreate =
    currentUser.role === "ADMIN" || currentUser.role === "DISASTER_MANAGEMENT_OFFICER";
  const canDeploy = canCreate;

  const [resources, setResources] = useState([]);
  const [resourceTypes, setResourceTypes] = useState([]);
  const [resourceStatuses, setResourceStatuses] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const [typeFilter, setTypeFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [stateFilter, setStateFilter] = useState("");
  const [searchQuery, setSearchQuery] = useState("");

  const [selectedResource, setSelectedResource] = useState(null);
  const [history, setHistory] = useState([]);
  const [deployNote, setDeployNote] = useState("");
  const [deployIncidentId, setDeployIncidentId] = useState("");
  const [deployQty, setDeployQty] = useState(1);
  const [actionMessage, setActionMessage] = useState("");
  const [actionError, setActionError] = useState("");

  const [newName, setNewName] = useState("");
  const [newType, setNewType] = useState("Ambulance");
  const [newOrg, setNewOrg] = useState("");
  const [newState, setNewState] = useState("Telangana");
  const [newDistrict, setNewDistrict] = useState("");
  const [newLocation, setNewLocation] = useState("");
  const [newQty, setNewQty] = useState(1);
  const [newUnit, setNewUnit] = useState("units");
  const [newContact, setNewContact] = useState("");
  const [creating, setCreating] = useState(false);

  const loadResources = useCallback(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    const effectiveState = geoState || stateFilter.trim();
    if (typeFilter) params.set("resource_type", typeFilter);
    if (statusFilter) params.set("availability_status", statusFilter);
    if (effectiveState) params.set("state", effectiveState);
    if (geoDistrict) params.set("district", geoDistrict);
    if (searchQuery.trim()) params.set("q", searchQuery.trim());
    const qs = params.toString();

    authorizedFetch(`/api/resources${qs ? `?${qs}` : ""}`, {}, session, sessionCallbacks)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          setResources(data.resources || []);
          setResourceTypes(data.metadata?.resource_types || []);
          setResourceStatuses(data.metadata?.resource_statuses || []);
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Failed to load resources.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [typeFilter, statusFilter, stateFilter, geoState, geoDistrict, searchQuery, session, sessionCallbacks]);

  useEffect(() => {
    return loadResources();
  }, [loadResources, refreshTick]);

  const loadHistory = (resObj) => {
    setSelectedResource(resObj);
    setActionMessage("");
    setActionError("");
    authorizedFetch(
      `/api/resources/${encodeURIComponent(resObj.resource_id)}/history`,
      {},
      session,
      sessionCallbacks
    )
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        setHistory(data.history || []);
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to load resource history.");
      });
  };

  const handleCreate = (e) => {
    e.preventDefault();
    setCreating(true);
    setActionMessage("");
    setActionError("");

    authorizedFetch(
      "/api/resources",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          resource_name: newName,
          resource_type: newType,
          organization: newOrg,
          state: newState,
          district: newDistrict,
          location: newLocation,
          quantity: Number(newQty) || 1,
          unit: newUnit,
          contact_info: newContact,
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
        setNewName("");
        setNewOrg("");
        setNewDistrict("");
        setNewLocation("");
        setNewContact("");
        setActionMessage(`Registered resource ${data.resource.resource_id}.`);
        setRefreshTick((t) => t + 1);
      })
      .catch((err) => {
        setActionError(err?.message || "Resource creation failed.");
      })
      .finally(() => {
        setCreating(false);
      });
  };

  const handleResourceAction = (action) => {
    if (!selectedResource) return;
    setActionMessage("");
    setActionError("");

    authorizedFetch(
      `/api/resources/${encodeURIComponent(selectedResource.resource_id)}/deploy`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action,
          note: deployNote,
          incident_id: deployIncidentId.trim() || null,
          quantity_allocated: Number(deployQty) || 1,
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
        setSelectedResource(data.resource);
        setDeployNote("");
        setActionMessage(`Resource action '${action}' recorded.`);
        setRefreshTick((t) => t + 1);
        loadHistory(data.resource);
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to update resource.");
      });
  };

  return (
    <section className="ops-section">
      <div className="ops-card">
        <div className="ops-header-row">
          <div>
            <h3>Emergency Resource Inventory & Deployment</h3>
            <p className="ops-subtitle">
              Track ambulances, NDRF/SDRF units, boats, medical teams, and relief camps. Seeded rows are labeled{" "}
              <strong>DEMO DATA</strong>; field responders see masked coordination contacts.
            </p>
          </div>
          <span className="ops-count-badge">{resources.length} Resources</span>
        </div>

        <div className="ops-filter-bar">
          <input
            type="text"
            className="ops-input"
            placeholder="Search resource, agency, location..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          <select
            className="ops-select"
            value={typeFilter}
            onChange={(e) => setTypeFilter(e.target.value)}
          >
            <option value="">All Resource Types</option>
            {resourceTypes.map((rt) => (
              <option key={rt} value={rt}>
                {rt}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All Statuses</option>
            {resourceStatuses.map((rs) => (
              <option key={rs} value={rs}>
                {rs}
              </option>
            ))}
          </select>
          <input
            type="text"
            className="ops-input"
            placeholder={geoState ? `Scoped to ${geoState}` : "State filter..."}
            value={geoState || stateFilter}
            disabled={Boolean(geoState)}
            title={geoState ? "Controlled by global Jurisdiction Scope filter" : "Filter resources by state"}
            onChange={(e) => setStateFilter(e.target.value)}
          />
        </div>

        {loading && <div className="ops-state-box">Loading resource inventory...</div>}
        {error && <div className="ops-state-box ops-state-error">{error}</div>}

        {!loading && !error && (
          <div className="ops-split-layout">
            <div className="ops-list-pane">
              {resources.map((res) => (
                <button
                  type="button"
                  key={res.resource_id}
                  className={`ops-list-item ${
                    selectedResource?.resource_id === res.resource_id ? "active" : ""
                  }`}
                  onClick={() => loadHistory(res)}
                >
                  <div className="ops-item-top">
                    <span className="ops-id-tag">{res.resource_id}</span>
                    {res.is_demo && <span className="demo-chip">DEMO DATA</span>}
                    <span className="ops-hazard-tag">{res.availability_status}</span>
                  </div>
                  <div className="ops-item-title">{res.resource_name}</div>
                  <div className="ops-item-meta">
                    <span>
                      {res.resource_type} • {res.quantity} {res.unit}
                    </span>
                    <span>
                      {res.state || res.location}
                    </span>
                  </div>
                </button>
              ))}
            </div>

            <div className="ops-detail-pane">
              {!selectedResource && (
                <div className="ops-state-box">
                  Select a resource item to inspect agency verification, assignment history, or deploy it to an incident.
                </div>
              )}

              {selectedResource && (
                <div className="ops-detail-content">
                  <div className="ops-detail-header">
                    <div>
                      <div className="ops-item-badges">
                        <span className="ops-id-tag">{selectedResource.resource_id}</span>
                        <span className="ops-hazard-tag">{selectedResource.resource_type}</span>
                        {selectedResource.is_demo && <span className="demo-chip">DEMO DATA</span>}
                      </div>
                      <h4>{selectedResource.resource_name}</h4>
                    </div>
                    <span className="sev-pill sev-moderate">
                      {selectedResource.availability_status}
                    </span>
                  </div>

                  <div className="ops-kv-grid">
                    <div>
                      <span>Organization</span>
                      <strong>{selectedResource.organization}</strong>
                    </div>
                    <div>
                      <span>Location</span>
                      <strong>
                        {selectedResource.location} ({selectedResource.district || "-"},{" "}
                        {selectedResource.state || "-"})
                      </strong>
                    </div>
                    <div>
                      <span>Available Quantity</span>
                      <strong>
                        {selectedResource.quantity} {selectedResource.unit}
                      </strong>
                    </div>
                    <div>
                      <span>Control Room Contact</span>
                      <strong>{selectedResource.contact_info}</strong>
                    </div>
                    <div>
                      <span>Verification</span>
                      <strong>
                        {selectedResource.verification_status} ({selectedResource.source_label})
                      </strong>
                    </div>
                  </div>

                  {canDeploy && (
                    <div className="ops-workflow-form">
                      <h5>Deploy / Return Resource</h5>
                      <div className="ops-form-row">
                        <input
                          type="text"
                          className="ops-input"
                          placeholder="Incident ID (optional for deploy)"
                          value={deployIncidentId}
                          onChange={(e) => setDeployIncidentId(e.target.value)}
                        />
                        <input
                          type="number"
                          min="1"
                          className="ops-input"
                          value={deployQty}
                          onChange={(e) => setDeployQty(e.target.value)}
                        />
                      </div>
                      <input
                        type="text"
                        className="ops-input ops-input-wide"
                        placeholder="Mandatory deployment / return audit note..."
                        value={deployNote}
                        onChange={(e) => setDeployNote(e.target.value)}
                      />
                      <div className="ops-action-buttons" style={{ marginTop: "8px" }}>
                        <button
                          type="button"
                          className="btn-ops-primary"
                          onClick={() => handleResourceAction("deploy")}
                        >
                          Deploy Resource
                        </button>
                        <button
                          type="button"
                          className="btn-ops-secondary"
                          onClick={() => handleResourceAction("return")}
                        >
                          Mark Returned / Available
                        </button>
                      </div>
                      {actionMessage && (
                        <div className="ops-feedback ops-feedback-ok">{actionMessage}</div>
                      )}
                      {actionError && (
                        <div className="ops-feedback ops-feedback-err">{actionError}</div>
                      )}
                    </div>
                  )}

                  <div className="ops-history-block">
                    <h5>Allocation History ({history.length})</h5>
                    <ul className="ops-timeline">
                      {history.map((h) => (
                        <li key={h.id}>
                          <div className="ops-timeline-top">
                            <strong>
                              {h.action} ({h.quantity_allocated})
                            </strong>
                            <span>{h.created_at}</span>
                          </div>
                          <div className="ops-timeline-meta">
                            Actor: {h.actor_label}
                            {h.incident_id ? ` • Incident: ${h.incident_id}` : ""}
                          </div>
                          <div className="ops-timeline-note">{h.note}</div>
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}

              {canCreate && (
                <form className="ops-workflow-form" onSubmit={handleCreate} style={{ marginTop: "16px" }}>
                  <h5>Register New Resource</h5>
                  <div className="ops-form-row">
                    <input
                      type="text"
                      className="ops-input"
                      placeholder="Resource Name"
                      value={newName}
                      onChange={(e) => setNewName(e.target.value)}
                      required
                    />
                    <select
                      className="ops-select"
                      value={newType}
                      onChange={(e) => setNewType(e.target.value)}
                    >
                      {(resourceTypes.length > 0 ? resourceTypes : ["Ambulance", "Boats"]).map((rt) => (
                        <option key={rt} value={rt}>
                          {rt}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="ops-form-row">
                    <input
                      type="text"
                      className="ops-input"
                      placeholder="Organization (e.g. SDRF Telangana)"
                      value={newOrg}
                      onChange={(e) => setNewOrg(e.target.value)}
                      required
                    />
                    <input
                      type="text"
                      className="ops-input"
                      placeholder="State"
                      value={newState}
                      onChange={(e) => setNewState(e.target.value)}
                    />
                    <input
                      type="text"
                      className="ops-input"
                      placeholder="District"
                      value={newDistrict}
                      onChange={(e) => setNewDistrict(e.target.value)}
                    />
                  </div>
                  <div className="ops-form-row">
                    <input
                      type="text"
                      className="ops-input"
                      placeholder="Staging Location / Base"
                      value={newLocation}
                      onChange={(e) => setNewLocation(e.target.value)}
                      required
                    />
                    <input
                      type="number"
                      min="0"
                      className="ops-input"
                      value={newQty}
                      onChange={(e) => setNewQty(e.target.value)}
                    />
                    <input
                      type="text"
                      className="ops-input"
                      placeholder="Unit (units, beds, boats)"
                      value={newUnit}
                      onChange={(e) => setNewUnit(e.target.value)}
                    />
                    <input
                      type="text"
                      className="ops-input"
                      placeholder="Control room phone/radio"
                      value={newContact}
                      onChange={(e) => setNewContact(e.target.value)}
                    />
                  </div>
                  <button type="submit" className="btn-ops-primary" disabled={creating}>
                    {creating ? "Saving..." : "Register Resource"}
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
