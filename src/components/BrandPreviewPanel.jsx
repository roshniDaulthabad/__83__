import KAVACHLogo from "./KAVACHLogo";

const TOKENS = [
  { name: "Midnight Navy", hex: "#10243D", role: "Primary chrome, dark surfaces, high-contrast headers" },
  { name: "Command Blue", hex: "#1763A6", role: "Interactive links, navigation states, network focus" },
  { name: "Saffron Amber", hex: "#F28C28", role: "Advisory highlight & upper emblem accent" },
  { name: "India Green", hex: "#18845B", role: "Live status confirmation & resilience badge" },
  { name: "Neutral Canvas", hex: "#F4F7FA", role: "Primary workspace background" },
  { name: "Card Surface", hex: "#FFFFFF", role: "Clean high-contrast data modules" },
];

export default function BrandPreviewPanel() {
  return (
    <div className="ops-card">
      <div className="ops-header-row">
        <div>
          <h3>KAVACH Institutional Brand &amp; Identity Specification</h3>
          <p className="ops-subtitle">
            National Multi-Hazard Intelligence &amp; Response Platform — ONE NATION. ONE VIEW. COORDINATED RESPONSE.
          </p>
        </div>
      </div>

      <div className="brand-preview-grid">
        <div className="brand-swatch-box light">
          <span className="table-sub-text">Light Surface Horizontal Lockup</span>
          <KAVACHLogo variant="color" height={60} />
        </div>
        <div className="brand-swatch-box dark">
          <span className="table-sub-text" style={{ color: "#cbd5e1" }}>Dark Navy Surface Lockup</span>
          <KAVACHLogo variant="white" height={60} />
        </div>
        <div className="brand-swatch-box light">
          <span className="table-sub-text">Compact Emblem / App Mark</span>
          <div style={{ display: "flex", alignItems: "center", gap: "1rem" }}>
            <KAVACHLogo variant="mark" height={56} />
            <KAVACHLogo variant="mark" height={36} />
            <KAVACHLogo variant="mark" height={24} />
          </div>
        </div>
      </div>

      <div className="brand-tokens-grid">
        {TOKENS.map((t) => (
          <div key={t.name} className="brand-token-card">
            <div className="brand-color-chip" style={{ backgroundColor: t.hex }} />
            <div>
              <strong>{t.name}</strong>
              <div className="table-sub-text">{t.hex}</div>
              <p className="table-sub-text">{t.role}</p>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
