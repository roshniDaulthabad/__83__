import { useCallback, useEffect, useState } from "react";
import { API_BASE, authorizedFetch } from "../authClient";

export default function SourceHealthPanel({
  session,
  currentUser,
  sessionCallbacks,
  onAfterIngest,
  syncTick = 0,
}) {
  const canIngest =
    currentUser &&
    (currentUser.role === "ADMIN" || currentUser.role === "DISASTER_MANAGEMENT_OFFICER");

  const [sources, setSources] = useState([]);
  const [runs, setRuns] = useState([]);
  const [scheduler, setScheduler] = useState(null);
  const [freshness, setFreshness] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [ingesting, setIngesting] = useState(false);
  const [ingestFeedback, setIngestFeedback] = useState("");
  const [ingestError, setIngestError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  const loadSources = useCallback(() => {
    let cancelled = false;
    fetch(`${API_BASE}/api/sources`)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          setSources(data.sources || []);
          setRuns(data.recent_runs || []);
          setScheduler(data.scheduler || null);
          setFreshness(data.freshness || null);
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Failed to load data sources.");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    return loadSources();
  }, [loadSources, refreshTick, syncTick]);

  const handleToggleEnabled = (src) => {
    if (!canIngest || !session?.accessToken) return;
    setIngestFeedback("");
    setIngestError("");
    authorizedFetch(
      `/api/sources/${encodeURIComponent(src.source_id)}/config`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !src.enabled }),
      },
      session,
      sessionCallbacks
    )
      .then((r) => r.json())
      .then((d) => {
        if (!d?.success) throw new Error(d?.error || "Update failed");
        setIngestFeedback(
          `Source ${src.source_id} ${d.source.enabled ? "enabled" : "disabled"} for scheduled ingestion.`
        );
        setRefreshTick((t) => t + 1);
      })
      .catch((err) => {
        setIngestError(err?.message || "Failed to update source configuration.");
      });
  };

  const handleRunIngestion = (sourceId = null) => {
    if (!canIngest || !session?.accessToken) return;
    setIngesting(true);
    setIngestFeedback("");
    setIngestError("");

    authorizedFetch(
      "/api/sources/ingest",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(sourceId ? { source_id: sourceId } : {}),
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
        const r = data.report;
        setIngestFeedback(
          `Ingestion completed: ${r.total_fetched} fetched, ${r.total_inserted} new events, ${r.total_updated} updated, ${r.alerts_created} pending review alerts.`
        );
        setRefreshTick((t) => t + 1);
        onAfterIngest?.();
      })
      .catch((err) => {
        setIngestError(err?.message || "Ingestion run failed.");
      })
      .finally(() => {
        setIngesting(false);
      });
  };

  return (
    <section className="ops-section">
      <div className="ops-card">
        <div className="ops-header-row">
          <div>
            <h3>External Data Source Registry & Ingestion Health</h3>
            <p className="ops-subtitle">
              Honest reporting of open vs credentialed disaster feeds. Unconfigured agencies show{" "}
              <strong>NOT_CONFIGURED</strong> rather than simulated metrics.
            </p>
          </div>
          {canIngest && (
            <button
              type="button"
              className="btn-ops-primary"
              disabled={ingesting}
              onClick={() => handleRunIngestion(null)}
            >
              {ingesting ? "Ingesting Live Feeds..." : "Run Live Source Sync Now"}
            </button>
          )}
        </div>

        {ingestFeedback && <div className="ops-feedback ops-feedback-ok">{ingestFeedback}</div>}
        {ingestError && <div className="ops-feedback ops-feedback-err">{ingestError}</div>}
        {loading && <div className="ops-state-box">Loading source health registry...</div>}
        {error && <div className="ops-state-box ops-state-error">{error}</div>}

        {!loading && !error && (
          <>
            {scheduler && (
              <div className="ops-feedback ops-feedback-ok" style={{ marginBottom: "10px" }}>
                <strong>Background Ingestion Scheduler:</strong>{" "}
                {scheduler.running ? `ACTIVE (Owner: ${scheduler.owner_id}, Tick: ${scheduler.tick_seconds}s)` : "IDLE / MANUAL MODE"}
                {scheduler.last_tick_at ? ` • Last Cycle: ${scheduler.last_tick_at}` : ""}
                {freshness?.latest_ingestion_at ? ` • Latest DB Run: ${freshness.latest_ingestion_at}` : ""}
              </div>
            )}
            <div className="ops-table-wrap">
              <table className="ops-table">
                <thead>
                  <tr>
                    <th>Source ID</th>
                    <th>Agency / Feed</th>
                    <th>Hazards</th>
                    <th>Auth</th>
                    <th>Health</th>
                    <th>Schedule</th>
                    <th>Last Fetch / Events</th>
                    <th>Error / Config Status</th>
                    {canIngest && <th>Actions</th>}
                  </tr>
                </thead>
                <tbody>
                  {sources.map((src) => (
                    <tr key={src.source_id}>
                      <td>
                        <code>{src.source_id}</code>
                      </td>
                      <td>
                        <strong>{src.source_name}</strong>
                        <div className="ops-muted">{src.access_method}</div>
                      </td>
                      <td>{src.hazard_categories}</td>
                      <td>{src.auth_required ? "Credentials" : "Public"}</td>
                      <td>
                        <span
                          className={`sev-pill ${
                            src.config_status === "CONNECTED"
                              ? "sev-low"
                              : src.config_status === "NOT_CONFIGURED"
                              ? "sev-moderate"
                              : "sev-critical"
                          }`}
                        >
                          {src.config_status}
                        </span>
                      </td>
                      <td>
                        <div>{src.enabled ? "Enabled" : "Paused"}</div>
                        <div className="ops-muted">Every {src.retrieval_frequency_minutes}m</div>
                      </td>
                      <td>
                        {src.last_success_at ? (
                          <div>
                            {src.last_success_at} ({src.records_ingested} records)
                          </div>
                        ) : (
                          <span className="ops-muted">Never succeeded</span>
                        )}
                      </td>
                      <td className="ops-muted">
                        {src.last_error || (src.auth_required ? src.terms_note : "Ready")}
                      </td>
                      {canIngest && (
                        <td>
                          <div className="ops-action-buttons">
                            <button
                              type="button"
                              className="btn-ops-secondary"
                              disabled={ingesting}
                              onClick={() => handleRunIngestion(src.source_id)}
                            >
                              Sync
                            </button>
                            <button
                              type="button"
                              className="btn-ops-secondary"
                              onClick={() => handleToggleEnabled(src)}
                            >
                              {src.enabled ? "Pause" : "Enable"}
                            </button>
                          </div>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {runs.length > 0 && (
              <div className="ops-history-block" style={{ marginTop: "16px" }}>
                <h5>Recent Ingestion Runs ({runs.length})</h5>
                <ul className="ops-timeline">
                  {runs.slice(0, 10).map((run) => (
                    <li key={run.run_id}>
                      <div className="ops-timeline-top">
                        <strong>
                          {run.source_id} — {run.status}
                        </strong>
                        <span>{run.finished_at || run.started_at}</span>
                      </div>
                      <div className="ops-timeline-meta">
                        Fetched: {run.fetched_count} • Inserted: {run.inserted_count} • Updated:{" "}
                        {run.updated_count} • Duplicates: {run.duplicate_count}
                      </div>
                      {run.error_message && (
                        <div className="ops-timeline-note">{run.error_message}</div>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}
