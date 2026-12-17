export function maskedTelegram(id?: number | null): string {
  if (!id) return "";
  const digits = String(id);
  return ` · ID •••${digits.length > 3 ? digits.slice(-3) : ""}`;
}

export function formatNumber(value: number | null | undefined): string {
  return (value ?? 0).toLocaleString("ru-RU");
}

export function formatUsd(micros: number | null | undefined): string {
  return `$${((micros ?? 0) / 1_000_000).toFixed(6)}`;
}

export function formatCostMicros(micros: number | null | undefined): string {
  return `${formatUsd(micros)} · ${micros ?? 0} micros`;
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("ru-RU");
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleDateString("ru-RU");
}

export function prettyJson(value: unknown): string {
  if (value === null || value === undefined) return "—";
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function compactJson(value: unknown): string {
  if (value === null || value === undefined) return "—";
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}
