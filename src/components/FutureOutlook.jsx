import { formatIstTimestamp } from "../utils/formatTime";

function heatRiskBadgeClass(category) {
  const val = String(category || "").toUpperCase();
  if (val.includes("EXTREME")) return "sev-critical";
  if (val.includes("HIGH")) return "sev-high";
  if (val.includes("MODERATE")) return "sev-moderate";
  return "sev-low";
}

export default function FutureOutlook({
  hazardConfig,
  hazardDetail,
  liveHeatData,
  forecast3dData,
  loading3d,
  forecast3dError,
  selectedLocationName,
}) {
  const isHeatwave = hazardConfig?.slug === "heatwave";
  const eventsWithValidity = (hazardDetail?.current_events || hazardDetail?.events || []).filter(
    (e) => e.valid_until && e.data_classification !== "HISTORICAL"
  );
  const models = hazardDetail?.models || [];
  const forecastList = Array.isArray(forecast3dData?.forecast) ? forecast3dData.forecast : [];
  const mlValidated1d = Boolean(liveHeatData?.prediction?.model_validated);
  const mlApplied3d = Boolean(forecast3dData?.model_coverage?.ml_model_applied);

  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Section C — Future Conditions, Model Scope &amp; Scientific Limitations</h3>
          <p className="ops-subtitle">{hazardConfig?.forecastCapabilities}</p>
        </div>
        <span
          className={`outlook-scope-badge ${
            hazardConfig?.forecastSupported ? "supported" : "restricted"
          }`}
        >
          {isHeatwave
            ? mlValidated1d || mlApplied3d
              ? "1–3 Day ML-Calibrated Outlook (Yamnampet)"
              : "1–3 Day Raw NWP Outlook (Outside ML Coverage)"
            : "No Unverified Synthetic Forecast"}
        </span>
      </div>

      <div className="limitations-callout">
        <strong>Scientific &amp; Data Limitations:</strong> {hazardConfig?.limitations}
      </div>

      {models.length > 0 && (
        <div className="model-registry-strip">
          {models.map((m) => (
            <div key={m.model_id} className="model-registry-pill">
              <div>
                <strong>{m.model_name}</strong>
                <span className="table-sub-text" style={{ marginLeft: "0.5rem" }}>
                  [{m.deployment_status || m.status}]
                </span>
              </div>
              <small>
                {(m.deployment_status || m.status) === "DEPLOYED_LOCAL_ONLY"
                  ? `Validated Scope: ${m.geographic_coverage || m.coverage_scope}`
                  : m.known_limitations || m.missing_requirements || m.notes}
              </small>
            </div>
          ))}
        </div>
      )}

      {isHeatwave ? (
        <div className="heat-forecast-section">
          {liveHeatData?.prediction && (
            <div className="tomorrow-ml-summary">
              <div>
                <span className="kpi-label">
                  {mlValidated1d
                    ? `Next-Day ML Adjusted Peak (${selectedLocationName})`
                    : `Next-Day Open-Meteo NWP Outlook (${selectedLocationName})`}
                </span>
                <strong>
                  {mlValidated1d && liveHeatData.prediction.temperature != null
                    ? `${liveHeatData.prediction.temperature}°C ML Max • `
                    : "ML Blocked (Outside Coverage) • "}
                  NWP Max{" "}
                  {liveHeatData.prediction.openmeteo_nwp_temperature ??
                    liveHeatData.forecast?.temperature ??
                    "--"}
                  °C • Est. Peak WBGT {liveHeatData.thermal_stress?.wbgt ?? "--"}°C
                </strong>
                <small>
                  Risk Tier: {liveHeatData.thermal_stress?.risk || "--"} •{" "}
                  {mlValidated1d
                    ? "Validated Yamnampet Climate Model (DEPLOYED_LOCAL_ONLY)"
                    : liveHeatData.prediction.reason ||
                      "Yamnampet ML model is restricted to Yamnampet and not run here."}
                </small>
              </div>
              {liveHeatData.forecast?.peak_time && (
                <div className="tomorrow-date-tag">
                  Peak Window: {formatIstTimestamp(liveHeatData.forecast.peak_time)}
                </div>
              )}
            </div>
          )}

          {loading3d && <div className="ops-state-box">Loading 3-day outlook...</div>}
          {forecast3dError && <div className="ops-state-box ops-state-error">{forecast3dError}</div>}

          {!loading3d && !forecast3dError && forecastList.length > 0 && (
            <>
              <div className="forecast-3d-grid">
                {forecastList.map((day) => (
                  <div key={day.date} className="forecast-day-box">
                    <div className="forecast-day-top">
                      <div>
                        <span className="forecast-day-kicker">DAY +{day.day}</span>
                        <strong>{day.date}</strong>
                      </div>
                      <span className={`ops-badge ${heatRiskBadgeClass(day.heat_risk_category)}`}>
                        {day.heat_risk_category || "UNKNOWN"}
                      </span>
                    </div>
                    <div className="forecast-metrics-pair">
                      <div>
                        <span>{mlApplied3d ? "ML Max Temp" : "NWP Provisional Max"}</span>
                        <strong>{Number(day.predicted_max_temperature).toFixed(1)}°C</strong>
                      </div>
                      <div>
                        <span>Meteo Max / Min</span>
                        <strong>
                          {Number(day.openmeteo_forecast_max_temperature).toFixed(1)}° /{" "}
                          {Number(day.min_temperature).toFixed(1)}°
                        </strong>
                      </div>
                      <div>
                        <span>Est. Peak WBGT</span>
                        <strong>{Number(day.peak_wbgt).toFixed(1)}°C</strong>
                      </div>
                    </div>
                    <div className="forecast-source-note">
                      Source: {day.prediction_source}
                      {day.uncertainty
                        ? ` • Validation MAE ±${day.uncertainty.validated_mae_c}°C`
                        : " • Uncalibrated outside Yamnampet"}
                    </div>
                  </div>
                ))}
              </div>
              {forecast3dData?.retrieved_at && (
                <div className="table-sub-text" style={{ marginTop: "0.75rem" }}>
                  Observations: {forecast3dData.data_source?.observations || "Open-Meteo"} • Retrieved:{" "}
                  {forecast3dData.retrieved_at}
                  {forecast3dData?.wbgt_method ? ` • WBGT: ${forecast3dData.wbgt_method}` : ""}
                </div>
              )}
            </>
          )}
        </div>
      ) : (
        <div className="non-forecast-box">
          {eventsWithValidity.length > 0 ? (
            <>
              <h4 className="subsection-title">
                Active Official Advisory Validity Windows ({eventsWithValidity.length})
              </h4>
              <div className="validity-windows-list">
                {eventsWithValidity.slice(0, 6).map((ev) => (
                  <div key={ev.event_id} className="validity-window-row">
                    <strong>{ev.title}</strong>
                    <span>
                      Valid Until: {formatIstTimestamp(ev.valid_until)} • {ev.issuing_authority}
                    </span>
                  </div>
                ))}
              </div>
            </>
          ) : (
            <div className="ops-state-box">
              No active agency forecast bulletins with future validity windows are presently
              published for <strong>{hazardConfig?.hazardType}</strong>. Consult the issuing
              authority source directly for sub-hourly radar, hydrograph, or seismic updates.
            </div>
          )}
        </div>
      )}
    </div>
  );
}
