import HazardCard from "./HazardCard";

export default function HazardGrid({
  hazards = [],
  onOpenHazard,
  loading = false,
  geoState = "",
  geoDistrict = "",
}) {
  if (loading && hazards.length === 0) {
    return (
      <div className="hazard-grid-container">
        {Array.from({ length: 9 }).map((_, idx) => (
          <div key={idx} className="hazard-grid-skeleton">
            <div className="skeleton-line wide" />
            <div className="skeleton-line med" />
            <div className="skeleton-line short" />
          </div>
        ))}
      </div>
    );
  }

  return (
    <div className="hazard-grid-container" data-testid="hazard-grid">
      {hazards.map((hazard) => (
        <HazardCard
          key={hazard.slug}
          hazard={hazard}
          onOpenHazard={onOpenHazard}
          geoState={geoState}
          geoDistrict={geoDistrict}
        />
      ))}
    </div>
  );
}
