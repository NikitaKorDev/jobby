import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { safeUrl } from "./api";

export const prefersReducedMotion = () =>
  typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

// -- icons ----------------------------------------------------------------------
// Stroke icons on a 24px grid, drawn to sit next to text like SF Symbols.

const PATHS = {
  arrowUpRight: <path d="M7 17 17 7M8 7h9v9" />,
  arrowRight: <path d="M5 12h14M13 6l6 6-6 6" />,
  check: <path d="m5 12.5 4.5 4.5L19 7" />,
  x: <path d="M6 6l12 12M18 6 6 18" />,
  download: <path d="M12 4v11M7 10l5 5 5-5M5 20h14" />,
  refresh: (
    <>
      <path d="M21 12a9 9 0 1 1-2.64-6.36L21 8" />
      <path d="M21 3v5h-5" />
    </>
  ),
  pin: (
    <>
      <path d="M12 21s-7-6.1-7-11.5a7 7 0 0 1 14 0C19 14.9 12 21 12 21z" />
      <circle cx="12" cy="9.5" r="2.5" />
    </>
  ),
  laptop: (
    <>
      <rect x="4" y="5" width="16" height="11" rx="2" />
      <path d="M2 19h20" />
    </>
  ),
  user: (
    <>
      <circle cx="12" cy="8" r="4" />
      <path d="M4 21a8 8 0 0 1 16 0" />
    </>
  ),
  globe: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18" />
    </>
  ),
  sparkles: (
    <>
      <path d="M11 3l1.9 5.1L18 10l-5.1 1.9L11 17l-1.9-5.1L4 10l5.1-1.9z" />
      <path d="M19 14l.8 2.2L22 17l-2.2.8L19 20l-.8-2.2L16 17l2.2-.8z" />
    </>
  ),
  doc: (
    <>
      <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" />
      <path d="M14 3v5h5M9 13h6M9 17h4" />
    </>
  ),
  clock: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </>
  ),
  alert: (
    <>
      <path d="M10.3 4.2 2.6 17.5A2 2 0 0 0 4.3 20.5h15.4a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0z" />
      <path d="M12 9.5v4M12 17h.01" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v5M12 8h.01" />
    </>
  ),
  checkCircle: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="m8 12.5 2.8 2.8L16 10" />
    </>
  ),
  xCircle: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M9 9l6 6M15 9l-6 6" />
    </>
  ),
  minusCircle: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M8 12h8" />
    </>
  ),
  inbox: (
    <>
      <path d="M3 13h5l1.5 3h5L16 13h5" />
      <path d="M5.5 5h13l2.5 8v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-6z" />
    </>
  ),
  send: <path d="M21 3 10 14M21 3l-7 18-4-7-7-4z" />,
  briefcase: (
    <>
      <rect x="3" y="7" width="18" height="13" rx="2.5" />
      <path d="M9 7V5.5A1.5 1.5 0 0 1 10.5 4h3A1.5 1.5 0 0 1 15 5.5V7M3 13h18" />
    </>
  ),
  layers: (
    <>
      <path d="M12 3 2 8l10 5 10-5z" />
      <path d="m2 13 10 5 10-5" />
    </>
  ),
  bolt: <path d="M13 2 4 14h7l-1 8 9-12h-7z" />,
  search: (
    <>
      <circle cx="11" cy="11" r="6.5" />
      <path d="m20 20-4.2-4.2" />
    </>
  ),
  chevronDown: <path d="m6 9 6 6 6-6" />,
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 16, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.9}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      className={className ? `icon ${className}` : "icon"}
    >
      {PATHS[name]}
    </svg>
  );
}

export function Spinner() {
  return <span className="spinner" aria-hidden="true" />;
}

// -- toasts -------------------------------------------------------------------

type ToastKind = "info" | "success" | "error";
interface Toast {
  id: number;
  kind: ToastKind;
  text: string;
}

const TOAST_ICON: Record<ToastKind, IconName> = { info: "info", success: "checkCircle", error: "alert" };

