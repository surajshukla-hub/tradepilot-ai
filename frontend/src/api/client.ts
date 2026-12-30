export type Row = Record<string, any>;
export type Page = { items: Row[]; total: number; page: number; size: number };

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public fields: Record<string, string> = {}, public details: any = null, public correlation = "") {
    super(message);
  }
}

let csrf = "";
let org = sessionValue();
function sessionValue(): string {
  try { return localStorage.getItem("tp.org") ?? ""; } catch { return ""; }
}
export const getOrg = () => org;
export const setCsrf = (v: string) => { csrf = v; };
export function setOrg(v: string) {
  org = v;
  try { localStorage.setItem("tp.org", v); } catch { /* private window: keep it in memory */ }
}

export async function api<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  const form = body instanceof FormData;
  let r: Response;
  try {
    r = await fetch("/api/v1" + path, {
      method, credentials: "same-origin",
      headers: { ...(org && { "X-Organization-ID": org }), ...(method !== "GET" && { "X-CSRF-Token": csrf }), ...(body !== undefined && !form && { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : form ? body : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "offline", "The server cannot be reached. Check that TradePilot is running.");
  }
  if (r.status === 204) return undefined as T;
  const data = await r.json().catch(() => null);
  if (!r.ok) {
    const e = data?.error ?? {};
    if (r.status === 401 && path !== "/auth/login") window.dispatchEvent(new Event("tp:signed-out"));
    throw new ApiError(r.status, e.code ?? "error", e.message ?? `The server answered with status ${r.status}`, e.fields ?? {}, e.details, e.correlation_id);
  }
  return data as T;
}

export const query = (params: Row): string => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "" && v !== false) (Array.isArray(v) ? v : [v]).forEach((x) => q.append(k, String(x)));
  const s = q.toString();
  return s ? `?${s}` : "";
};
export const fileUrl = (path: string) => `/api/v1${path}?org_id=${encodeURIComponent(org)}`;
