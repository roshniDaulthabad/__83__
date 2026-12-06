import { useCallback, useEffect, useState } from "react";
import { authorizedFetch } from "../authClient";

export default function FieldReportsPanel({
  session,
  currentUser,
  sessionCallbacks,
  geoState = "",
  geoDistrict = "",
}) {
  const canVerify =
    currentUser.role === "ADMIN" || currentUser.role === "DISASTER_MANAGEMENT_OFFICER";

  const [reports, setReports] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const [incidentFilter, setIncidentFilter] = useState("");
  const [selectedReport, setSelectedReport] = useState(null);
  const [feedback, setFeedback] = useState("");
  const [actionError, setActionError] = useState("");

  // New report form
  const [newIncidentId, setNewIncidentId] = useState("");
  const [newReportType, setNewReportType] = useState("FIELD_OBSERVATION");
  const [newTitle, setNewTitle] = useState("");
  const [newSummary, setNewSummary] = useState("");
  const [newLocation, setNewLocation] = useState("");
  const [newLat, setNewLat] = useState("");
  const [newLon, setNewLon] = useState("");
  const [newNeeds, setNewNeeds] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // Verification / Evidence
  const [verifyNote, setVerifyNote] = useState("");
  const [uploading, setUploading] = useState(false);

  const loadReports = useCallback(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (incidentFilter.trim()) params.set("incident_id", incidentFilter.trim());
    if (geoState) params.set("state", geoState);
    if (geoDistrict) params.set("district", geoDistrict);
    const qs = params.toString();

    authorizedFetch(`/api/field-reports${qs ? `?${qs}` : ""}`, {}, session, sessionCallbacks)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          const list = data.reports || [];
          setReports(list);
          setSelectedReport((prev) =>
            prev ? list.find((r) => r.report_id === prev.report_id) || prev : null
          );
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Failed to load field reports.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [incidentFilter, geoState, geoDistrict, session, sessionCallbacks]);

  useEffect(() => {
    return loadReports();
  }, [loadReports, refreshTick]);

  const handleSubmitReport = (e) => {
    e.preventDefault();
    let parsedLat = null;
    if (newLat.trim() !== "") {
      parsedLat = Number(newLat);
      if (!Number.isFinite(parsedLat) || parsedLat < -90 || parsedLat > 90) {
        setActionError("Latitude must be a valid number between -90 and 90.");
        return;
      }
    }
    let parsedLon = null;
    if (newLon.trim() !== "") {
      parsedLon = Number(newLon);
      if (!Number.isFinite(parsedLon) || parsedLon < -180 || parsedLon > 180) {
        setActionError("Longitude must be a valid number between -180 and 180.");
        return;
      }
    }

    setSubmitting(true);
    setFeedback("");
    setActionError("");

    authorizedFetch(
      "/api/field-reports",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          incident_id: newIncidentId.trim(),
          report_type: newReportType,
          summary: newTitle,
          observations: newSummary,
          location_text: newLocation,
          latitude: parsedLat,
          longitude: parsedLon,
          resource_needs: newNeeds,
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
        setNewSummary("");
        setNewLocation("");
        setNewNeeds("");
        setFeedback(`Submitted field report ${data.report.report_id} (${data.report.verification_status}).`);
        setSelectedReport(data.report);
        setRefreshTick((t) => t + 1);
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to submit field report.");
      })
      .finally(() => {
        setSubmitting(false);
      });
  };

  const handleVerify = (status) => {
    if (!selectedReport) return;
    setFeedback("");
    setActionError("");

    authorizedFetch(
      `/api/field-reports/${encodeURIComponent(selectedReport.report_id)}/verify`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status, note: verifyNote }),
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
        setVerifyNote("");
        setSelectedReport(data.report);
        setFeedback(`Field report ${data.report.report_id} marked ${status}.`);
        setRefreshTick((t) => t + 1);
      })
      .catch((err) => {
        setActionError(err?.message || "Verification failed.");
      });
  };

  const handleEvidenceUpload = (e) => {
    const file = e.target.files?.[0];
    if (!file || !selectedReport) return;
    setUploading(true);
    setFeedback("");
    setActionError("");

    const formData = new FormData();
    formData.append("file", file);

    authorizedFetch(
      `/api/field-reports/${encodeURIComponent(selectedReport.report_id)}/evidence`,
      {
        method: "POST",
        body: formData,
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
        setFeedback(`Uploaded evidence ${data.evidence.original_filename}.`);
        setRefreshTick((t) => t + 1);
      })
      .catch((err) => {
        setActionError(err?.message || "Evidence upload failed.");
      })
      .finally(() => {
        setUploading(false);
        e.target.value = "";
      });
  };

  const handleDownloadEvidence = (evItem) => {
    authorizedFetch(
      `/api/evidence/${encodeURIComponent(evItem.evidence_id)}`,
      {},
      session,
      sessionCallbacks
    )
      .then(async (resp) => {
        if (!resp.ok) {
          const data = await resp.json().catch(() => ({}));
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return resp.blob();
      })
      .then((blob) => {
        const url = window.URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = evItem.original_filename || "evidence";
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.URL.revokeObjectURL(url);
      })
      .catch((err) => {
        setActionError(err?.message || "Failed to download evidence.");
      });
  };

  return (
    <section className="ops-section">
      <div className="ops-card">
        <div className="ops-header-row">
          <div>
            <h3>Field Situation Reports & Evidence Verification</h3>
            <p className="ops-subtitle">
              Ground assessments remain <strong>UNVERIFIED</strong> until an authorized Officer or Administrator reviews them. Allowed evidence uploads: JPG, PNG, PDF, TXT (max 2 MB).
            </p>
          </div>
          <span className="ops-count-badge">{reports.length} Visible Reports</span>
        </div>

        <div className="ops-filter-bar">
          <input
            type="text"
            className="ops-input"
            placeholder="Filter by Incident ID..."
            value={incidentFilter}
            onChange={(e) => setIncidentFilter(e.target.value)}
          />
        </div>

        {loading && <div className="ops-state-box">Loading field reports...</div>}
        {error && <div className="ops-state-box ops-state-error">{error}</div>}

        {!loading && !error && (
          <div className="ops-split-layout">
            <div className="ops-list-pane">
              {reports.length === 0 ? (
                <div className="ops-state-box">No field reports recorded yet.</div>
              ) : (
                reports.map((rep) => (
                  <button
                    type="button"
                    key={rep.report_id}
                    className={`ops-list-item ${
                      selectedReport?.report_id === rep.report_id ? "active" : ""
                    }`}
                    onClick={() => setSelectedReport(rep)}
                  >
                    <div className="ops-item-top">
                      <span className="ops-id-tag">{rep.report_id}</span>
                      <span className="ops-hazard-tag">{rep.verification_status}</span>
                    </div>
                    <div className="ops-item-title">{rep.summary}</div>
                    <div className="ops-item-meta">
                      <span>{rep.location_text || rep.incident_id}</span>
                      <span>{rep.report_type}</span>
                    </div>
                  </button>
                ))
              )}
            </div>

            <div className="ops-detail-pane">
              {selectedReport && (
                <div className="ops-detail-content">
                  <div className="ops-detail-header">
                    <div>
                      <div className="ops-item-badges">
                        <span className="ops-id-tag">{selectedReport.report_id}</span>
                        <span className="ops-hazard-tag">{selectedReport.verification_status}</span>
                      </div>
                      <h4>{selectedReport.summary}</h4>
                    </div>
                    <span className="sev-pill sev-moderate">
                      {selectedReport.report_type}
                    </span>
                  </div>

                  <p className="ops-description">{selectedReport.observations}</p>
                  <div className="ops-kv-grid">
                    <div>
                      <span>Submitted By</span>
                      <strong>{selectedReport.reporter_label}</strong>
                    </div>
                    <div>
                      <span>Coordinates</span>
                      <strong>
                        {selectedReport.latitude != null
                          ? `${selectedReport.latitude}, ${selectedReport.longitude}`
                          : "Not supplied"}
                      </strong>
                    </div>
                    <div>
                      <span>Resource Needs</span>
                      <strong>{selectedReport.resource_needs || "None stated"}</strong>
                    </div>
                    <div>
                      <span>Verification</span>
                      <strong>
                        {selectedReport.verified_by_user_id
                          ? `${selectedReport.verified_by_user_id} (${selectedReport.verification_note})`
                          : "Pending officer verification"}
                      </strong>
                    </div>
                  </div>

                  <div className="ops-workflow-form">
                    <h5>Evidence Attachments ({selectedReport.evidence?.length || 0})</h5>
                    <input
                      type="file"
                      accept=".jpg,.jpeg,.png,.pdf,.txt"
                      disabled={uploading}
                      onChange={handleEvidenceUpload}
                    />
                    {selectedReport.evidence?.length > 0 && (
                      <ul className="ops-compact-list" style={{ marginTop: "8px" }}>
                        {selectedReport.evidence.map((ev) => (
                          <li key={ev.evidence_id}>
                            <span>
                              {ev.original_filename} ({Math.ceil(ev.size_bytes / 1024)} KB)
                            </span>
                            <button
                              type="button"
                              className="btn-ops-secondary"
                              onClick={() => handleDownloadEvidence(ev)}
                            >
                              Download
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>

                  {canVerify && selectedReport.verification_status === "UNVERIFIED" && (
                    <div className="ops-workflow-form">
                      <h5>Officer Verification Decision</h5>
                      <input
                        type="text"
                        className="ops-input ops-input-wide"
                        placeholder="Verification note (required)..."
                        value={verifyNote}
                        onChange={(e) => setVerifyNote(e.target.value)}
                      />
                      <div className="ops-action-buttons" style={{ marginTop: "8px" }}>
                        <button
                          type="button"
                          className="btn-ops-approve"
                          onClick={() => handleVerify("VERIFIED")}
                        >
                          Verify Field Report
                        </button>
                        <button
                          type="button"
                          className="btn-ops-reject"
                          onClick={() => handleVerify("REJECTED")}
                        >
                          Reject Report
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {feedback && <div className="ops-feedback ops-feedback-ok">{feedback}</div>}
              {actionError && <div className="ops-feedback ops-feedback-err">{actionError}</div>}

              <form
                className="ops-workflow-form"
                onSubmit={handleSubmitReport}
                style={{ marginTop: "16px" }}
              >
                <h5>Submit Ground Field Report</h5>
                <div className="ops-form-row">
                  <input
                    type="text"
                    className="ops-input"
                    placeholder="Incident ID (required, e.g. INC-...)"
                    value={newIncidentId}
                    onChange={(e) => setNewIncidentId(e.target.value)}
                    required
                  />
                  <select
                    className="ops-select"
                    value={newReportType}
                    onChange={(e) => setNewReportType(e.target.value)}
                  >
                    <option value="FIELD_OBSERVATION">FIELD_OBSERVATION</option>
                    <option value="STATUS_UPDATE">STATUS_UPDATE</option>
                    <option value="RESOURCE_REQUEST">RESOURCE_REQUEST</option>
                    <option value="EVIDENCE">EVIDENCE</option>
                  </select>
                </div>
                <input
                  type="text"
                  className="ops-input ops-input-wide"
                  placeholder="Report Summary / Headline"
                  value={newTitle}
                  onChange={(e) => setNewTitle(e.target.value)}
                  required
                />
                <input
                  type="text"
                  className="ops-input ops-input-wide"
                  placeholder="Ground Location (Village, Mandal, District, State)"
                  value={newLocation}
                  onChange={(e) => setNewLocation(e.target.value)}
                  required
                />
                <div className="ops-form-row">
                  <input
                    type="text"
                    className="ops-input"
                    placeholder="Latitude (optional)"
                    value={newLat}
                    onChange={(e) => setNewLat(e.target.value)}
                  />
                  <input
                    type="text"
                    className="ops-input"
                    placeholder="Longitude (optional)"
                    value={newLon}
                    onChange={(e) => setNewLon(e.target.value)}
                  />
                  <input
                    type="text"
                    className="ops-input"
                    placeholder="Immediate resource needs (boats, ORS, pumps...)"
                    value={newNeeds}
                    onChange={(e) => setNewNeeds(e.target.value)}
                  />
                </div>
                <textarea
                  rows={2}
                  className="ops-textarea"
                  placeholder="Verified ground situation summary..."
                  value={newSummary}
                  onChange={(e) => setNewSummary(e.target.value)}
                  required
                />
                <button type="submit" className="btn-ops-primary" disabled={submitting}>
                  {submitting ? "Submitting..." : "Submit Field Report"}
                </button>
              </form>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
