import { useState } from "react";
import DataFreshnessIndicator from "./DataFreshnessIndicator";
import { formatIstTimestamp } from "../utils/formatTime";

export default function SourcesMethodologyPanel({ hazardDetail, hazardConfig }) {
  const [open, setOpen] = useState(false);
  const sources = hazardDetail?.sources_methodology || hazardDetail?.hazard?.sources || [];
  const models = hazardDetail?.models || [];
  const locations = hazardDetail?.available_locations || [];

  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>Sources, Methodology &amp; Data Quality Disclosures</h3>
          <p className="ops-subtitle">
            Inspect authoritative portals, credential/API availability, validation scope, timestamps,
            and known geographic or scientific gaps for {hazardConfig?.hazardType}.
          </p>
        </div>
        <button
          type="button"
          className="btn-ops-secondary"
          onClick={() => setOpen((prev) => !prev)}
          aria-expanded={open}
        >
          {open ? "Hide Sources & Methodology" : "Sources & Methodology"}
        </button>
      </div>

      {open && (
        <div className="methodology-drawer">
          <h4 className="subsection-title">Configured Hazard Sources ({sources.length})</h4>
          <div className="source-attr-list">
            {sources.map((src) => (
              <div key={src.source_id} className="source-attr-row">
                <div className="source-attr-head">
                  <strong>{src.source_name}</strong>
                  <div style={{ display: "flex", gap: "0.4rem", alignItems: "center" }}>
                    <DataFreshnessIndicator dataState={src.health_status || "UNAVAILABLE"} compact />
                    <span className="table-sub-text">
                      {src.config_status || (src.auth_required ? "NEEDS_CREDENTIALS" : "CONFIGURED")}
                    </span>
                  </div>
                </div>
                <div className="table-sub-text">
                  Authority: {src.authority} • Format: {src.data_type || src.data_format || "API"} • Scope:{" "}
                  {src.geographic_coverage || src.geographic_scope || "All India"} • Cadence:{" "}
                  {src.update_frequency || `${src.retrieval_frequency_minutes || "--"} min`}
                </div>
                <div className="table-sub-text">
                  Last Success: {src.last_success_at ? formatIstTimestamp(src.last_success_at) : "None recorded"}
                  {src.last_error_at ? ` • Last Error: ${formatIstTimestamp(src.last_error_at)}` : ""}
                  {src.last_error ? ` (${src.last_error})` : ""}
                </div>
                {(src.known_limitations || src.limitations) && (
                  <div className="table-sub-text" style={{ marginTop: "0.2rem" }}>
                    Limitation: {src.known_limitations || src.limitations}
                  </div>
                )}
              </div>
            ))}
          </div>

          {models.length > 0 && (
            <>
              <h4 className="subsection-title" style={{ marginTop: "1rem" }}>
                Model Registry &amp; Validation Boundaries ({models.length})
              </h4>
              <div className="source-attr-list">
                {models.map((m) => (
                  <div key={m.model_id} className="source-attr-row">
                    <div className="source-attr-head">
                      <strong>{m.model_name}</strong>
                      <span className={`ops-badge ${(m.deployment_status || m.status) === "DEPLOYED_LOCAL_ONLY" ? "sev-low" : "sev-moderate"}`}>
                        {m.deployment_status || m.status}
                      </span>
                    </div>
                    <div className="table-sub-text">
                      Coverage: {m.geographic_coverage || m.coverage_scope || "None"} • Validation: {m.validation_method || "None"}
                    </div>
                    {(m.known_limitations || m.notes) && (
                      <div className="table-sub-text">Notes &amp; Limitations: {m.known_limitations || m.notes}</div>
                    )}
                  </div>
                ))}
              </div>
            </>
          )}

          {locations.length > 0 && (
            <div className="table-sub-text" style={{ marginTop: "0.85rem" }}>
              Registered monitoring points in current scope: <strong>{locations.length}</strong>{" "}
              ({locations.slice(0, 6).map((l) => l.canonical_name || l.name).join("; ")}
              {locations.length > 6 ? "…" : ""})
            </div>
          )}
        </div>
      )}
    </div>
  );
}
