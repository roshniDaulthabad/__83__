export default function SourceAttribution({ sources = [] }) {
  if (!sources || sources.length === 0) {
    return (
      <div className="source-attr-empty">
        No automated ingestion source is registered for this hazard yet.
      </div>
    );
  }

  return (
    <div className="source-attr-list">
      {sources.map((src) => (
        <div key={src.source_id} className="source-attr-item">
          <div className="source-attr-top">
            <strong>{src.source_name}</strong>
            <span
              className={`source-status-tag ${
                src.is_enabled && src.config_status === "CONNECTED"
                  ? "ok"
                  : src.config_status === "DEGRADED" || src.config_status === "FAILED"
                  ? "warn"
                  : "muted"
              }`}
            >
              {!src.is_enabled ? "DISABLED" : src.config_status}
            </span>
          </div>
          <div className="source-attr-meta">
            <span>Authority: {src.authority}</span>
            <span>
              Last Success: {src.last_success_at ? src.last_success_at : "No successful sync"}
            </span>
          </div>
        </div>
      ))}
    </div>
  );
}
