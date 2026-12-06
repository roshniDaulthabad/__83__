export default function ResponseReadinessPanel({
  scopeLabel,
  readiness = [],
  totalResources = 0,
  availableResources = 0,
  availableUnits = 0,
  onOpenResponse,
}) {
  return (
    <section className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Geographic Response Readiness — {scopeLabel}</h3>
          <p className="ops-subtitle">
            Registered operational inventory filtered to <strong>{scopeLabel}</strong>. Separates
            verified non-demo holdings from initial demonstration baseline entries. No artificial
            preparedness percentage score is fabricated.
          </p>
        </div>
        <div className="ops-header-badges">
          <span className="ops-count-badge">
            {availableResources} / {totalResources} Available ({availableUnits} units)
          </span>
          <button
            type="button"
            className="btn-ops-secondary btn-sm"
            onClick={onOpenResponse}
          >
            Manage Resources →
          </button>
        </div>
      </div>

      {totalResources === 0 ? (
        <div className="ops-state-box">
          No emergency resources are currently registered in <strong>{scopeLabel}</strong>.
        </div>
      ) : (
        <div className="readiness-six-grid">
          {readiness.map((item) => (
            <div key={item.category} className="readiness-category-card">
              <div className="readiness-cat-top">
                <h4>{item.category}</h4>
                <span className={`readiness-avail-pill ${item.available_records > 0 ? "ok" : "zero"}`}>
                  {item.available_records > 0
                    ? `${item.available_units} units ready`
                    : "None recorded"}
                </span>
              </div>
              <div className="readiness-metrics-row">
                <div>
                  <span>Registered</span>
                  <strong>{item.registered_records} ({item.registered_units} u)</strong>
                </div>
                <div>
                  <span>Available</span>
                  <strong>{item.available_records} ({item.available_units} u)</strong>
                </div>
              </div>
              <div className="readiness-verif-note">
                <span>Verified Non-Demo: {item.verified_non_demo_records}</span>
                <span>Demo Baseline: {item.demo_records}</span>
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
