export default function KAVACHLogo({
  variant = "color",
  className = "",
  height = 44,
  alt = "KAVACH — National Multi-Hazard Intelligence & Response Platform",
}) {
  const srcMap = {
    color: "/brand/kavach-logo.svg",
    white: "/brand/kavach-logo-white.svg",
    mark: "/brand/kavach-mark.svg",
  };
  const src = srcMap[variant] || srcMap.color;

  return (
    <img
      src={src}
      alt={alt}
      className={className}
      style={{ height, width: "auto", display: "block" }}
    />
  );
}
