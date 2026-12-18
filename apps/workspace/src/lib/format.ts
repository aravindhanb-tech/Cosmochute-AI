// Display helpers. Calendar times arrive as wall-clock strings in the meeting's own time zone; they are shown as sent.

export function time(s: string): string {
  return /T\d\d:\d\d/.test(s) ? s.slice(11, 16) : s;
}

export function day(s: string): string {
  const d = s.slice(0, 10);
  if (!/^\d{4}-\d\d-\d\d$/.test(d)) return s;
  const today = new Date();
  const iso = (x: Date) => `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`;
  if (d === iso(today)) return "Today";
  const tomorrow = new Date(today.getTime() + 86400000);
  if (d === iso(tomorrow)) return "Tomorrow";
  const [y, m, dd] = d.split("-").map(Number) as [number, number, number];
  return new Date(y, m - 1, dd).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
}

export function when(s: string): string {
  if (!s) return "";
  const t = Date.parse(s);
  if (Number.isNaN(t)) return s;
  const mins = Math.round((Date.now() - t) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  if (mins < 60 * 24) return `${Math.round(mins / 60)} h ago`;
  return new Date(t).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

export function ms(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)} s` : `${Math.round(n)} ms`;
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** Only http(s) links are ever rendered as links. */
export function safeUrl(u: string | undefined | null): string | undefined {
  if (!u) return undefined;
  try {
    const p = new URL(u);
    return p.protocol === "https:" || p.protocol === "http:" ? p.toString() : undefined;
  } catch {
    return undefined;
  }
}
