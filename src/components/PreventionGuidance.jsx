import { useState } from "react";

const PHASES = [
  { id: "longTerm", label: "Long-Term Mitigation", desc: "Structural & policy risk reduction" },
  { id: "before", label: "Before the Event", desc: "Pre-season readiness & pre-positioning" },
  { id: "during", label: "During the Event", desc: "Active SOP & protective measures" },
  { id: "after", label: "After the Event", desc: "Recovery, inspection & post-event review" },
];

export default function PreventionGuidance({ hazardConfig }) {
  const [activePhase, setActivePhase] = useState("longTerm");
  const guidance = hazardConfig?.preventionPhases || {};

  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Section E — Authoritative Prevention &amp; Preparedness Guidance</h3>
          <p className="ops-subtitle">
            Structured SOP guidance aligned with {hazardConfig?.mandateRef || "NDMA / National Agencies"}
          </p>
        </div>
      </div>

      <div className="phase-tabs-row" role="tablist" aria-label="Preparedness phases">
        {PHASES.map((phase) => (
          <button
            key={phase.id}
            type="button"
            role="tab"
            aria-selected={activePhase === phase.id}
            className={`phase-tab-btn ${activePhase === phase.id ? "active" : ""}`}
            onClick={() => setActivePhase(phase.id)}
          >
            <strong>{phase.label}</strong>
            <span>{phase.desc}</span>
          </button>
        ))}
      </div>

      <div className="phase-content-panel">
        <ul className="guidance-bullet-list">
          {(guidance[activePhase] || []).map((step, i) => (
            <li key={i}>{step}</li>
          ))}
        </ul>
      </div>
    </div>
  );
}
