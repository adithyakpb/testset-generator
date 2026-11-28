import { type ReactNode } from "react";
import { Link } from "react-router-dom";

export function Badge({ tone, children }: { tone?: "ok" | "warn" | "bad" | "info"; children: ReactNode }) {
  const cls = tone ? `badge badge-${tone}` : "badge";
  return <span className={cls}>{children}</span>;
}

export function Card({ title, children, actions, className }: { title?: ReactNode; children: ReactNode; actions?: ReactNode; className?: string }) {
  return (
    <div className={`card${className ? ` ${className}` : ""}`}>
      {(title || actions) && (
        <div className="card-head">
          {title && <h3>{title}</h3>}
          {actions && <div className="card-actions">{actions}</div>}
        </div>
      )}
      {children}
    </div>
  );
}

export function Button({
  children,
  onClick,
  variant = "default",
  disabled,
  type = "button",
  title,
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: "default" | "primary" | "danger" | "ghost";
  disabled?: boolean;
  type?: "button" | "submit";
  title?: string;
}) {
  return (
    <button className={`btn btn-${variant}`} onClick={onClick} disabled={disabled} type={type} title={title}>
      {children}
    </button>
  );
}

export function Progress({ done, total }: { done: number; total: number }) {
  const pct = total > 0 ? Math.round((done / total) * 100) : 0;
  return (
    <div className="progress-wrap">
      <div className="progress-bar" style={{ width: `${pct}%` }} />
      <span className="progress-label">
        {done}/{total} ({pct}%)
      </span>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

/** Highlight noisy/code-mixed tokens in a user utterance. */
const HINGLISH = /\b(arre|yaar|bhai|kya|karo|karna|kar|sakta|sakti|hoon|hai|hain|nahi|kab|milega|wapas|paisa|kahan|plz|mujhe|dena|lega|padega|ho|gay[ei]|purana|dikkat|problm|jis|se|mein|ko)\b/gi;
export function NoisyText({ text }: { text: string }) {
  const parts: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(HINGLISH)) {
    const idx = m.index ?? 0;
    if (idx > last) parts.push(text.slice(last, idx));
    parts.push(
      <mark key={idx} className="hl">
        {m[0]}
      </mark>,
    );
    last = idx + m[0].length;
  }
  parts.push(text.slice(last));
  return <span>{parts}</span>;
}

/** Centered dialog on a dimmed overlay. Replaces browser prompt()/confirm()
 *  so reason capture and renames get real textareas and explicit buttons. */
export function Modal({
  title,
  onClose,
  children,
  footer,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
}) {
  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="row-flex" style={{ justifyContent: "space-between", marginBottom: 10 }}>
          <h2 style={{ margin: 0 }}>{title}</h2>
          <button className="btn btn-ghost" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>
        {children}
        {footer && (
          <div className="row-flex" style={{ justifyContent: "flex-end", marginTop: 16 }}>
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}

/** Small circled "?" with a CSS-only tooltip — put it next to any label or
 *  knob whose meaning isn't obvious to a first-time user. */
export function Hint({ text }: { text: string }) {
  return (
    <span className="tip" data-tip={text} tabIndex={0} role="note" aria-label={text}>
      ?
    </span>
  );
}

/** One numbered stage of a guided flow (used on the Your data screen).
 *  status drives the number-badge color: done = green check, active = accent. */
export function StageSection({
  n,
  title,
  subtitle,
  status,
  actions,
  children,
}: {
  n: number;
  title: string;
  subtitle?: string;
  status: "done" | "active" | "todo";
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className={`card stage stage-${status}`}>
      <div className="card-head">
        <div className="row-flex" style={{ alignItems: "flex-start" }}>
          <span className="stage-num">{status === "done" ? "✓" : n}</span>
          <div>
            <h3>{title}</h3>
            {subtitle && <div className="stage-sub">{subtitle}</div>}
          </div>
        </div>
        {actions && <div className="card-actions">{actions}</div>}
      </div>
      {children}
    </div>
  );
}

/** Empty state that offers the fix: an explainer plus a primary CTA link. */
export function EmptyAction({ children, to, label }: { children: ReactNode; to: string; label: string }) {
  return (
    <div className="empty" style={{ display: "grid", gap: 12, justifyItems: "center" }}>
      <div>{children}</div>
      <Link to={to} className="btn btn-primary" style={{ textDecoration: "none" }}>
        {label}
      </Link>
    </div>
  );
}
