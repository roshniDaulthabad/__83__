export default function ImpactAssessment({ hazardConfig, hazardDetail }) {
  const currentEvents = hazardDetail?.current_events || [];
  const officialWarnings = hazardDetail?.official_warnings || [];
  const historicalEvents = hazardDetail?.historical_events || [];
  const events = hazardDetail?.events || [];
  const alerts = hazardDetail?.alerts || [];
  const models = hazardDetail?.models || [];

  const liveActive =
    currentEvents.length > 0 || officialWarnings.length > 0
      ? [...officialWarnings, ...currentEvents]
      : events.filter((e) => e.data_classification === "LIVE" || e.data_classification === "UNVERIFIED");
  const historicalCount =
    historicalEvents.length ||
    events.filter((e) => e.data_classification === "HISTORICAL").length;
  const affectedStates = Array.from(
    new Set(liveActive.map((e) => e.state).filter(Boolean))
  );
  const deployedModel = models.find((m) => (m.deployment_status || m.status) === "DEPLOYED_LOCAL_ONLY");

  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Section D — Risk &amp; Impact Assessment</h3>
          <p className="ops-subtitle">
            Strict separation of Observed Impact, Potential Sector Exposure, Model Estimates, and
            Historical Context. Unverified population casualty or rupee-loss estimates are never fabricated.
          </p>
        </div>
      </div>

      <div className="impact-four-grid">
        <div className="impact-box">
          <span className="impact-tag observed">OBSERVED IMPACT</span>
          <h4>Active Events &amp; Reported Jurisdictions</h4>
          <p>{hazardConfig?.observedImpactGuidance}</p>
          <div className="impact-stat-line">
            Active Events: <strong>{liveActive.length}</strong> • Linked Alerts:{" "}
            <strong>{alerts.length}</strong>
          </div>
          {affectedStates.length > 0 && (
            <div className="impact-states-line">States: {affectedStates.join(", ")}</div>
          )}
        </div>

        <div className="impact-box">
          <span className="impact-tag potential">POTENTIAL VULNERABLE SECTORS</span>
          <h4>High-Sensitivity Infrastructure &amp; Groups</h4>
          <p>{hazardConfig?.potentialImpactGuidance}</p>
        </div>

        <div className="impact-box">
          <span className="impact-tag model">MODEL / ADVISORY SCOPE</span>
          <h4>Quantitative Modelling Availability</h4>
          <p>
            {deployedModel
              ? `${deployedModel.model_name} (${deployedModel.deployment_status || deployedModel.status}): validated strictly for ${deployedModel.geographic_coverage || deployedModel.coverage_scope}. Outside this site, raw NWP telemetry is shown without ML adjustment.`
              : models[0]
              ? `${models[0].model_name} [${models[0].deployment_status || models[0].status}]: ${models[0].known_limitations || models[0].missing_requirements || models[0].notes}`
              : `No automated population impact simulator is enabled for ${hazardConfig?.hazardType}. Exposure relies strictly on official agency CAP bulletins and officer field reports.`}
          </p>
        </div>

        <div className="impact-box">
          <span className="impact-tag historical">HISTORICAL RECORD COUNT</span>
          <h4>Archived Telemetry &amp; Events</h4>
          <p>
            In-platform historical archived events matching this hazard:{" "}
            <strong>{historicalCount}</strong>. Operational incident closure logs remain accessible
            in the Alerts &amp; Incidents workspace.
          </p>
        </div>
      </div>
    </div>
  );
}
