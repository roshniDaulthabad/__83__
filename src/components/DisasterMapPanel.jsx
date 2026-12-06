import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { API_BASE } from "../authClient";

const INDIA_CENTER = [22.3511, 78.6677];
const INDIA_ZOOM = 5;

const HAZARDS = [
  "Heatwave",
  "Flood",
  "Cyclone",
  "Earthquake",
  "Landslide",
  "Drought",
  "Forest Fire",
  "Severe Storm",
  "Tsunami",
];

const SEVERITIES = ["Critical", "High", "Moderate", "Low"];
const CLASSIFICATIONS = ["LIVE", "DEMO", "HISTORICAL", "UNVERIFIED", "STALE"];

const SEVERITY_COLORS = {
  Critical: "#dc2626",
  High: "#ea580c",
  Moderate: "#d97706",
  Low: "#16a34a",
};

export default function DisasterMapPanel({
  session,
  onSelectLocationForWeather,
  syncTick = 0,
  geoState = "",
  geoDistrict = "",
  onChangeGeoScope,
}) {
  const mapContainerRef = useRef(null);
  const mapInstanceRef = useRef(null);
  const boundaryLayerRef = useRef(null);
  const markersLayerRef = useRef(null);

  const [events, setEvents] = useState([]);
  const [regions, setRegions] = useState([]);
  const [sources, setSources] = useState([]);
  const [stateBoundaries, setStateBoundaries] = useState(null);
  const [districtBoundaries, setDistrictBoundaries] = useState(null);
  const [showBoundaries, setShowBoundaries] = useState(true);
  const [freshness, setFreshness] = useState(null);
  const [totalCount, setTotalCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedEvent, setSelectedEvent] = useState(null);
  const [correlatedEvents, setCorrelatedEvents] = useState([]);

  const [hazardFilter, setHazardFilter] = useState("");
  const [severityFilter, setSeverityFilter] = useState("");
  const [internalStateFilter, setInternalStateFilter] = useState("");
  const [classificationFilter, setClassificationFilter] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [hoursFilter, setHoursFilter] = useState("");
  const [insideIndiaOnly, setInsideIndiaOnly] = useState(true);
  const [searchQuery, setSearchQuery] = useState("");

  const stateFilter = onChangeGeoScope ? geoState : (geoState || internalStateFilter);
  const districtFilter = geoDistrict || "";

  const stateOptions = useMemo(() => {
    const names = new Set();
    if (stateBoundaries?.features) {
      stateBoundaries.features.forEach((f) => {
        if (f?.properties?.name) names.add(f.properties.name);
      });
    }
    regions.forEach((r) => {
      if (r.state && r.state !== "India") names.add(r.state);
    });
    return Array.from(names).sort();
  }, [regions, stateBoundaries]);

  const queryUrl = useMemo(() => {
    const params = new URLSearchParams();
    params.set("page_size", "200");
    if (hazardFilter) params.set("hazard_type", hazardFilter);
    if (severityFilter) params.set("severity", severityFilter);
    if (stateFilter) params.set("state", stateFilter);
    if (districtFilter) params.set("district", districtFilter);
    if (classificationFilter) params.set("classification", classificationFilter);
    if (sourceFilter) params.set("source_id", sourceFilter);
    if (hoursFilter) params.set("hours", hoursFilter);
    if (insideIndiaOnly) params.set("inside_india_only", "true");
    if (searchQuery.trim()) params.set("q", searchQuery.trim());
    return `${API_BASE}/api/hazard-events?${params.toString()}`;
  }, [
    hazardFilter,
    severityFilter,
    stateFilter,
    districtFilter,
    classificationFilter,
    sourceFilter,
    hoursFilter,
    insideIndiaOnly,
    searchQuery,
  ]);

  const fetchMapData = useCallback(() => {
    let cancelled = false;
    fetch(queryUrl)
      .then(async (resp) => {
        const data = await resp.json();
        if (!resp.ok || !data?.success) {
          throw new Error(data?.error || `HTTP ${resp.status}`);
        }
        return data;
      })
      .then((data) => {
        if (!cancelled) {
          setEvents(data.events || []);
          setTotalCount(data.total || 0);
          setFreshness(data.freshness || null);
          setError("");
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err?.message || "Failed to load hazard events for GIS map.");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [queryUrl]);

  useEffect(() => {
    return fetchMapData();
  }, [fetchMapData, syncTick]);

  const inspectEventDetail = useCallback((ev) => {
    setSelectedEvent(ev);
    setCorrelatedEvents([]);
    if (!ev?.event_id) return;
    fetch(`${API_BASE}/api/hazard-events/${encodeURIComponent(ev.event_id)}`)
      .then((r) => r.json())
      .then((d) => {
        if (d?.success && d.event) {
          setSelectedEvent(d.event);
          setCorrelatedEvents(d.event.correlated_events || []);
        }
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      fetch(`${API_BASE}/api/regions`).then((r) => r.json()),
      fetch(`${API_BASE}/api/sources`).then((r) => r.json()),
      fetch(`${API_BASE}/api/boundaries/geojson?level=ADM1`).then((r) => r.json()),
    ])
      .then(([regData, srcData, bndData]) => {
        if (!cancelled) {
          if (regData?.success) setRegions(regData.regions || []);
          if (srcData?.success) setSources(srcData.sources || []);
          if (bndData?.success && Array.isArray(bndData.features)) setStateBoundaries(bndData);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    if (!stateFilter) {
      Promise.resolve().then(() => {
        if (!cancelled) setDistrictBoundaries(null);
      });
      return () => {
        cancelled = true;
      };
    }
    fetch(`${API_BASE}/api/boundaries/geojson?level=ADM2&state=${encodeURIComponent(stateFilter)}`)
      .then((r) => r.json())
      .then((d) => {
        if (!cancelled && d?.success && Array.isArray(d.features)) {
          setDistrictBoundaries(d);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [stateFilter]);

  // Initialize Leaflet map once
  useEffect(() => {
    if (!mapContainerRef.current || mapInstanceRef.current) return undefined;

    const map = L.map(mapContainerRef.current, {
      center: INDIA_CENTER,
      zoom: INDIA_ZOOM,
      minZoom: 4,
      maxZoom: 15,
    });

    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 18,
    }).addTo(map);

    const bndLayer = L.layerGroup().addTo(map);
    const layerGroup = L.layerGroup().addTo(map);
    mapInstanceRef.current = map;
    boundaryLayerRef.current = bndLayer;
    markersLayerRef.current = layerGroup;

    return () => {
      map.remove();
      mapInstanceRef.current = null;
      boundaryLayerRef.current = null;
      markersLayerRef.current = null;
    };
  }, []);

  // Render visible India State & selected-State District boundary polygons
  useEffect(() => {
    const map = mapInstanceRef.current;
    const bndLayer = boundaryLayerRef.current;
    if (!map || !bndLayer) return;

    bndLayer.clearLayers();
    if (!showBoundaries) return;

    if (stateBoundaries?.features?.length) {
      const geoLayer = L.geoJSON(stateBoundaries, {
        style: (feat) => {
          const isSelected =
            stateFilter &&
            String(feat?.properties?.name || "").toLowerCase() === stateFilter.toLowerCase();
          return {
            color: isSelected ? "#1d4ed8" : "#475569",
            weight: isSelected ? 2 : 1,
            opacity: isSelected ? 0.9 : 0.45,
            fillColor: isSelected ? "#3b82f6" : "#94a3b8",
            fillOpacity: isSelected ? 0.08 : 0.02,
          };
        },
        onEachFeature: (feat, layer) => {
          if (feat?.properties?.name) {
            layer.bindTooltip(`State/UT: ${feat.properties.name}`, { sticky: true });
          }
        },
      });
      geoLayer.addTo(bndLayer);
      if (stateFilter && !districtFilter) {
        const selectedFeatures = stateBoundaries.features.filter(
          (f) => String(f?.properties?.name || "").toLowerCase() === stateFilter.toLowerCase()
        );
        if (selectedFeatures.length > 0) {
          const bounds = L.geoJSON({ type: "FeatureCollection", features: selectedFeatures }).getBounds();
          if (bounds.isValid()) map.fitBounds(bounds.pad(0.15), { maxZoom: 8 });
        }
      }
    }

    if (districtBoundaries?.features?.length) {
      L.geoJSON(districtBoundaries, {
        style: (feat) => {
          const isSelectedDist =
            districtFilter &&
            String(feat?.properties?.name || "").toLowerCase() === districtFilter.toLowerCase();
          return {
            color: isSelectedDist ? "#18845b" : "#0f766e",
            weight: isSelectedDist ? 2.5 : 1.1,
            dashArray: isSelectedDist ? undefined : "3,3",
            opacity: isSelectedDist ? 0.95 : 0.65,
            fillColor: isSelectedDist ? "#18845b" : "#0f766e",
            fillOpacity: isSelectedDist ? 0.14 : 0.03,
          };
        },
        onEachFeature: (feat, layer) => {
          if (feat?.properties?.name) {
            layer.bindTooltip(`District: ${feat.properties.name}`, { sticky: true });
          }
        },
      }).addTo(bndLayer);

      if (districtFilter) {
        const selectedDistFeatures = districtBoundaries.features.filter(
          (f) => String(f?.properties?.name || "").toLowerCase() === districtFilter.toLowerCase()
        );
        if (selectedDistFeatures.length > 0) {
          const dBounds = L.geoJSON({
            type: "FeatureCollection",
            features: selectedDistFeatures,
          }).getBounds();
          if (dBounds.isValid()) map.fitBounds(dBounds.pad(0.22), { maxZoom: 10 });
        }
      }
    }

    if (!stateFilter && !districtFilter) {
      map.setView(INDIA_CENTER, INDIA_ZOOM);
    }
  }, [stateBoundaries, districtBoundaries, showBoundaries, stateFilter, districtFilter]);

  // Plot hazard markers whenever events or state filter changes
  useEffect(() => {
    const map = mapInstanceRef.current;
    const layer = markersLayerRef.current;
    if (!map || !layer) return;

    layer.clearLayers();
    const plottedCoords = [];

    events.forEach((ev) => {
      const lat = Number(ev.latitude);
      const lon = Number(ev.longitude);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;

      const color = SEVERITY_COLORS[ev.severity] || "#2563eb";
      const radius = ev.severity === "Critical" ? 10 : ev.severity === "High" ? 8 : 7;

      const marker = L.circleMarker([lat, lon], {
        radius,
        color: "#0f172a",
        weight: 1.5,
        fillColor: color,
        fillOpacity: ev.data_classification === "STALE" ? 0.45 : 0.88,
      });

      marker.on("click", () => {
        inspectEventDetail(ev);
      });

      marker.bindTooltip(
        `${ev.hazard_type} (${ev.severity}) — ${ev.state || ev.location_description}`,
        { direction: "top" }
      );

      marker.addTo(layer);
      plottedCoords.push([lat, lon]);
    });

    if (stateFilter && plottedCoords.length > 0 && !stateBoundaries?.features?.length) {
      map.fitBounds(L.latLngBounds(plottedCoords).pad(0.25), { maxZoom: 8 });
    }
  }, [events, stateFilter, stateBoundaries, inspectEventDetail]);

  const handleResetView = () => {
    setHazardFilter("");
    setSeverityFilter("");
    if (onChangeGeoScope) {
      onChangeGeoScope({ state: "", district: "" });
    } else {
      setInternalStateFilter("");
    }
    setClassificationFilter("");
    setSourceFilter("");
    setHoursFilter("");
    setSearchQuery("");
    if (mapInstanceRef.current) {
      mapInstanceRef.current.setView(INDIA_CENTER, INDIA_ZOOM);
    }
  };

  const mapHeading = districtFilter && stateFilter
    ? `${districtFilter}, ${stateFilter} — District Situation Map`
    : stateFilter
    ? `${stateFilter} — State Situation Map`
    : "India National Multi-Hazard Situation Map";

  return (
    <section className="ops-section">
      <div className="ops-card">
        <div className="ops-header-row">
          <div>
            <h3>{mapHeading}</h3>
            <p className="ops-subtitle">
              GeoBoundaries ADM1/ADM2 polygons overlaid with Leaflet event markers. Strictly scoped to{" "}
              <strong>{districtFilter && stateFilter ? `${districtFilter}, ${stateFilter}` : (stateFilter || "All India")}</strong>.
            </p>
          </div>
          <div className="ops-header-badges">
            <span className="ops-count-badge">{totalCount} Events in Scope</span>
            <button type="button" className="btn-ops-secondary" onClick={handleResetView}>
              Reset Map &amp; Scope
            </button>
          </div>
        </div>

        <div className="ops-filter-bar">
          <input
            type="text"
            className="ops-input"
            placeholder="Search hazard, area, state, authority..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          <select
            className="ops-select"
            value={hazardFilter}
            onChange={(e) => setHazardFilter(e.target.value)}
          >
            <option value="">All 9 Hazards</option>
            {HAZARDS.map((h) => (
              <option key={h} value={h}>
                {h}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value)}
          >
            <option value="">All Severities</option>
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={stateFilter}
            onChange={(e) => {
              const nextSt = e.target.value;
              if (onChangeGeoScope) {
                onChangeGeoScope({ state: nextSt, district: "" });
              } else {
                setInternalStateFilter(nextSt);
              }
            }}
          >
            <option value="">All States / UTs</option>
            {stateOptions.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={classificationFilter}
            onChange={(e) => setClassificationFilter(e.target.value)}
          >
            <option value="">All Classifications</option>
            {CLASSIFICATIONS.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value)}
          >
            <option value="">All Sources</option>
            {sources.map((src) => (
              <option key={src.source_id} value={src.source_id}>
                {src.source_id}
              </option>
            ))}
          </select>
          <select
            className="ops-select"
            value={hoursFilter}
            onChange={(e) => setHoursFilter(e.target.value)}
          >
            <option value="">Any Time</option>
            <option value="24">Last 24h</option>
            <option value="72">Last 72h</option>
            <option value="168">Last 7 Days</option>
          </select>
          <label className="ops-inline-check">
            <input
              type="checkbox"
              checked={insideIndiaOnly}
              onChange={(e) => setInsideIndiaOnly(e.target.checked)}
            />
            India Boundary Verified/Offshore Only
          </label>
          <label className="ops-inline-check">
            <input
              type="checkbox"
              checked={showBoundaries}
              onChange={(e) => setShowBoundaries(e.target.checked)}
            />
            Show State/District Boundaries
          </label>
        </div>

        <div className="gis-legend-row">
          {SEVERITIES.map((sev) => (
            <span key={sev} className="gis-legend-item">
              <span
                className="gis-legend-dot"
                style={{ backgroundColor: SEVERITY_COLORS[sev] }}
              />
              {sev}
            </span>
          ))}
          <span className="ops-muted">
            {loading
              ? "Loading map telemetry..."
              : events.length === 0
              ? "No hazard events currently match these filters. Run source ingestion in Data Source Health to populate LIVE feeds."
              : `Plotting ${events.filter((e) => Number.isFinite(Number(e.latitude))).length} geolocated markers`}
            {freshness?.server_time ? ` • Retrieved: ${freshness.server_time}` : ""}
          </span>
        </div>

        {error && <div className="ops-state-box ops-state-error">{error}</div>}

        <div className="gis-workspace-grid">
          <div className="gis-map-frame">
            <div ref={mapContainerRef} className="gis-leaflet-container" />
          </div>

          <div className="ops-detail-pane">
            {!selectedEvent && (
              <div className="ops-state-box">
                Click any marker on the India map or select an item below to inspect coordinates,
                issuing authority, source status, and expiration window.
                {events.length > 0 && (
                  <div className="gis-mini-list">
                    {events.slice(0, 8).map((ev) => (
                      <button
                        type="button"
                        key={ev.event_id}
                        className="ops-list-item"
                        onClick={() => {
                          inspectEventDetail(ev);
                          if (
                            mapInstanceRef.current &&
                            Number.isFinite(Number(ev.latitude)) &&
                            Number.isFinite(Number(ev.longitude))
                          ) {
                            mapInstanceRef.current.setView(
                              [Number(ev.latitude), Number(ev.longitude)],
                              7
                            );
                          }
                        }}
                      >
                        <div className="ops-item-top">
                          <span className="ops-hazard-tag">{ev.hazard_type}</span>
                          <span className="ops-id-tag">{ev.data_classification}</span>
                        </div>
                        <div className="ops-item-title">{ev.title}</div>
                        <div className="ops-item-meta">
                          <span>{ev.state || ev.location_description}</span>
                          <span>{ev.severity}</span>
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {selectedEvent && (
              <div className="ops-detail-content">
                <div className="ops-detail-header">
                  <div>
                    <div className="ops-item-badges">
                      <span className="ops-id-tag">{selectedEvent.source_id}</span>
                      <span className="ops-hazard-tag">{selectedEvent.hazard_type}</span>
                      <span className="demo-chip">{selectedEvent.data_classification}</span>
                    </div>
                    <h4>{selectedEvent.title}</h4>
                  </div>
                  <button
                    type="button"
                    className="btn-ops-secondary"
                    onClick={() => setSelectedEvent(null)}
                  >
                    Back to List
                  </button>
                </div>

                <p className="ops-description">{selectedEvent.description}</p>

                <div className="ops-kv-grid">
                  <div>
                    <span>Severity</span>
                    <strong>
                      {selectedEvent.severity} (Raw: {selectedEvent.original_severity})
                    </strong>
                  </div>
                  <div>
                    <span>Location / Area</span>
                    <strong>{selectedEvent.location_description}</strong>
                  </div>
                  <div>
                    <span>State / District</span>
                    <strong>
                      {selectedEvent.state || "National"}
                      {selectedEvent.district ? ` / ${selectedEvent.district}` : ""}
                    </strong>
                  </div>
                  <div>
                    <span>Coordinates</span>
                    <strong>
                      {selectedEvent.latitude != null
                        ? `${Number(selectedEvent.latitude).toFixed(3)}, ${Number(
                            selectedEvent.longitude
                          ).toFixed(3)}`
                        : "Not provided by source"}
                    </strong>
                  </div>
                  <div>
                    <span>Geo Verification</span>
                    <strong>{selectedEvent.geo_verification_status || "UNVERIFIED"}</strong>
                  </div>
                  <div>
                    <span>Issuing Authority</span>
                    <strong>{selectedEvent.issuing_authority}</strong>
                  </div>
                  <div>
                    <span>Published / Expires</span>
                    <strong>
                      {selectedEvent.published_at}
                      {selectedEvent.valid_until ? ` -> ${selectedEvent.valid_until}` : ""}
                    </strong>
                  </div>
                </div>

                {correlatedEvents.length > 0 && (
                  <div className="ops-history-block" style={{ marginTop: "10px" }}>
                    <h5>
                      Cross-Source Correlated Bulletins ({correlatedEvents.length} — Separate Records Kept Intact)
                    </h5>
                    <ul className="ops-compact-list">
                      {correlatedEvents.map((ce) => (
                        <li key={ce.event_id}>
                          <span>
                            <strong>{ce.source_id}</strong>: {ce.title} ({ce.severity})
                          </span>
                          <span>{ce.published_at}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {selectedEvent.source_url && (
                  <div className="ops-action-buttons" style={{ marginTop: "8px" }}>
                    <a
                      href={selectedEvent.source_url}
                      target="_blank"
                      rel="noreferrer"
                      className="btn-ops-secondary"
                    >
                      Open Source Feed
                    </a>
                    {onSelectLocationForWeather && selectedEvent.state === "Telangana" && (
                      <button
                        type="button"
                        className="btn-ops-secondary"
                        onClick={() => onSelectLocationForWeather("yamnampet-tg")}
                      >
                        Inspect Heatwave ML
                      </button>
                    )}
                    {session?.accessToken && (
                      <button
                        type="button"
                        className="btn-ops-secondary"
                        onClick={fetchMapData}
                      >
                        Refresh Feed View
                      </button>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
