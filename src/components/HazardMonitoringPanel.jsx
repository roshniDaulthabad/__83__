import { useEffect, useState } from "react";
import { API_BASE } from "../authClient";

export default function HazardMonitoringPanel({
  selectedLocationId,
  onChangeLocationId,
  locations,
  liveData,
  forecast3dData,
  loadingWeather,
  syncTick = 0,
}) {
  const [summary, setSummary] = useState(null);
  const [freshness, setFreshness] = useState(null);
  const [stateFilter, setStateFilter] = useState("");
  const [classificationFilter, setClassificationFilter] = useState("");
  const [loadingSummary, setLoadingSummary] = useState(true);
  const [summaryError, setSummaryError] = useState("");

  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams();
    if (stateFilter) params.set("state", stateFilter);
    if (classificationFilter) params.set("classification", classificationFilter);
    const qs = params.toString();
    fetch(`${API_BASE}/api/dashboard/summary${qs ? `?${qs}` : ""}`)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          setSummary(data.summary);
          setFreshness(data.freshness || null);
          setSummaryError("");
          setLoadingSummary(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setSummaryError(err?.message || "Unable to load regional summary.");
          setLoadingSummary(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [stateFilter, classificationFilter, syncTick]);

  const currentLocMeta = locations.find((l) => l.location_id === selectedLocationId);

  return (
    <section className="ops-section">
      <div className="ops-card">
        <div className="ops-header-row">
          <div>
            <h3>National, State & District Multi-Hazard Summary</h3>
            <p className="ops-subtitle">
              Strict separation between <strong>LIVE ingested events</strong>,{" "}
              <strong>STALE feeds</strong>, and <strong>DEMO operational data</strong>.
              {freshness?.server_time && (
                <span>
                  {" "}
                  • Retrieved: {freshness.server_time} • Latest Ingestion:{" "}
                  {freshness.latest_ingestion_at || "None yet"}
                </span>
              )}
            </p>
          </div>
          <div className="ops-header-badges">
            <select
              className="ops-select"
              value={classificationFilter}
              onChange={(e) => setClassificationFilter(e.target.value)}
            >
              <option value="">All Classifications</option>
              <option value="LIVE">LIVE Events Only</option>
              <option value="STALE">STALE Events</option>
              <option value="DEMO">DEMO Events</option>
            </select>
            <input
              type="text"
              className="ops-input"
              placeholder="Filter state (e.g. Assam, Odisha)..."
              value={stateFilter}
              onChange={(e) => setStateFilter(e.target.value)}
            />
          </div>
        </div>

        {loadingSummary && <div className="ops-state-box">Loading multi-hazard summary...</div>}
        {summaryError && <div className="ops-state-box ops-state-error">{summaryError}</div>}

        {summary && !loadingSummary && (
          <>
            <div className="ops-summary-grid">
              <div className="ops-mini-stat">
                <span>LIVE Events</span>
                <strong>{summary.counts_by_classification?.LIVE ?? 0}</strong>
              </div>
              <div className="ops-mini-stat">
                <span>DEMO Events</span>
                <strong>{summary.counts_by_classification?.DEMO ?? 0}</strong>
              </div>
              <div className="ops-mini-stat">
                <span>STALE Events</span>
                <strong>{summary.counts_by_classification?.STALE ?? 0}</strong>
              </div>
              <div className="ops-mini-stat">
                <span>Operational Alerts (DEMO / LIVE)</span>
                <strong>
                  {summary.alert_counts?.demo_alerts ?? 0} / {summary.alert_counts?.live_alerts ?? 0}
                </strong>
              </div>
            </div>

            <div className="grid-2" style={{ marginTop: "14px" }}>
              <div className="ops-subpanel">
                <h4>By Hazard Category (9 Supported Hazards)</h4>
                {(summary.by_hazard || []).length === 0 ? (
                  <p className="ops-muted">
                    No hazard events ingested yet. Run ingestion in Data Source Health.
                  </p>
                ) : (
                  <ul className="ops-compact-list">
                    {(summary.by_hazard || []).map((row) => (
                      <li key={row.hazard_type}>
                        <span>{row.hazard_type}</span>
                        <strong>{row.count}</strong>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="ops-subpanel">
                <h4>By Affected State / UT</h4>
                {(summary.by_state || []).length === 0 ? (
                  <p className="ops-muted">No state-level hazard events recorded yet.</p>
                ) : (
                  <ul className="ops-compact-list">
                    {(summary.by_state || []).slice(0, 12).map((row) => (
                      <li key={row.state}>
                        <span>{row.state}</span>
                        <strong>{row.count}</strong>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </>
        )}
      </div>

      <div className="ops-card" style={{ marginTop: "16px" }}>
        <div className="ops-header-row">
          <div>
            <h3>Location-Aware Heatwave & WBGT Telemetry</h3>
            <p className="ops-subtitle">
              Select an Indian monitoring station. Existing Yamnampet Random Forest (1-Day) and
              Hybrid RidgeCV (3-Day) ML pipelines remain preserved and explicitly disclose model location calibration.
            </p>
          </div>
          <select
            className="ops-select"
            value={selectedLocationId}
            onChange={(e) => onChangeLocationId(e.target.value)}
          >
            {locations.map((loc) => (
              <option key={loc.location_id} value={loc.location_id}>
                {loc.name} ({loc.model_location_match ? "ML Calibrated" : "Open-Meteo Telemetry"})
              </option>
            ))}
          </select>
        </div>

        {currentLocMeta && !currentLocMeta.model_location_match && (
          <div className="ops-feedback ops-feedback-warn" style={{ marginBottom: "12px" }}>
            {currentLocMeta.calibration_note}
          </div>
        )}

        {loadingWeather && <div className="ops-state-box">Fetching Open-Meteo telemetry...</div>}

        {liveData && !loadingWeather && (
          <div className="ops-summary-grid">
            <div className="ops-mini-stat">
              <span>Current Temperature</span>
              <strong>{liveData.current?.temperature} °C</strong>
            </div>
            <div className="ops-mini-stat">
              <span>Current WBGT</span>
              <strong>
                {liveData.current?.wbgt} °C ({liveData.current?.risk})
              </strong>
            </div>
            <div className="ops-mini-stat">
              <span>Tomorrow ML Prediction</span>
              <strong>{liveData.prediction?.temperature} °C</strong>
            </div>
            <div className="ops-mini-stat">
              <span>3-Day Peak Forecast</span>
              <strong>
                {forecast3dData?.forecast?.[2]?.predicted_max_temperature ?? "N/A"} °C (Day 3)
              </strong>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
