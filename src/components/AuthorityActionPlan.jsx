export default function AuthorityActionPlan({
  hazardConfig,
  canCreateActions = false,
  onPrefillTracker,
}) {
  const recommendations = hazardConfig?.recommendedActions || [];

  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Recommended Authority Action Plan (Advisory Reference)</h3>
          <p className="ops-subtitle">
            Standard institutional preparedness recommendations for{" "}
            <strong>{hazardConfig?.hazardType}</strong>. These represent SOP benchmarks and are{" "}
            <strong>separate from KAVACH tracked implementation records below</strong>.
          </p>
        </div>
        <span className="advisory-pill">Advisory Checklist • Not Implementation Proof</span>
      </div>

      <div className="advisory-actions-grid">
        {recommendations.map((rec) => (
          <div key={rec.code} className="advisory-action-card">
            <div className="advisory-action-top">
              <span className="advisory-code">{rec.code}</span>
              <span className={`ops-badge sev-${String(rec.priority || "moderate").toLowerCase()}`}>
                {rec.priority}
              </span>
            </div>
            <h4>{rec.title}</h4>
            <p>{rec.purpose}</p>
            <div className="advisory-action-footer">
              <span>Lead Dept: {rec.department}</span>
              {canCreateActions && onPrefillTracker && (
                <button
                  type="button"
                  className="btn-ops-secondary btn-sm"
                  onClick={() => onPrefillTracker(rec)}
                >
                  Log Implementation →
                </button>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