const ToastContext = createContext<(text: string, kind?: ToastKind) => void>(() => {});

export function useToast() {
  return useContext(ToastContext);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const next = useRef(1);

  const dismiss = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);

  const show = useCallback(
    (text: string, kind: ToastKind = "info") => {
      const id = next.current++;
      setToasts((t) => [...t.slice(-3), { id, kind, text }]);
      window.setTimeout(() => dismiss(id), kind === "error" ? 8000 : 5000);
    },
    [dismiss],
  );

  return (
    <ToastContext.Provider value={show}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind}`}>
            <Icon name={TOAST_ICON[t.kind]} size={18} className="toast-icon" />
            <span className="toast-text">{t.text}</span>
            <button type="button" className="toast-close" aria-label="Dismiss" onClick={() => dismiss(t.id)}>
              <Icon name="x" size={14} />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

// -- confirm sheet ----------------------------------------------------------------
// A styled replacement for window.confirm(): `if (await confirm({...})) ...`

export interface ConfirmOptions {
  title: string;
  message?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "default" | "danger";
  icon?: IconName;
}

const ConfirmContext = createContext<(options: ConfirmOptions) => Promise<boolean>>(async () => false);

export function useConfirm() {
  return useContext(ConfirmContext);
}

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [request, setRequest] = useState<ConfirmOptions | null>(null);
  const resolver = useRef<((value: boolean) => void) | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  const confirm = useCallback((options: ConfirmOptions) => {
    resolver.current?.(false); // a second request cancels a pending one
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve;
      setRequest(options);
    });
  }, []);

  useEffect(() => {
    const el = dialog.current;
    if (request && el && !el.open) el.showModal();
  }, [request]);

  const finish = useCallback((value: boolean) => {
    const resolve = resolver.current;
    resolver.current = null;
    resolve?.(value);
    if (dialog.current?.open) dialog.current.close();
    setRequest(null);
  }, []);

  const tone = request?.tone ?? "default";
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <dialog
        ref={dialog}
        className={`sheet sheet-${tone}`}
        aria-labelledby="sheet-title"
        onClose={() => finish(false)}
        onClick={(e) => {
          if (e.target === dialog.current) finish(false); // backdrop click
        }}
      >
        {request && (
          <div className="sheet-body">
            <div className="sheet-icon">
              <Icon name={request.icon ?? (tone === "danger" ? "alert" : "info")} size={22} />
            </div>
            <h2 id="sheet-title">{request.title}</h2>
            {request.message && <div className="sheet-message">{request.message}</div>}
            <div className="sheet-actions">
              <button type="button" className="btn btn-fill btn-lg" onClick={() => finish(false)}>
                {request.cancelLabel ?? "Cancel"}
              </button>
              <button
                type="button"
                className={`btn btn-lg ${tone === "danger" ? "btn-danger" : "btn-primary"}`}
                onClick={() => finish(true)}
              >
                {request.confirmLabel ?? "OK"}
              </button>
            </div>
          </div>
        )}
      </dialog>
    </ConfirmContext.Provider>
  );
}

// -- motion helpers ---------------------------------------------------------------

/** Rows collapse out before they are removed: `await leave(id); setItems(...)`. */
export function useLeaving(duration = 380) {
  const [leaving, setLeaving] = useState<ReadonlySet<string>>(() => new Set());
  const leave = useCallback(
    (id: string) =>
      new Promise<void>((resolve) => {
        setLeaving((s) => new Set(s).add(id));
        window.setTimeout(resolve, prefersReducedMotion() ? 0 : duration);
      }),
    [duration],
  );
  return { leaving, leave };
}

/** Animates a number from its previous value to `target`. */
export function useCountUp(target: number, duration = 650) {
  const [value, setValue] = useState(target);
  const from = useRef(target);
  useEffect(() => {
    const start = from.current;
    if (start === target || prefersReducedMotion()) {
      from.current = target;
      setValue(target);
      return;
    }
    let frame = 0;
    const t0 = performance.now();
    const tick = (now: number) => {
      const p = Math.min(1, (now - t0) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      const v = Math.round(start + (target - start) * eased);
      from.current = v;
      setValue(v);
      if (p < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [target, duration]);
  return value;
}

const CONFETTI_COLORS = ["#0a84ff", "#30d158", "#ff9f0a", "#ff375f", "#bf5af2", "#64d2ff", "#ffd60a"];

/** A short celebratory burst from the middle of `origin`. */
export function confetti(origin: Element | null, pieces = 26) {
  if (!origin || prefersReducedMotion()) return;
  const rect = origin.getBoundingClientRect();
  const layer = document.createElement("div");
  layer.className = "confetti";
  layer.setAttribute("aria-hidden", "true");
  layer.style.left = `${rect.left + rect.width / 2}px`;
  layer.style.top = `${rect.top + rect.height / 2}px`;
  for (let i = 0; i < pieces; i++) {
    const piece = document.createElement("i");
    const angle = -Math.PI / 2 + (Math.random() - 0.5) * Math.PI * 1.4;
    const distance = 50 + Math.random() * 90;
    piece.style.setProperty("--dx", `${Math.cos(angle) * distance}px`);
    piece.style.setProperty("--dy", `${Math.sin(angle) * distance}px`);
    piece.style.setProperty("--rot", `${Math.round(Math.random() * 720 - 360)}deg`);
    piece.style.background = CONFETTI_COLORS[i % CONFETTI_COLORS.length];
    piece.style.animationDelay = `${Math.round(Math.random() * 80)}ms`;
    if (i % 3 === 0) piece.style.borderRadius = "50%";
    layer.appendChild(piece);
  }
  document.body.appendChild(layer);
  window.setTimeout(() => layer.remove(), 1400);
}

// -- page states ----------------------------------------------------------------

export function Loading({ text = "Loading…", rows = 3 }: { text?: string; rows?: number }) {
  return (
    <div className="skeletons" aria-busy="true">
      <span className="sr-only">{text}</span>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton-card" style={{ animationDelay: `${i * 90}ms` }}>
          <div className="sk sk-circle" />
          <div className="sk-lines">
            <div className="sk sk-line" style={{ width: "55%" }} />
            <div className="sk sk-line sk-thin" style={{ width: "32%" }} />
            <div className="sk sk-line sk-thin" style={{ width: "85%" }} />
          </div>
        </div>
      ))}
    </div>
  );
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="banner banner-error" role="alert">
      <Icon name="alert" size={18} />
      <span className="banner-text">{message}</span>
      {onRetry && (
        <button type="button" className="btn btn-small btn-fill" onClick={onRetry}>
          <Icon name="refresh" size={14} /> Try again
        </button>
      )}
    </div>
  );
}

export function Empty({ icon = "inbox", title, children }: { icon?: IconName; title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-icon">
        <Icon name={icon} size={28} />
      </div>
      <h3>{title}</h3>
      {children && <div className="empty-body">{children}</div>}
    </div>
  );
}

// -- small pieces ---------------------------------------------------------------

export function ListingLink({ url, children = "View listing" }: { url: string | null; children?: ReactNode }) {
  const href = safeUrl(url);
  if (!href) return <span className="muted small">No link</span>;
  return (
    <a className="link" href={href} target="_blank" rel="noopener noreferrer">
      {children}
      <Icon name="arrowUpRight" size={13} />
    </a>
  );
}

export function PageHead({ eyebrow, title, children }: { eyebrow?: ReactNode; title: string; children?: ReactNode }) {
  return (
    <header className="page-head">
      {eyebrow && <div className="eyebrow">{eyebrow}</div>}
      <h1>{title}</h1>
      {children && <p className="lede">{children}</p>}
    </header>
  );
}

export function SectionHead({ title, count, children }: { title: string; count?: number; children?: ReactNode }) {
  return (
    <div className="section-head">
      <h2>
        {title}
        {count !== undefined && <span className="section-count">{count}</span>}
      </h2>
      {children}
    </div>
  );
}

export type Tone = "blue" | "indigo" | "green" | "orange" | "red" | "gray" | "purple" | "teal";

export function StatTile({
  label,
  value,
  tone = "blue",
  icon,
  title,
}: {
  label: string;
  value: number;
  tone?: Tone;
  icon: IconName;
  title?: string;
}) {
  const shown = useCountUp(value);
  return (
    <div className={`tile tone-${tone}`} title={title}>
      <div className="tile-icon">
        <Icon name={icon} size={16} />
      </div>
      <div className="tile-value">{shown.toLocaleString()}</div>
      <div className="tile-label">{label}</div>
    </div>
  );
}

/** Fit score tiers. Real scores sit mostly between 15 and 85, so the cut-offs are set for that spread. */
export function scoreTier(value: number | null): { key: "strong" | "good" | "stretch" | "none"; label: string } {
  if (value == null) return { key: "none", label: "Unscored" };
  if (value >= 70) return { key: "strong", label: "Strong fit" };
  if (value >= 40) return { key: "good", label: "Good fit" };
  return { key: "stretch", label: "Stretch" };
}

/** Activity-style ring for the 0–100 fit score. The track is a light step of the fill's hue. */
export function ScoreRing({ value, size = 68 }: { value: number | null; size?: number }) {
  const gradientId = `ring-${useId().replace(/[^a-zA-Z0-9-]/g, "")}`;
  const stroke = 7;
  const r = (size - stroke) / 2;
  const circumference = 2 * Math.PI * r;
  const target = value == null ? 0 : Math.max(0, Math.min(100, value));
  const [shown, setShown] = useState(prefersReducedMotion() ? target : 0);
  useEffect(() => {
    const frame = requestAnimationFrame(() => setShown(target));
    return () => cancelAnimationFrame(frame);
  }, [target]);
  const tier = scoreTier(value);
  const c = size / 2;
  return (
    <div
      className={`ring ring-${tier.key}`}
      style={{ width: size, height: size }}
      role="img"
      aria-label={`Fit score ${value ?? "unknown"} of 100 (${tier.label})`}
      title={`Fit score ${value ?? "–"}/100 · ${tier.label}\nA ranking aid for review order, not a probability of getting the job.`}
    >
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
        <defs>
          <linearGradient id={gradientId} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" className="ring-stop-a" />
            <stop offset="100%" className="ring-stop-b" />
          </linearGradient>
        </defs>
        <circle className="ring-track" cx={c} cy={c} r={r} strokeWidth={stroke} fill="none" />
        <circle
          className="ring-fill"
          cx={c}
          cy={c}
          r={r}
          strokeWidth={stroke}
          fill="none"
          stroke={`url(#${gradientId})`}
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={circumference * (1 - shown / 100)}
          transform={`rotate(-90 ${c} ${c})`}
        />
      </svg>
      <span className="ring-value">{value ?? "–"}</span>
    </div>
  );
}

const AVATAR_GRADIENTS = 8;

/** Rounded-square monogram with a colour derived from the company name. */
export function Avatar({ name, size = 44 }: { name: string | null; size?: number }) {
  const label = (name ?? "?").trim() || "?";
  const words = label.replace(/[^\p{L}\p{N} ]/gu, " ").split(/\s+/).filter(Boolean);
  const initials = ((words[0]?.[0] ?? "?") + (words[1]?.[0] ?? "")).toUpperCase();
  let hash = 0;
  for (const ch of label) hash = (hash * 31 + ch.codePointAt(0)!) >>> 0;
  return (
    <span
      className={`avatar avatar-${hash % AVATAR_GRADIENTS}`}
      style={{ width: size, height: size, fontSize: size * 0.38 }}
      aria-hidden="true"
    >
      {initials}
    </span>
  );
}
