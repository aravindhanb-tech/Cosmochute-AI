"use client";

export function ToolAppIcon({ id, size = 18 }: { id: string; size?: number }) {
  if (id === "m365") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <rect x="2" y="2" width="9" height="9" rx="1.5" fill="#F25022" />
        <rect x="13" y="2" width="9" height="9" rx="1.5" fill="#7FBA00" />
        <rect x="2" y="13" width="9" height="9" rx="1.5" fill="#00A4EF" />
        <rect x="13" y="13" width="9" height="9" rx="1.5" fill="#FFB900" />
      </svg>
    );
  }
  if (id === "teams") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <circle cx="17.5" cy="7" r="2.5" fill="#7B83EB" />
        <path d="M16 10.5h4a1.5 1.5 0 0 1 1.5 1.5v4.2a2.8 2.8 0 0 1-5.5 0v-5.7Z" fill="#505AC9" />
        <circle cx="11" cy="6.2" r="2.8" fill="#505AC9" />
        <rect x="2.5" y="9" width="11" height="11" rx="2.4" fill="#4B53BC" />
        <path d="M5.5 12h5v1.5h-1.7v4.5H7.2v-4.5H5.5V12Z" fill="#FFFFFF" />
      </svg>
    );
  }
  if (id === "waypoint") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <rect x="2" y="2" width="20" height="20" rx="5" fill="#0F766E" />
        <path
          d="M12 5.5c-2.9 0-5.2 2.3-5.2 5.1 0 3.7 5.2 8.4 5.2 8.4s5.2-4.7 5.2-8.4c0-2.8-2.3-5.1-5.2-5.1Zm0 7.1a2 2 0 1 1 0-4 2 2 0 0 1 0 4Z"
          fill="#FFFFFF"
        />
      </svg>
    );
  }
  if (id === "gitlab") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <path d="m12 20.8 3.7-11.3H8.3L12 20.8Z" fill="#E24329" />
        <path d="M12 20.8 8.3 9.5H3.1L12 20.8Z" fill="#FC6D26" />
        <path d="m3.1 9.5-1.1 3.4a.8.8 0 0 0 .3.9L12 20.8 3.1 9.5Z" fill="#FCA326" />
        <path d="M3.1 9.5h5.2L6.1 2.8a.4.4 0 0 0-.8 0L3.1 9.5Z" fill="#E24329" />
        <path d="M12 20.8 15.7 9.5h5.2L12 20.8Z" fill="#FC6D26" />
        <path d="m20.9 9.5 1.1 3.4a.8.8 0 0 1-.3.9L12 20.8 20.9 9.5Z" fill="#FCA326" />
        <path d="M20.9 9.5h-5.2l2.2-6.7a.4.4 0 0 1 .8 0l2.2 6.7Z" fill="#E24329" />
      </svg>
    );
  }
  if (id === "ai" || id === "shield") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" style={{ flexShrink: 0 }}>
        <rect x="2" y="2" width="20" height="20" rx="5" fill="#D97757" />
        <path
          d="M12 6.2 13.7 10.3 17.8 12 13.7 13.7 12 17.8 10.3 13.7 6.2 12 10.3 10.3 12 6.2Z"
          fill="#FFFFFF"
        />
      </svg>
    );
  }
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
      <rect x="4" y="4" width="16" height="16" rx="4" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  );
}

export function CloseIcon({ size = 16 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <line x1="18" y1="6" x2="6" y2="18" />
      <line x1="6" y1="6" x2="18" y2="18" />
    </svg>
  );
}
