/** Small presentational building blocks shared by pages: page header, stat tile, empty and
 * loading states, provider logos, avatars. No data fetching here. */
import type { ReactNode } from "react";

import { Icon, type IconName } from "./Icon";
import "./components.css";

export function PageHeader({
  title,
  eyebrow,
  lead,
  actions,
}: {
  title: string;
  eyebrow?: string;
  lead?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="page-head">
      <div>
        {eyebrow ? <div className="eyebrow">{eyebrow}</div> : null}
        <h1>{title}</h1>
        {lead ? <p className="lead">{lead}</p> : null}
      </div>
      {actions ? <div className="actions">{actions}</div> : null}
    </header>
  );
}

export function StatTile({
  label,
  value,
  icon,
  tone = "c1",
  foot,
}: {
  label: string;
  value: string;
  icon: IconName;
  tone?: "c1" | "c2" | "c3" | "c4";
  foot?: ReactNode;
}) {
  return (
    <div className="card tile">
      <div className="tile-head">
        <div className="muted">{label}</div>
        <div className={`tile-icon ${tone}`}>
          <Icon name={icon} size={17} />
        </div>
      </div>
      <div className="tile-value">{value}</div>
      {foot ? <div className="tile-foot">{foot}</div> : null}
    </div>
  );
}

export function Empty({
  icon = "sparkles",
  title,
  children,
  action,
}: {
  icon?: IconName;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      <div className="halo">
        <Icon name={icon} size={22} />
      </div>
      <strong>{title}</strong>
      {children ? <div>{children}</div> : null}
      {action}
    </div>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="row muted" role="status" style={{ padding: "8px 0" }}>
      <span className="spinner" aria-hidden="true" />
      {label}
    </div>
  );
}

export function initials(name: string | null | undefined, email: string | null | undefined): string {
  const source = (name ?? "").trim() || (email ?? "").split("@")[0] || "?";
  const parts = source.split(/[\s._-]+/).filter(Boolean);
  const [a, b] = parts;
  const letters = a && b ? a.charAt(0) + b.charAt(0) : source.slice(0, 2);
  return letters.toUpperCase();
}

export function Avatar({ name, email, large }: { name?: string | null; email?: string | null; large?: boolean }) {
  return (
    <span className={`avatar${large ? " lg" : ""}`} aria-hidden="true">
      {initials(name, email)}
    </span>
  );
}

const LOGOS: Record<string, { icon: IconName; color: string }> = {
  google_drive: { icon: "drive", color: "#1a9f53" },
  gmail: { icon: "mail", color: "#ea4335" },
  googlecalendar: { icon: "calendar", color: "#1a73e8" },
  github: { icon: "github", color: "var(--text)" },
  telegram: { icon: "send", color: "#229ed9" },
  whatsapp: { icon: "phone", color: "#25d366" },
};

export function ProviderLogo({ id }: { id: string }) {
  const logo = LOGOS[id] ?? { icon: "plug" as IconName, color: "var(--muted)" };
  return (
    <span className="conn-logo" style={{ color: logo.color }}>
      <Icon name={logo.icon} size={20} />
    </span>
  );
}

export const money = (n: number) =>
  n >= 100 ? `$${n.toFixed(0)}` : n >= 1 ? `$${n.toFixed(2)}` : `$${n.toFixed(n === 0 ? 2 : 4)}`;
export const count = (n: number) => n.toLocaleString();
