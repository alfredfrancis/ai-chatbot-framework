import type { ReactNode } from "react";

function Svg({ children, size = 20 }: { children: ReactNode; size?: number }) {
  return (
    <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round">
      {children}
    </svg>
  );
}

const WAVE = "4.4,12 6.3,15.8 8.2,8.4 10.1,15.8 12,8.4 13.9,15.8 15.8,8.4 17.7,15.8 19.6,12";

/** The AI Chatbot Framework logo mark: a green ring holding a three-peak wave. */
export function Mark({ size = 26, live = false }: { size?: number; live?: boolean }) {
  return (
    <span className="mark">
      <svg aria-hidden="true" className={live ? "wave-live" : undefined} width={size} height={size} viewBox="0 0 24 24"
        fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round">
        <circle cx="12" cy="12" r="10.25" />
        <polyline points={WAVE} />
      </svg>
    </span>
  );
}

/** The logo's wave alone, speaking: a running tool step. */
export function Wave({ label }: { label: string }) {
  return (
    <svg role="img" aria-label={label} className="wave-live" width={16} height={16} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      <polyline points={WAVE} />
    </svg>
  );
}

export function Lockup({ size = 26 }: { size?: number }) {
  return <><Mark size={size} /><span className="wordmark">AI Chatbot Framework</span></>;
}

