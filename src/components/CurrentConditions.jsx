import DataFreshnessIndicator from "./DataFreshnessIndicator";
import { formatIstTimestamp } from "../utils/formatTime";
import SourceAttribution from "./SourceAttribution";

export default function CurrentConditions({
  hazardDetail,
  hazardConfig,
  weatherLocations = [],
  selectedLocationId,
  onChangeLocationId,
  liveHeatData,
  loadingWeather,
}) {
  const hazard = hazardDetail?.hazard;
  const events = hazardDetail?.current_events || (hazardDetail?.events || []).filter((e) => e.data_classification !== "HISTORICAL");
  const officialWarnings = hazardDetail?.official_warnings || [];
  const observations = hazardDetail?.observations || [];
  const alerts = hazardDetail?.alerts || [];
  const isHeatwave = hazardConfig?.slug === "heatwave";
  const selectedLocMeta = weatherLocations.find((l) => l.location_id === selectedLocationId);
  const activeLoc = liveHeatData?.location || selectedLocMeta;
  const provenance = liveHeatData?.location?.data_provenance || liveHeatData?.data_provenance;

  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Section B — Current Conditions &amp; Verified Telemetry</h3>
          <p className="ops-subtitle">{hazardConfig?.currentCapabilities}</p>
        </div>
        {hazard && (
          <DataFreshnessIndicator
            dataState={hazard.data_state}
            lastUpdated={hazard.latest_event_at || hazard.last_source_sync}
          />
        )}
      </div>

      {isHeatwave && (
        <div className="heat-telemetry-panel">
          <div className="heat-telemetry-header">
            <div>
              <h4>Live Surface Meteorological &amp; Estimated Thermal Stress Telemetry</h4>
              <p className="ops-subtitle">
                Active location: <strong>{activeLoc?.name || selectedLocationId}</strong>
                {activeLoc?.latitude != null && activeLoc?.longitude != null
                  ? ` (${Number(activeLoc.latitude).toFixed(4)}°N, ${Number(activeLoc.longitude).toFixed(4)}°E • ${activeLoc.precision || "GRID"})`
                  : ""}
              </p>
              {provenance && (
                <p className="table-sub-text">
                  Source: {provenance.source_name} • Observed:{" "}
                  {formatIstTimestamp(provenance.observed_at)} • Retrieved:{" "}
                  {formatIstTimestamp(provenance.retrieved_at)}
                </p>
              )}
            </div>
            {weatherLocations.length > 0 && (
              <select
                className="ops-select"
                value={selectedLocationId}
                onChange={(e) => onChangeLocationId(e.target.value)}
                aria-label="Select monitoring station"
              >
                {weatherLocations.map((loc) => (
                  <option key={loc.location_id} value={loc.location_id}>
                    {loc.name}
                    {loc.distance_km != null && loc.distance_km > 0 ? ` (~${loc.distance_km} km)` : ""}
                    {loc.model_location_match ? " — Calibrated ML Site" : " — Open-Meteo Grid"}
                  </option>
                ))}
              </select>
            )}
          </div>

          {activeLoc && !activeLoc.model_location_match && (
            <div className="ops-disclaimer-box">
              <strong>Model Coverage Notice (OUTSIDE_MODEL_COVERAGE):</strong>{" "}
              {activeLoc.calibration_note}
            </div>
          )}

          {loadingWeather ? (
            <div className="ops-state-box">Fetching Open-Meteo &amp; thermal risk telemetry...</div>
          ) : liveHeatData?.current ? (
            <>
              <div className="telemetry-stat-grid">
                <div className="telemetry-stat">
                  <span>Current Air Temp</span>
                  <strong>{liveHeatData.current.temperature}°C</strong>
                  <small>Open-Meteo 2m Grid</small>
                </div>
                <div className="telemetry-stat">
                  <span>Relative Humidity</span>
                  <strong>{liveHeatData.current.humidity}%</strong>
                  <small>Ambient 2m RH</small>
                </div>
                <div className="telemetry-stat">
                  <span>Estimated WBGT</span>
                  <strong>{Number(liveHeatData.current.wbgt).toFixed(1)}°C</strong>
                  <small>Calculated Index (Not Sensor)</small>
                </div>
                <div className="telemetry-stat">
                  <span>Thermal Risk Tier</span>
                  <strong>{liveHeatData.current.risk}</strong>
                  <small>Estimated Threshold Band</small>
                </div>
              </div>
              {liveHeatData.current.wbgt_method && (
                <div className="table-sub-text" style={{ marginTop: "0.5rem" }}>
                  Method: {liveHeatData.current.wbgt_method}
                </div>
              )}
            </>
          ) : (
            <div className="ops-state-box">Live meteorological reading currently unavailable.</div>
          )}
        </div>
      )}

      {observations.length > 0 && (
        <div style={{ marginBottom: "1rem" }}>
          <h4 className="subsection-title">
            Verified Environmental &amp; Hydrological Observations ({observations.length})
          </h4>
          <div className="hazard-events-feed">
            {observations.slice(0, 8).map((obs) => (
              <div key={obs.observation_id} className="hazard-event-card">
                <div className="hazard-event-head">
                  <div className="hazard-event-badges">
                    <DataFreshnessIndicator dataState={obs.data_classification || obs.classification || "LIVE"} compact />
                    <span className="ops-badge sev-low">{obs.metric_name}</span>
                    <span className="table-sub-text">{obs.geographic_precision}</span>
                  </div>
                  <span className="table-sub-text">
                    Observed: {formatIstTimestamp(obs.observed_at)} • Retrieved:{" "}
                    {formatIstTimestamp(obs.retrieved_at)}
                  </span>
                </div>
                <strong>
                  {obs.source_location_name || obs.location_name || [obs.district, obs.state].filter(Boolean).join(", ")}:{" "}
                  {obs.metric_value} {obs.unit}
                </strong>
                {(obs.methodology_note || obs.notes) && (
                  <p className="hazard-event-desc">{obs.methodology_note || obs.notes}</p>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {officialWarnings.length > 0 && (
        <div style={{ marginBottom: "1rem" }}>
          <h4 className="subsection-title">
            Active Official Warnings &amp; Agency Advisories ({officialWarnings.length})
          </h4>
          <div className="hazard-events-feed">
            {officialWarnings.slice(0, 6).map((w) => (
              <div key={w.event_id} className="hazard-event-card">
                <div className="hazard-event-head">
                  <div className="hazard-event-badges">
                    <DataFreshnessIndicator dataState={w.data_classification} compact />
                    <span className={`ops-badge sev-${String(w.severity || "low").toLowerCase()}`}>
                      {w.severity}
                    </span>
                    <span className="table-sub-text">{w.geographic_precision || w.verification_status}</span>
                  </div>
                  <span className="table-sub-text">
                    Issued: {formatIstTimestamp(w.published_at || w.ingested_at)} • Retrieved:{" "}
                    {formatIstTimestamp(w.ingested_at)}
                  </span>
                </div>
                <strong>{w.title}</strong>
                {w.description && <p className="hazard-event-desc">{w.description}</p>}
                <div className="hazard-event-meta">
                  <span>Location: {w.location_description || [w.district, w.state].filter(Boolean).join(", ") || "India"}</span>
                  <span>• Issuing Authority: {w.issuing_authority}</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="conditions-two-col">
        <div>
          <h4 className="subsection-title">Current Ingested Events ({events.length})</h4>
          {events.length === 0 ? (
            <div className="ops-state-box">
              {hazard?.data_state === "LIVE"
                ? `Connected feed reports no active ${hazardConfig?.hazardType} advisories.`
                : `No live ${hazardConfig?.hazardType} events ingested (${hazard?.monitoring_label || "Feed unavailable"}).`}
            </div>
          ) : (
            <div className="hazard-events-feed">
              {events.slice(0, 12).map((ev) => (
                <div key={ev.event_id} className="hazard-event-card">
                  <div className="hazard-event-head">
                    <div className="hazard-event-badges">
                      <DataFreshnessIndicator dataState={ev.data_classification} compact />
                      <span className={`ops-badge sev-${String(ev.severity || "low").toLowerCase()}`}>
                        {ev.severity}
                      </span>
                      <span className="table-sub-text">{ev.verification_status}</span>
                    </div>
                    <span className="table-sub-text">
                      {formatIstTimestamp(ev.published_at || ev.ingested_at)}
                    </span>
                  </div>
                  <strong>{ev.title}</strong>
                  {ev.description && <p className="hazard-event-desc">{ev.description}</p>}
                  <div className="hazard-event-meta">
                    <span>Location: {ev.location_description || [ev.district, ev.state].filter(Boolean).join(", ") || "India"}</span>
                    <span>• Issuing Authority: {ev.issuing_authority}</span>
                    {ev.correlation_note && <span>• {ev.correlation_note}</span>}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div>
          <h4 className="subsection-title">Configured Source Coverage</h4>
          <SourceAttribution sources={hazard?.sources || []} />

          <h4 className="subsection-title" style={{ marginTop: "1rem" }}>
            Linked Operational Alerts ({alerts.length})
          </h4>
          {alerts.length === 0 ? (
            <div className="ops-state-box">
              No alert records currently logged for {hazardConfig?.hazardType}.
            </div>
          ) : (
            <div className="mini-alerts-list">
              {alerts.slice(0, 6).map((a) => (
                <div key={a.alert_id} className="mini-alert-item">
                  <div className="mini-alert-top">
                    <span className={`ops-badge sev-${String(a.severity || "low").toLowerCase()}`}>
                      {a.severity}
                    </span>
                    <span className="table-sub-text">
                      {a.data_source_type} • {a.status}
                    </span>
                  </div>
                  <strong>{a.title}</strong>
                  <span className="table-sub-text">{a.region_name}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
