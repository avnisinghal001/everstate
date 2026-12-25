import clsx, { type ClassValue } from "clsx";

export function cn(...values: ClassValue[]): string {
  return clsx(values);
}

export function formatNumber(value: unknown): string {
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}m`;
  if (Math.abs(n) >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
  return new Intl.NumberFormat("en-US").format(n);
}

function toDate(value: unknown): Date {
  // Numbers are epoch milliseconds; strings are ISO timestamps.
  return typeof value === "number" ? new Date(value) : new Date(String(value));
}

export function formatDate(value: unknown): string {
  if (!value) return "—";
  const date = toDate(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}

export function timeAgo(value: unknown): string {
  if (!value) return "—";
  const date = toDate(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const diff = Date.now() - date.getTime();
  const minutes = Math.round(diff / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days}d ago`;
  return formatDate(value);
}

export function truncate(value: unknown, length = 120): string {
  const text = String(value ?? "");
  if (text.length <= length) return text;
  return `${text.slice(0, length - 1).trimEnd()}…`;
}

export function statusTone(status: unknown): "success" | "warning" | "danger" | "info" | "neutral" {
  const s = String(status ?? "").toUpperCase();
  if (["SUCCEEDED", "SUCCESS", "SYNCED", "ACTIVE", "COMPLETED", "HEALTHY", "OK", "LIVE", "PUBLISHED"].includes(s)) return "success";
  if (["RUNNING", "QUEUED", "STAGED", "STAGED_NEW", "STAGED_MODIFIED", "PENDING", "PROCESSING", "BUILDING"].includes(s)) return "warning";
  if (["FAILED", "ERROR", "CANCELED", "CANCELLED", "DELETED", "DENY", "BLOCKED", "CONFLICT"].includes(s)) return "danger";
  if (["INFO", "DRAFT", "SIMULATED", "NEW", "MODIFIED"].includes(s)) return "info";
  return "neutral";
}

export function prettyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function copyText(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text);
  const area = document.createElement("textarea");
  area.value = text;
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  document.execCommand("copy");
  area.remove();
  return Promise.resolve();
}

export function initials(email: string): string {
  const name = email.split("@")[0].replace(/[._-]+/g, " ").trim();
  const parts = name.split(/\s+/).filter(Boolean);
  if (!parts.length) return "A";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}
