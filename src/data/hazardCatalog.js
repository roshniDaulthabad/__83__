export const HAZARD_CATALOG = [
  {
    slug: 'heatwave',
    hazardType: 'Heatwave',
    shortCode: 'HW',
    category: 'Meteorological',
    mandateRef: 'NDMA Heat Wave Guidelines / IMD Criteria',
    summary:
      'Extreme ambient temperature and Wet-Bulb Globe Temperature (WBGT) stress monitoring across Indian meteorological subdivisions, with locally calibrated thermal modelling for Yamnampet and multi-city Open-Meteo telemetry.',
    currentCapabilities:
      'Live multi-city surface weather telemetry (Open-Meteo), IMD CAP heat advisories when active, WBGT physiological heat-stress estimation, 1-day ML thermal correction, and 3-day hybrid multi-step projection.',
    forecastCapabilities:
      'Short-range 1-to-3 day heat outlook is active. Local Ridge/Linear ML bias adjustment is validated solely on Yamnampet, Ghatkesar telemetry; other Indian cities display direct meteorological readings with explicit calibration scope.',
    forecastSupported: true,
    limitations:
      'Machine-learning temperature corrections trained on Yamnampet micro-climate data are NOT locally re-calibrated for Ahmedabad, Jaipur, New Delhi, Bhubaneswar, Chennai, or Patna. Micro-scale urban heat island variation requires local IMD station confirmation.',
    observedImpactGuidance:
      'Tracks reported extreme temperature exceedance advisories, occupational outdoor exposure stress indices (WBGT), and confirmed heatwave alerts ingested from authoritative feeds.',
    potentialImpactGuidance:
      'Elevated risk to outdoor workers, elderly citizens, dense urban settlements without cooling access, agricultural labourers, and peak electricity distribution feeders during afternoon maxima.',
    preventionPhases: {
      longTerm: [
        'Adopt Municipal Heat Action Plans (HAPs) aligned with NDMA urban cooling guidelines.',
        'Expand cool-roof coating programs, shaded transit corridors, and urban green cover.',
        'Upgrade Primary Health Centres with cold-water immersion and ORS stock before March.',
      ],
      before: [
        'Pre-position drinking water kiosks (pyaus) and ORS corners at bus stands and labour chowks.',
        'Shift municipal sanitation, construction, and agricultural work schedules to early morning or late evening.',
        'Issue heatwave thresholds (Yellow/Orange/Red) to hospitals, schools, and power utilities.',
      ],
      during: [
        'Restrict outdoor physical exertion between 12:00 and 16:00 IST during Orange/Red advisories.',
        'Activate designated public cooling centres and distribute ORS packs via mobile medical vans.',
        'Enforce mandatory shade and hydration breaks at worksites under Heat Stress SOPs.',
      ],
      after: [
        'Audit suspected heat-stroke admissions and mortality reports with State Health Directorate.',
        'Replenish municipal hydration stocks and power transformer cooling reserves before subsequent spells.',
        'Review district compliance logs to calibrate threshold triggers for the next heat spell.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-HW-01',
        title: 'Reschedule Outdoor Municipal & MGNREGA Work Hours',
        purpose: 'Eliminate peak solar exposure between 12:00 and 15:30 IST during Heatwave alerts.',
        department: 'District Collectorate / Revenue',
        priority: 'High',
      },
      {
        code: 'REC-HW-02',
        title: 'Operationalize Cooling Shelters & Public Drinking Water Points',
        purpose: 'Ensure rapid thermal relief and ORS access in high-footfall markets and transit hubs.',
        department: 'Health & Medical Services',
        priority: 'High',
      },
      {
        code: 'REC-HW-03',
        title: 'Place Heatstroke Wards & 108 Ambulances on Priority Readiness',
        purpose: 'Prepare cold packs, IV fluids, and ice-bath protocols in district hospitals.',
        department: 'Health & Medical Services',
        priority: 'Critical',
      },
    ],
  },
  {
    slug: 'flood',
    hazardType: 'Flood',
    shortCode: 'FL',
    category: 'Hydrological',
    mandateRef: 'NDMA Flood Management / CWC River Forecasting',
    summary:
      'Riverine overflow, urban stormwater inundation, dam release coordination, and embankment breach situational awareness built on verified CAP and hydrologic sources.',
    currentCapabilities:
      'Ingests IMD/NDMA SACHET CAP flood & heavy-rainfall warnings and NASA EONET flood polygons/coordinates when configured and enabled.',
    forecastCapabilities:
      'Basin-specific flood wave forecasts require Central Water Commission (CWC) gauge hydrographs. Until direct CWC API credentials/feeds are configured, only CAP warning valid-until windows are displayed.',
    forecastSupported: false,
    limitations:
      'Point rainfall totals alone do not capture upstream reservoir discharges, local drainage blockages, or embankment breach timing. District authorities must cross-verify with CWC level gauges and state irrigation control rooms.',
    observedImpactGuidance:
      'Captures active Flood / Heavy Rain alerts, road submergence field reports, and verified inundation advisories linked to state disaster incidents.',
    potentialImpactGuidance:
      'Low-lying wards, riverine char/floodplain villages, rural road culverts, electrical substations, and standing Kharif crops along notified river basins.',
    preventionPhases: {
      longTerm: [
        'Desilt storm drains, urban nullahs, and check-dams prior to monsoon onset.',
        'Enforce floodplain zoning and protect natural wetlands serving as stormwater retention basins.',
        'Maintain mapped emergency boat moorings and elevated community flood shelters.',
      ],
      before: [
        'Clear choked arterial drains and inspect sluice gates, pumping stations, and backup generators.',
        'Stock relief shelters with dry rations, chlorine tablets, snake-bite anti-venom, and life jackets.',
        'Establish 24x7 telemetry coordination with upstream reservoir authorities on rule-curve releases.',
      ],
      during: [
        'Evacuate vulnerable riverbank settlements ahead of controlled dam releases or danger-mark breaches.',
        'Isolate submerged transformers and restrict traffic across flooded causeways and bridges.',
        'Deploy SDRF/NDRF motorboats for stranded residents and prioritize potable water supply.',
      ],
      after: [
        'Conduct structural safety checks on bridges, rural houses, and school buildings before re-occupancy.',
        'Deploy rapid medical teams for leptospirosis, cholera, and vector-borne disease surveillance.',
        'Document crop, livestock, and public infrastructure losses for SDRF/NDRF relief assessment.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-FL-01',
        title: 'Pre-Position SDRF Motorboats & Dewatering Pumps',
        purpose: 'Cut response time to waterlogged urban wards and marooned riverine habitations.',
        department: 'SDRF / Civil Defence',
        priority: 'Critical',
      },
      {
        code: 'REC-FL-02',
        title: 'Verify Upstream Reservoir Discharge Coordination',
        purpose: 'Ensure 6-to-12 hour downstream public warning ahead of spillway gate opening.',
        department: 'Irrigation / Water Resources',
        priority: 'High',
      },
      {
        code: 'REC-FL-03',
        title: 'Activate Flood Relief Camps & Potable Water Chlorination',
        purpose: 'Protect displaced families from water-borne disease outbreaks.',
        department: 'District Collectorate / Revenue',
        priority: 'High',
      },
    ],
  },
  {
    slug: 'cyclone',
    hazardType: 'Cyclone',
    shortCode: 'CY',
    category: 'Meteorological',
    mandateRef: 'IMD Cyclone Warning Division / NDMA',
    summary:
      'Bay of Bengal and Arabian Sea tropical cyclone tracking, coastal gale-force wind alerts, and storm surge coastal evacuation coordination.',
    currentCapabilities:
      'Monitors IMD SACHET CAP cyclone/depression warnings and multi-source coastal incidents when feeds are enabled.',
    forecastCapabilities:
      'Official cyclone track, cone of uncertainty, and storm-surge height guidance are issued exclusively by IMD RSMC New Delhi; KAVACH renders valid warning windows without extrapolating tracks independently.',
    forecastSupported: false,
    limitations:
      'Does not independently run numerical tropical cyclone track models. Coastal surge impact depends heavily on astronomical tide phase and coastal bathymetry verified by IMD and INCOIS.',
    observedImpactGuidance:
      'Tracks active cyclone watch/alert bulletins, coastal wind warnings, harbour signal escalations, and confirmed coastal infrastructure disruptions.',
    potentialImpactGuidance:
      'Coastal fishing fleets, kutcha housing, coastal power transmission poles, telecom towers, aquaculture ponds, and port operations within coastal talukas.',
    preventionPhases: {
      longTerm: [
        'Audit structural readiness of Multipurpose Cyclone Shelters (MPCS) across coastal districts.',
        'Expand underground power cabling and resilient wind-rated telecom towers in high-risk zones.',
        'Restore coastal shelterbelt plantations and mangrove buffers against storm surge.',
      ],
      before: [
        'Enforce total suspension of marine fishing and verify all fishing vessels have returned to harbour.',
        'Evacuate residents from storm-surge inundation belts to inspected MPCS shelters.',
        'Pre-position chainsaw squads, diesel generators, mobile cell-on-wheels, and fuel tankers.',
      ],
      during: [
        'Keep coastal highways closed to non-emergency transit during landfall window.',
        'Pre-emptively de-energize vulnerable overhead LT/HT feeders to prevent electrocution hazards.',
        'Maintain emergency VHF/satellite links between coastal block control rooms and State EOC.',
      ],
      after: [
        'Clear fallen trees and snapped power lines along hospital and relief corridors first.',
        'Restore telecommunication and safe drinking water before opening non-essential transit.',
        'Conduct joint damage surveys of boats, nets, horticulture, and coastal embankments.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-CY-01',
        title: 'Issue Harbour Signal & Return-to-Port Directive for Fishermen',
        purpose: 'Prevent offshore loss of life prior to cyclonic circulation intensification.',
        department: 'District Collectorate / Revenue',
        priority: 'Critical',
      },
      {
        code: 'REC-CY-02',
        title: 'Stock & Open Multipurpose Cyclone Shelters',
        purpose: 'Ready generator power, dry food, sanitation, and medical kits for evacuees.',
        department: 'Municipal / Urban Local Body',
        priority: 'High',
      },
      {
        code: 'REC-CY-03',
        title: 'Stage Telecom & Grid Restoration Teams Outside Landfall Core',
        purpose: 'Accelerate post-landfall hospital, water-plant, and feeder restoration.',
        department: 'State Disaster Response Force',
        priority: 'High',
      },
    ],
  },
  {
    slug: 'earthquake',
    hazardType: 'Earthquake',
    shortCode: 'EQ',
    category: 'Geophysical',
    mandateRef: 'NCS India / USGS / NDMA Seismic Zones II–V',
    summary:
      'Near-real-time seismic event monitoring across India and bordering Himalayan/Andaman tectonic belts using verified seismic telemetry.',
    currentCapabilities:
      'Connects live to USGS FDSN Event API filtered to Indian landmass and maritime boundaries (plus NCS telemetry when configured) with magnitude, depth, coordinates, and India ADM1/ADM2 spatial resolution.',
    forecastCapabilities:
      'NOT SUPPORTED — Scientific consensus confirms no reliable method exists to predict exact date, time, or magnitude of earthquakes ahead of rupture. KAVACH never fabricates earthquake predictions.',
    forecastSupported: false,
    limitations:
      'Seismic hazard mapping and building vulnerability depend on local soil liquefaction profiles and BIS IS-1893 compliance rather than magnitude alone. Felt intensity requires ground shaking validation (MMI / ShakeMap).',
    observedImpactGuidance:
      'Displays verified recorded seismic events (magnitude, depth, epicentre coordinates, timestamp) and any correlated field damage reports.',
    potentialImpactGuidance:
      'Unreinforced masonry buildings in Seismic Zones IV & V (Himalayan arc, Northeast, Kutch, Andaman), heritage structures, bridges, dams, and hillside slopes susceptible to co-seismic landslides.',
    preventionPhases: {
      longTerm: [
        'Enforce BIS IS-1893 & IS-13920 seismic design codes strictly on all new public and private builds.',
        'Retro-fit priority lifelines: district hospitals, fire stations, schools, and water towers.',
        'Conduct annual community Drop-Cover-Hold drills across Seismic Zones IV and V.',
      ],
      before: [
        'Anchor heavy hospital equipment, gas cylinders, and server racks against lateral shaking.',
        'Maintain Urban Search & Rescue (USAR) cutting/shoring tool caches in municipal depots.',
        'Establish rapid structural engineering inspection teams ready for post-event triage.',
      ],
      during: [
        'Execute Drop, Cover, and Hold On indoors; move to open ground away from power lines if outdoors.',
        'Automatically trigger coastal tsunami watch protocol for shallow offshore events >= M6.5.',
        'Avoid elevators and check gas lines/substations for secondary fire triggers.',
      ],
      after: [
        'Inspect structural columns and masonry walls before re-entering hospitals or multi-storey buildings; stay alert for aftershocks.',
        'Deploy USAR canine/acoustic search teams and establish triage centres in open parks.',
        'Verify dam spillway safety and rail/bridge alignment before resuming high-speed transit.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-EQ-01',
        title: 'Rapid Lifeline Infrastructure Inspection (Hospitals, Dams, Bridges)',
        purpose: 'Verify structural safety following >= M4.5 felt seismic events in Zones III–V.',
        department: 'Public Works Department (PWD)',
        priority: 'Critical',
      },
      {
        code: 'REC-EQ-02',
        title: 'Stage Urban Search & Rescue (USAR) & Trauma Kits',
        purpose: 'Ensure rapid extrication and crush-injury medical stabilization in affected districts.',
        department: 'Fire & Emergency Services',
        priority: 'Critical',
      },
      {
        code: 'REC-EQ-03',
        title: 'Audit Priority Schools & Public Buildings for Seismic Compliance',
        purpose: 'Address non-engineered masonry vulnerabilities before future tremors.',
        department: 'District Collectorate / Revenue',
        priority: 'Moderate',
      },
    ],
  },
  {
    slug: 'landslide',
    hazardType: 'Landslide',
    shortCode: 'LS',
    category: 'Geophysical / Hydrological',
    mandateRef: 'GSI Landslide Warning / NDMA Hill Hazards',
    summary:
      'Slope instability, debris flow, and hill-corridor blockade awareness covering Himalayan states, Northeast hills, and Western Ghats districts.',
    currentCapabilities:
      'Ingests SACHET CAP landslide advisories and NASA EONET natural landslide events when enabled, supplemented by verified field reports.',
    forecastCapabilities:
      'Site-specific rainfall-threshold landslide forecasts require Geological Survey of India (GSI) regional NLFC feeds. Until GSI feed integration is configured, KAVACH surfaces active warnings without synthetic slope stability scores.',
    forecastSupported: false,
    limitations:
      'Localized slope failures along cut hill roads frequently occur below regional rainfall alarm thresholds due to drainage seepage or unscientific slope cutting.',
    observedImpactGuidance:
      'Records active landslide alerts, blocked National/State Highway stretches, and field assessments reported by hill district responders.',
    potentialImpactGuidance:
      'Hillside settlements below steep road cuts, mountain highways, pilgrimage/tourist corridors, small hydro intakes, and tea/coffee estate labour lines.',
    preventionPhases: {
      longTerm: [
        'Construct lined catch-water drains, gabion retaining walls, and bio-engineered vegetative slope protection.',
        'Restrict unregulated construction and vertical slope cutting on high-susceptibility GSI polygons.',
        'Map alternative bypass routes for isolated mountain valleys.',
      ],
      before: [
        'Clear hillside culverts and check tension cracks or tilted trees along critical corridors.',
        'Stage earthmovers (JCBs/excavators) at vulnerable highway kilometre markers before monsoon storms.',
        'Pre-identify safe valley schools/community halls for temporary relocation.',
      ],
      during: [
        'Halt night traffic along vulnerable ghat sections during sustained heavy rainfall warnings.',
        'Evacuate settlements showing ground cracking, muddy spring surges, or rumbling sounds immediately.',
        'Maintain satellite/wireless links where road cuts also sever fibre optic cables.',
      ],
      after: [
        'Stabilize toe failure zones before clearing full debris to avoid secondary progressive slides.',
        'Deploy geotechnical assessment teams before reopening damaged hill roads or reopening houses.',
        'Provide temporary rations and medical air-bridges if road restoration exceeds 48 hours.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-LS-01',
        title: 'Pre-Position Highway Clearance Excavators Along Ghat Corridors',
        purpose: 'Restore emergency ambulance and supply access rapidly after debris flows.',
        department: 'Public Works Department (PWD)',
        priority: 'High',
      },
      {
        code: 'REC-LS-02',
        title: 'Evacuate High-Susceptibility Slope Habitations During Red Rain Alerts',
        purpose: 'Eliminate overnight casualty risk when cumulative antecedent rainfall saturates soil.',
        department: 'District Collectorate / Revenue',
        priority: 'Critical',
      },
      {
        code: 'REC-LS-03',
        title: 'Conduct Post-Monsoon Culvert & Retaining Wall Audits',
        purpose: 'Identify destabilized slopes along district roads prior to next storm cycle.',
        department: 'Public Works Department (PWD)',
        priority: 'Moderate',
      },
    ],
  },
  {
    slug: 'drought',
    hazardType: 'Drought',
    shortCode: 'DR',
    category: 'Climatological',
    mandateRef: 'NDMA Drought Manual / Mahalanobis NCFC / IMD',
    summary:
      'Slow-onset meteorological, hydrological, and agricultural moisture-deficit tracking for rural livelihoods, drinking-water security, and fodder management.',
    currentCapabilities:
      'Monitors SACHET/official drought notifications and NASA EONET anomalies when active; displays honest unavailability state where dedicated soil-moisture/NDVI feeds are unconfigured.',
    forecastCapabilities:
      'Seasonal monsoon and SPI drought progression relies on IMD Extended Range Forecasts and MNCFC crop-condition bulletins (not yet connected via automated API).',
    forecastSupported: false,
    limitations:
      'Drought declaration in India follows multi-indicator mandatory triggers (rainfall deficit, NDVI/VCI, soil moisture, reservoir storage, groundwater depth). Single-point weather checks are insufficient for declaration.',
    observedImpactGuidance:
      'Tracks formally notified drought/dry-spell alerts, water-tanker demand escalations, and verified rural distress reports.',
    potentialImpactGuidance:
      'Rain-fed Kharif/Rabi smallholder farmers, rural drinking water schemes, livestock fodder availability, and groundwater-dependent peri-urban colonies.',
    preventionPhases: {
      longTerm: [
        'Expand watershed check-dams, farm ponds, micro-irrigation (drip/sprinkler), and drought-tolerant millets.',
        'Rehabilitate village tanks and recharge defunct borewells prior to dry summer quarters.',
        'Maintain buffer fodder banks and block-level water budgeting plans.',
      ],
      before: [
        'Monitor reservoir dead-storage margins and ban non-essential water extraction in stressed blocks.',
        'Identify water-stressed habitations needing scheduled tanker rosters before April.',
        'Verify crop-insurance enrolment (PMFBY) and wage-employment shelf of works under MGNREGA.',
      ],
      during: [
        'Prioritize drinking water over irrigation/industrial withdrawals and deploy GPS-tracked water tankers.',
        'Open fodder camps (gaushalas) and waive distress transport surcharges for fodder movement.',
        'Expand guaranteed rural wage days and mid-day meal continuity in affected talukas.',
      ],
      after: [
        'Disburse input subsidies and insurance claims promptly based on transparent crop-cutting experiments.',
        'Conduct post-drought aquifer recovery monitoring and repair over-stressed handpumps.',
        'Document block-level vulnerability shifts to guide watershed investments.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-DR-01',
        title: 'Deploy Drinking-Water Tanker Roster & Borewell Rehabilitation',
        purpose: 'Guarantee minimum 40–55 LPCD safe drinking water in tail-end rural habitations.',
        department: 'District Collectorate / Revenue',
        priority: 'High',
      },
      {
        code: 'REC-DR-02',
        title: 'Activate Block Fodder Depots & Veterinary Support',
        purpose: 'Prevent distress livestock sales during prolonged dry spells.',
        department: 'Agriculture & Rural Development',
        priority: 'High',
      },
      {
        code: 'REC-DR-03',
        title: 'Prioritize Water-Conservation Public Works Under Employment Schemes',
        purpose: 'Sustain household rural income while creating permanent recharge assets.',
        department: 'District Collectorate / Revenue',
        priority: 'Moderate',
      },
    ],
  },
  {
    slug: 'forest-fire',
    hazardType: 'Forest Fire',
    shortCode: 'FF',
    category: 'Environmental / Wildfire',
    mandateRef: 'Forest Survey of India (FSI) SNPP-VIIRS / NDMA',
    summary:
      'Active thermal fire-spot awareness and dry-season wildfire coordination across Himalayan pine belts, Central Indian deciduous forests, and Western Ghats.',
    currentCapabilities:
      'Tracks NASA EONET wildfire events and CAP fire advisories when enabled; FSI/MODIS direct thermal hotspot feed can be registered as a dedicated configured source.',
    forecastCapabilities:
      'Fire Weather Index (FWI) forecasts require dedicated dry-fuel moisture and wind-shear integration; direct FSI fire-alert SMS/API integration is marked unconfigured until connected.',
    forecastSupported: false,
    limitations:
      'Satellite thermal detections can be obscured by dense canopy or cloud cover and do not separate controlled agricultural stubble burns from forest crown fires without ground ranger verification.',
    observedImpactGuidance:
      'Displays verified wildfire incident coordinates, heat-spot advisories, and forest-fringe evacuation notices reported by authorities.',
    potentialImpactGuidance:
      'Forest-fringe villages, pine/bamboo timber reserves, wildlife sanctuaries, highway visibility, and high-voltage forest transmission corridors.',
    preventionPhases: {
      longTerm: [
        'Clear and maintain network firelines (fuel breaks) ahead of the February–May dry fire season.',
        'Conduct controlled winter litter burning and pine-needle biomass removal through Van Panchayats.',
        'Install forest watchtowers, water-storage ponds, and community rapid-response volunteer crews.',
      ],
      before: [
        'Issue fire-ban advisories prohibiting agricultural residue burning near reserved forest boundaries.',
        'Equip beat guards with fire beaters, backpack mist sprayers, protective gear, and GPS radios.',
        'Pre-position high-capacity water tenders near vulnerable urban-forest interface zones.',
      ],
      during: [
        'Attack spot fires early using beat-crew counter-firing and cleared firelines before crown spread.',
        'Evacuate forest-fringe hamlets and close smoke-blanketed hill roads to prevent accidents.',
        'Coordinate aerial firefighting / Bambi-bucket sorties only for inaccessible ridge infernos.',
      ],
      after: [
        'Maintain cold-trailing patrols for 48 hours to prevent subterranean root re-ignition.',
        'Assess burned biodiversity compartments, timber damage, and wildlife injury triage.',
        'Investigate ignition causes with local communities to calibrate next-season fireline plans.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-FF-01',
        title: 'Verify Pre-Season Fireline Clearance & Pine-Needle Removal',
        purpose: 'Break continuous dry surface fuel beds prior to peak pre-monsoon dryness.',
        department: 'Forest & Wildlife Department',
        priority: 'High',
      },
      {
        code: 'REC-FF-02',
        title: 'Equip Beat Fire Watchers with Backpack Sprayers & VHF Links',
        purpose: 'Enable rapid initial attack within 30–60 minutes of thermal spot confirmation.',
        department: 'Fire & Emergency Services',
        priority: 'High',
      },
      {
        code: 'REC-FF-03',
        title: 'Protect Urban-Forest Interface Villages & Power Corridors',
        purpose: 'Establish perimeter wet-lines when dry winds exceed 25 km/h near active blazes.',
        department: 'Fire & Emergency Services',
        priority: 'Critical',
      },
    ],
  },
  {
    slug: 'severe-storm',
    hazardType: 'Severe Storm',
    shortCode: 'SS',
    category: 'Meteorological',
    mandateRef: 'IMD Thunderstorm / Lightning / Kalbaisakhi / Dust Storm SOP',
    summary:
      'Convective thunderstorms, cloud-to-ground lightning clusters, hailstorms, Nor’westers (Kalbaisakhi), and high-wind squall advisories.',
    currentCapabilities:
      'Captures IMD SACHET CAP thunderstorm/lightning/squall nowcasts and NASA EONET storm events when enabled.',
    forecastCapabilities:
      'Thunderstorm and lightning nowcasts typically hold only 2–3 hours validity via Doppler radar. Longer-range multi-day point predictions are intentionally withheld where unsupported.',
    forecastSupported: false,
    limitations:
      'Convective cells develop and decay rapidly between districts; Doppler radar reflectivity and Damini lightning density feeds remain primary authoritative sources.',
    observedImpactGuidance:
      'Tracks issued thunderstorm/lightning warnings, hailstorm damage reports, and downed overhead feeder disruptions.',
    potentialImpactGuidance:
      'Agricultural field workers exposed to lightning, ripe standing crops during hailstorms, tin-roofed sheds, overhead 11kV feeders, and aviation/rail overhead traction.',
    preventionPhases: {
      longTerm: [
        'Install lightning arrestors on rural schools, panchayat bhavans, and livestock shelters.',
        'Promote IMD/IITM Damini lightning awareness campaigns in lightning-prone eastern/central districts.',
        'Trim weak roadside avenue trees prior to pre-monsoon Kalbaisakhi season.',
      ],
      before: [
        'Relay short-lead 2–3 hour CAP nowcasts immediately to gram panchayats via sirens/bulk SMS.',
        'Alert rail traction, airport ground operations, and discom line maintenance teams.',
        'Advise brick-kiln and construction workers to cease work at tall open structures.',
      ],
      during: [
        'Enforce "Wait 30 minutes after last thunder" indoor shelter rule; never shelter under isolated trees.',
        'Dispatch line-restoration crews only after lightning density drops cleanly below risk radius.',
        'Stabilize temporary medical tents and outdoor relief canopies against squall gusts.',
      ],
      after: [
        'Clear downed trees and energized snapped conductors safely with discom isolation confirmation.',
        'Initiate rapid crop/hailstorm damage verification and lightning casualty ex-gratia processing.',
        'Inspect substation surge arrestors before full feeder re-energization.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-SS-01',
        title: 'Relay 2-Hour Lightning Nowcasts to Panchayats & Outdoor Work Crews',
        purpose: 'Reduce fatalities among open-field agricultural and construction workers.',
        department: 'District Collectorate / Revenue',
        priority: 'Critical',
      },
      {
        code: 'REC-SS-02',
        title: 'Install & Inspect Lightning Arrestors on Schools & Public Shelters',
        purpose: 'Provide verified grounded shelter points in high lightning-density blocks.',
        department: 'Public Works Department (PWD)',
        priority: 'High',
      },
      {
        code: 'REC-SS-03',
        title: 'Ready Discom Quick-Response Feeder Repair Teams',
        purpose: 'Isolate downed lines fast and restore hospital electricity after squalls.',
        department: 'Municipal / Urban Local Body',
        priority: 'Moderate',
      },
    ],
  },
  {
    slug: 'tsunami',
    hazardType: 'Tsunami',
    shortCode: 'TS',
    category: 'Oceanic / Geophysical',
    mandateRef: 'INCOIS Indian Tsunami Early Warning Centre (ITEWC)',
    summary:
      'Oceanic tsunami watch, alert, and warning coordination across Indian mainland east/west coasts, Andaman & Nicobar, and Lakshadweep islands.',
    currentCapabilities:
      'Monitors SACHET CAP tsunami bulletins and correlates large offshore >= M6.5 earthquakes from USGS/NCS seismic feeds.',
    forecastCapabilities:
      'Wave arrival times and run-up alerts are generated solely by INCOIS ITEWC Hyderabad using deep-ocean BPR buoys and tide gauges. Direct INCOIS CAP webhook registration governs live status.',
    forecastSupported: false,
    limitations:
      'An offshore earthquake magnitude alert alone does not confirm tsunami generation; non-tsunamigenic strike-slip earthquakes must only be escalated or cancelled following INCOIS ITEWC ocean-buoy confirmation.',
    observedImpactGuidance:
      'Displays verified offshore seismic triggers, INCOIS-sourced tsunami advisories (when received), and coastal evacuation statuses.',
    potentialImpactGuidance:
      'Ports, fishing harbours, low-elevation coastal panchayats, Andaman & Nicobar coastal jetties, tourism beaches, and coastal highways within 1 km of high-tide line.',
    preventionPhases: {
      longTerm: [
        'Maintain Tsunami Ready community recognition, evacuation route signages, and high-ground assembly zones.',
        'Protect coastal bioshields and inspect coastal siren towers monthly for battery/solar readiness.',
        'Conduct bi-annual IOWave multi-district evacuation drills with INCOIS and coastal police.',
      ],
      before: [
        'Maintain 24x7 redundant telemetry links between State EOC, Coastal Police, and INCOIS ITEWC.',
        'Keep coastal evacuation buses, marine harbour alerts, and school evacuation rosters verified.',
        'Pre-designate elevated inland medical staging grounds above expected run-up contours.',
      ],
      during: [
        'Trigger immediate vertical/inland evacuation upon INCOIS Tsunami Warning or strong prolonged coastal shaking.',
        'Move large commercial ships to deep water (>50m) if safe transit window allows; clear beaches completely.',
        'Never return to the shoreline after the first wave — subsequent waves often arrive hours later and higher.',
      ],
      after: [
        'Authorize coastal re-entry ONLY after formal INCOIS Tsunami All-Clear / Cancellation bulletin.',
        'Assess harbour breakwaters, desalination intakes, and submarine/coastal power cables before restart.',
        'Conduct unaccounted-vessel sweeps with Indian Coast Guard and Marine Police.',
      ],
    },
    recommendedActions: [
      {
        code: 'REC-TS-01',
        title: 'Test & Verify Coastal Siren Towers & Last-Mile Evacuation Signage',
        purpose: 'Ensure < 10-minute alert dissemination to high-density beaches and island jetties.',
        department: 'State Disaster Response Force',
        priority: 'Critical',
      },
      {
        code: 'REC-TS-02',
        title: 'Verify INCOIS Bulletin Direct Escalation Protocol with Coastal Police',
        purpose: 'Guarantee rapid beach clearing and harbour evacuation only on verified bulletins.',
        department: 'District Collectorate / Revenue',
        priority: 'Critical',
      },
      {
        code: 'REC-TS-03',
        title: 'Audit Inland High-Ground Assembly Points & Shelter Supplies',
        purpose: 'Maintain ready shelter capacity outside coastal inundation zones.',
        department: 'Municipal / Urban Local Body',
        priority: 'High',
      },
    ],
  },
];

export const HAZARD_BY_SLUG = Object.fromEntries(HAZARD_CATALOG.map((h) => [h.slug, h]));
export const HAZARD_BY_TYPE = Object.fromEntries(HAZARD_CATALOG.map((h) => [h.hazardType, h]));
