export default function HazardIcon({ slug, size = 22 }) {
  const props = {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: "1.8",
    strokeLinecap: "round",
    strokeLinejoin: "round",
    "aria-hidden": "true",
  };

  switch (slug) {
    case "heatwave":
      return (
        <svg {...props}>
          <path d="M12 3v10.5a3.5 3.5 0 1 1-4 0V5a2 2 0 1 1 4 0Z" />
          <circle cx="10" cy="16.5" r="1.4" fill="currentColor" stroke="none" />
          <path d="M17 5h3M17 9h4M17 13h3" />
        </svg>
      );
    case "flood":
      return (
        <svg {...props}>
          <path d="M3 15c2-1.6 4-1.6 6 0s4 1.6 6 0 4-1.6 6 0" />
          <path d="M3 19c2-1.6 4-1.6 6 0s4 1.6 6 0 4-1.6 6 0" />
          <path d="M8 10V6.5L12 4l4 2.5V10" />
          <path d="M6 10h12" />
        </svg>
      );
    case "cyclone":
      return (
        <svg {...props}>
          <circle cx="12" cy="12" r="3" />
          <path d="M12 3c4.5 0 7.5 3 8 7.2" />
          <path d="M12 21c-4.5 0-7.5-3-8-7.2" />
          <path d="M4.5 7.5C6.5 4.8 9.2 3.5 12 3" />
          <path d="M19.5 16.5c-2 2.7-4.7 4-7.5 4.5" />
        </svg>
      );
    case "earthquake":
      return (
        <svg {...props}>
          <path d="M2 13h4l2.2-6.5L11.5 18l3-9 2.3 4H22" />
          <path d="M3 20h18" strokeOpacity="0.4" />
        </svg>
      );
    case "landslide":
      return (
        <svg {...props}>
          <path d="M3 20 11 5l3 5 7 10H3Z" />
          <circle cx="16.5" cy="9.5" r="1.5" />
          <circle cx="19" cy="13.5" r="1.2" />
          <path d="M14 6.5 20 12" />
        </svg>
      );
    case "drought":
      return (
        <svg {...props}>
          <circle cx="12" cy="7" r="3" />
          <path d="M12 2v1M17 7h2M5 7h2M15.6 3.4l.7-.7M8.4 3.4l-.7-.7" />
          <path d="M3 17h18" />
          <path d="M6 17l2.5 4M12 17l-1.5 4M17.5 17l1.5 4" />
        </svg>
      );
    case "forest-fire":
      return (
        <svg {...props}>
          <path d="M12 3c2.5 3 4 5.3 4 8a4 4 0 1 1-8 0c0-1.8.8-3.4 2-4.8 0 1.4.8 2.3 1.7 2.8-.2-2 .3-4.1.3-6Z" />
          <path d="M5 20h14" />
        </svg>
      );
    case "severe-storm":
      return (
        <svg {...props}>
          <path d="M6 15h11a4 4 0 0 0 .6-7.9A5.5 5.5 0 0 0 7 6.5 4 4 0 0 0 6 15Z" />
          <path d="M13 15 10.5 19H14l-2 3" />
        </svg>
      );
    case "tsunami":
      return (
        <svg {...props}>
          <path d="M3 16c2-5 6.5-8 11.5-8 2.6 0 4.5 1.2 4.5 3 0 1.5-1.2 2.4-2.8 2.4-1.8 0-3-1.2-2.2-2.6" />
          <path d="M3 20c3-1.5 6-1.5 9 0s6 1.5 9 0" />
        </svg>
      );
    default:
      return (
        <svg {...props}>
          <circle cx="12" cy="12" r="8" />
          <path d="M12 8v5M12 16.5h.01" />
        </svg>
      );
  }
}