export const IconPlus = ({ size = 18 }: { size?: number }) => <Svg size={size}><path d="M12 5v14M5 12h14" /></Svg>;
export const IconSearch = () => <Svg size={18}><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></Svg>;
export const IconChat = () => <Svg><path d="M4 5h16v11H9l-5 4z" /></Svg>;
export const IconDrawer = () => <Svg><path d="M4 5h16v14H4z" /><path d="M4 13h5l1 2h4l1-2h5" /></Svg>;
export const IconSpark = ({ size = 20 }: { size?: number }) => <Svg size={size}><path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z" /></Svg>;
export const IconClock = () => <Svg><circle cx="12" cy="12" r="8" /><path d="M12 8v4l3 2" /></Svg>;
export const IconPlug = () => <Svg><path d="M9 7V3M15 7V3M7 7h10v4a5 5 0 0 1-10 0zM12 16v5" /></Svg>;
export const IconPeople = () => <Svg><circle cx="9" cy="8" r="3.25" /><path d="M3 19.5c.6-3.2 3-5 6-5s5.4 1.8 6 5M15.5 4.9a3.25 3.25 0 0 1 0 6.2M17.5 14.7c1.8.6 3.1 2.2 3.5 4.8" /></Svg>;
export const IconGear = () => <Svg size={18}><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" /></Svg>;
export const IconBell = () => <Svg size={18}><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" /><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" /></Svg>;
export const IconLogout = () => <Svg size={18}><path d="M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10" /></Svg>;
export const IconFolder = () => <svg aria-hidden="true" className="folder" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /></svg>;
export const IconPanel = () => <Svg size={18}><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M15 4v16" /></Svg>;
export const IconDownload = () => <Svg size={18}><path d="M12 4v11M7 10l5 5 5-5M5 20h14" /></Svg>;
export const IconFile = () => <Svg><path d="M6 3h9l4 4v14H6z" /><path d="M9 12h7M9 16h5" /></Svg>;
export const IconImage = () => <Svg><rect x="4" y="4" width="16" height="16" rx="2" /><path d="M4 16l5-5 4 4 3-3 4 4" /></Svg>;
export const IconArrowUp = () => <Svg size={18}><path d="M12 19V5M6 11l6-6 6 6" /></Svg>;
export const IconUploadSm = () => <Svg size={18}><path d="M12 16V4M7 9l5-5 5 5M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3" /></Svg>;
export const IconUpload = () => <Svg size={28}><path d="M12 16V4M7 9l5-5 5 5M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3" /></Svg>;
export const IconPaperclip = () => <Svg size={18}><path d="M20 11.5 12.2 19.3a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4L15 6.9" /></Svg>;
export const IconCheck = () => <Svg size={16}><path d="M5 12l5 5 9-10" /></Svg>;
export const IconChevron = () => <Svg size={14}><path d="M6 9l6 6 6-6" /></Svg>;
export const IconBack = () => <Svg size={18}><path d="M15 6l-6 6 6 6" /></Svg>;
export const IconCopy = () => <Svg size={18}><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3" /></Svg>;
export const IconExpand = () => <Svg size={18}><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" /></Svg>;
export const IconShrink = () => <Svg size={18}><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" /></Svg>;
export const IconRefresh = () => <Svg><path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7" /></Svg>;
export const IconX = () => <Svg size={16}><path d="M6 6l12 12M18 6 6 18" /></Svg>;
export const IconMenu = () => <Svg><path d="M4 7h16M4 12h16M4 17h16" /></Svg>;
export const IconApp = () => <Svg><rect x="4" y="4" width="7" height="7" rx="1.5" /><rect x="13" y="4" width="7" height="7" rx="1.5" /><rect x="4" y="13" width="7" height="7" rx="1.5" /><rect x="13" y="13" width="7" height="7" rx="1.5" /></Svg>;
/** The glyphs an app's app.json may name as its `icon` (backend/acf/apps.py, ICONS); anything else gets IconApp. */
const APP_ICONS: Record<string, ReactNode> = {
  gauge: <><path d="M4 17a8 8 0 1 1 16 0" /><path d="M12 17l4-5" /></>,
  wallet: <><path d="M4 7.5A2.5 2.5 0 0 1 6.5 5H17v4" /><path d="M4 7.5V18a2 2 0 0 0 2 2h14V9H6.5A2.5 2.5 0 0 1 4 7.5z" /><path d="M16 14.5h.01" /></>,
  book: <><path d="M12 6.5C10.5 5 8 4.5 4 4.5v14c4 0 6.5.5 8 2 1.5-1.5 4-2 8-2v-14c-4 0-6.5.5-8 2z" /><path d="M12 6.5v14" /></>,
  activity: <path d="M3 12h4l3-7 4 14 3-7h4" />,
  list: <><path d="M9 6h11M9 12h11M9 18h11" /><path d="M4.5 6h.01M4.5 12h.01M4.5 18h.01" /></>,
  calendar: <><rect x="4" y="5" width="16" height="15" rx="2" /><path d="M4 10h16M8 3v4M16 3v4" /></>,
  chart: <path d="M4 20h16M7 16v-5M12 16V6M17 16V9" />,
  check: <><circle cx="12" cy="12" r="8" /><path d="M8.5 12.5l2.5 2.5 4.5-5" /></>,
  heart: <path d="M12 20s-7.5-4.6-7.5-10.2A4.3 4.3 0 0 1 12 7.2a4.3 4.3 0 0 1 7.5 2.6C19.5 15.4 12 20 12 20z" />,
  home: <><path d="M4 11l8-7 8 7" /><path d="M6 9.5V20h12V9.5" /><path d="M10 20v-5h4v5" /></>,
  plane: <path d="M12 3c.9 0 1.5 1 1.5 2.5V9l7 4v2l-7-2v4l2 1.5V20L12 19l-3.5 1v-1.5l2-1.5v-4l-7 2v-2l7-4V5.5C10.5 4 11.1 3 12 3z" />,
  cart: <><circle cx="9" cy="19.5" r="1.25" /><circle cx="17" cy="19.5" r="1.25" /><path d="M3 4h2.5l2.2 10.5h10.6L20.5 8H6.6" /></>,
};
/** An app's own glyph, from its app.json `icon`; the grid when it has none. */
export const AppIcon = ({ name }: { name: string }) => (Object.hasOwn(APP_ICONS, name) ? <Svg>{APP_ICONS[name]}</Svg> : <IconApp />);
export const IconProject = () => <Svg><path d="M4 8l8-4 8 4v8l-8 4-8-4z" /><path d="M4 8l8 4 8-4M12 12v8" /></Svg>;
export const IconMore = () => <Svg><circle cx="6" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="18" cy="12" r="1" /></Svg>;
export const IconTrash = () => <Svg size={18}><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3" /></Svg>;

export function Keys({ keys }: { keys: string[] }) {
  return <span className="keys" aria-hidden="true">{keys.map((k) => <span key={k} className="kbd" data-key={k} />)}</span>;
}

/** A small ring filled to `percent` (the chat's context meter). */
export function Gauge({ percent }: { percent: number }) {
  const r = 7, c = 2 * Math.PI * r, p = Math.max(0, Math.min(100, percent));
  return (
    <svg aria-hidden="true" className="gauge" width="18" height="18" viewBox="0 0 18 18" fill="none" strokeWidth={1.75}>
      <circle cx="9" cy="9" r={r} className="track" />
      <circle cx="9" cy="9" r={r} stroke="currentColor" strokeLinecap="round" strokeDasharray={`${(c * p) / 100} ${c}`} transform="rotate(-90 9 9)" />
    </svg>
  );
}
