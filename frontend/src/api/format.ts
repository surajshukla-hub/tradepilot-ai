export const words = (s: unknown): string => {
  const t = String(s ?? "").replace(/[-_]/g, " ").trim();
  return t ? t[0].toUpperCase() + t.slice(1) : "Unknown";
};
let zone: string | undefined;
export const setZone = (z?: string) => { zone = z; };
const parse = (v: unknown) => (v ? new Date(String(v)) : null);
export const date = (v: unknown): string => {
  if (!v) return "Not set";
  if (/^\d{4}-\d{2}-\d{2}$/.test(String(v))) return new Date(`${v}T12:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  return parse(v)!.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: zone });
};
export const dateTime = (v: unknown): string => (v ? parse(v)!.toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: zone }) : "Not yet");
/** Groups digits without converting to a float, so exact decimal text from the server stays exact. */
export const num = (v: unknown): string => {
  if (v === null || v === undefined || v === "") return "Unknown";
  const [whole, part] = String(v).split(".");
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (part ? "." + part : "");
};
export const money = (v: unknown, currency?: string | null): string => (v === null || v === undefined || v === "" ? "Unknown" : `${num(v)}${currency ? " " + currency : ""}`);
export const list = (v: unknown): string => (Array.isArray(v) && v.length ? v.join(", ") : "None");
export const country = (code: unknown): string => {
  if (!code || code === "unknown") return "Unknown";
  try { return new Intl.DisplayNames(["en"], { type: "region" }).of(String(code)) ?? String(code); } catch { return String(code); }
};
export const lines = (v: string): string[] => v.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);
