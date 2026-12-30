import { useMutation, useQuery, useQueryClient, type UseQueryOptions } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, ApiError, getOrg, query, type Page, type Row } from "../api/client";
import { lines, words } from "../api/format";

/* ---- Data ---- */
export function useApi<T = any>(path: string | null, options: Partial<UseQueryOptions<T, ApiError>> = {}) {
  return useQuery<T, ApiError>({ queryKey: [getOrg(), path], queryFn: () => api<T>("GET", path!), enabled: path !== null, retry: (n, e) => e.status === 0 && n < 1, ...options });
}

const Toast = createContext<(text: string, bad?: boolean) => void>(() => {});
export const useToast = () => useContext(Toast);
export function ToastHost({ children }: { children: ReactNode }) {
  const [t, setT] = useState<{ text: string; bad?: boolean } | null>(null);
  useEffect(() => { if (t) { const h = setTimeout(() => setT(null), t.bad ? 9000 : 4000); return () => clearTimeout(h); } }, [t]);
  return <Toast.Provider value={(text, bad) => setT({ text, bad })}>{children}<div role="status" aria-live="polite">{t && <div className={"toast" + (t.bad ? " bad" : "")}>{t.text}</div>}</div></Toast.Provider>;
}

/** Runs a change, then refreshes every view, so nothing on screen can be out of date. */
export function useAction<A = void, R = any>(run: (arg: A) => Promise<R>, done?: string | ((r: R) => void), silent = false) {
  const qc = useQueryClient(), toast = useToast();
  return useMutation<R, ApiError, A>({
    mutationFn: run,
    onSuccess: async (r) => { await qc.invalidateQueries(); if (typeof done === "string") toast(done); else done?.(r); },
    onError: (e) => { if (!silent) toast(e.message, true); if (e.code === "stale_version") void qc.invalidateQueries(); },
  });
}
export const post = (path: string) => (body: unknown = {}) => api("POST", path, body);

/** Filters live in the address, so a view can be bookmarked, shared and restored with the back button. */
export function useFilters(defaults: Record<string, string> = {}) {
  const [sp, setSp] = useSearchParams();
  const values: Record<string, string> = { ...defaults, ...Object.fromEntries(sp) };
  const set = (patch: Record<string, string | undefined>) => setSp((old) => {
    const n = new URLSearchParams(old);
    if (!("page" in patch)) n.delete("page");
    for (const [k, v] of Object.entries(patch)) if (v && v !== defaults[k]) n.set(k, v); else n.delete(k);
    return n;
  }, { replace: true });
  return { values, set, search: sp.toString(), load: (s: string) => setSp(new URLSearchParams(s)) };
}

/* ---- Small pieces ---- */
export function Button({ kind = "", busy, children, ...p }: { kind?: "" | "go" | "danger" | "quiet"; busy?: boolean } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button type="button" {...p} disabled={p.disabled || busy} className={`btn ${kind}`}>{busy ? "Working…" : children}</button>;
}
const TONE: Record<string, string> = {};
const tone = (t: string, names: string) => names.split(" ").forEach((n) => { TONE[n] = t; });
tone("good", "approved active verified ok accepted completed confirmed matched passed observed user-confirmed shortlisted won done ready succeeded qualified parsed selected live sent open-ok");
tone("warn", "review review-required partial paused uncertain proposed pending in_review unknown needs-review disputed ocr_required expired stale ambiguous-stop model-inferred user-entered-assumption not-configured missing-secret untested on-hold candidate bounce-soft");
tone("bad", "failed blocked denied suppressed rejected bounced contradicted excluded cancelled invalid lost disqualified opt-out bounce-hard revoked auth_failed error unavailable");
tone("info", "queued running dispatching scheduled demo simulated synthetic company-reported research-only responded interested request-information quote-received discovering fetching extracting consolidating qualifying drafted authorized");
export const Badge = ({ value, label }: { value: unknown; label?: string }) => <span className={`badge ${TONE[String(value).replace(/ /g, "-")] ?? ""}`}>{label ?? words(value)}</span>;
export const Note = ({ tone: t = "", children }: { tone?: "" | "warn" | "bad" | "good"; children: ReactNode }) => <div className={`note ${t}`} role={t === "bad" ? "alert" : undefined}>{children}</div>;
export const Empty = ({ children }: { children: ReactNode }) => <div className="empty">{children}</div>;

export function State({ q, children, empty }: { q: { isPending: boolean; error: ApiError | null; refetch: () => unknown; data?: any }; children: ReactNode; empty?: ReactNode }) {
  if (q.error) return <Note tone="bad">{q.error.message} {q.error.correlation && <span className="small">Reference {q.error.correlation}. </span>}<Button kind="quiet" onClick={() => void q.refetch()}>Try again</Button></Note>;
  if (q.isPending) return <p className="empty" aria-busy="true">Loading…</p>;
  if (empty && q.data?.items?.length === 0) return <Empty>{empty}</Empty>;
  return <>{children}</>;
}

export function PageHead({ title, sub, crumbs = [], children }: { title: ReactNode; sub?: ReactNode; crumbs?: [string, string][]; children?: ReactNode }) {
  useEffect(() => { document.title = `${typeof title === "string" ? title : "TradePilot"} | TradePilot AI`; }, [title]);
  return <>
    {crumbs.length > 0 && <nav className="crumbs" aria-label="Breadcrumb">{crumbs.map(([t, to]) => <span key={to}><Link to={to}>{t}</Link> / </span>)}</nav>}
    <div className="head"><div><h1>{title}</h1>{sub && <div className="sub">{sub}</div>}</div><div className="row">{children}</div></div>
  </>;
}
export const Panel = ({ title, actions, children }: { title?: ReactNode; actions?: ReactNode; children: ReactNode }) => <section className="panel">{(title || actions) && <header><h2>{title}</h2>{actions}</header>}{children}</section>;
export const Facts = ({ rows }: { rows: [string, ReactNode][] }) => <dl className="facts">{rows.map(([k, v]) => <div key={k} style={{ display: "contents" }}><dt>{k}</dt><dd>{v === null || v === undefined || v === "" ? <span className="small">Not set</span> : v}</dd></div>)}</dl>;

export function Tabs({ tabs, value, onChange }: { tabs: [string, string][]; value: string; onChange: (v: string) => void }) {
  return <div className="tabs" role="tablist">{tabs.map(([k, t]) => <button key={k} role="tab" aria-selected={k === value} onClick={() => onChange(k)}>{t}</button>)}</div>;
}

/* ---- Table ---- */
export type Column = { key: string; label: string; render?: (r: Row) => ReactNode; sort?: string; num?: boolean };
export function Table({ rows, columns, caption, select, sort, onSort }: { rows: Row[]; columns: Column[]; caption: string; select?: { ids: string[]; set: (ids: string[]) => void; id?: (r: Row) => string; can?: (r: Row) => boolean }; sort?: string; onSort?: (s: string) => void }) {
  const id = select?.id ?? ((r: Row) => r.id), can = select?.can ?? (() => true), all = rows.filter(can).map(id);
  return <div className="scroll"><table aria-label={caption}><thead><tr>
    {select && <th><input type="checkbox" aria-label="Select all" checked={all.length > 0 && all.every((i) => select.ids.includes(i))} onChange={(e) => select.set(e.target.checked ? all : [])} /></th>}
    {columns.map((c) => <th key={c.key} className={c.num ? "n" : ""} aria-sort={c.sort && sort === c.sort ? "ascending" : c.sort && sort === "-" + c.sort ? "descending" : undefined}>
      {c.sort && onSort ? <button onClick={() => onSort(sort === c.sort ? "-" + c.sort : c.sort!)}>{c.label}{sort === c.sort ? " ↑" : sort === "-" + c.sort ? " ↓" : ""}</button> : c.label}</th>)}
  </tr></thead><tbody>{rows.map((r, i) => <tr key={r.id ?? i}>
    {select && <td><input type="checkbox" aria-label={`Select ${r.name ?? r.title ?? r.company ?? "row"}`} disabled={!can(r)} checked={select.ids.includes(id(r))} onChange={(e) => select.set(e.target.checked ? [...select.ids, id(r)] : select.ids.filter((x) => x !== id(r)))} /></td>}
    {columns.map((c) => <td key={c.key} className={c.num ? "n" : ""}>{c.render ? c.render(r) : r[c.key] ?? <span className="small">Unknown</span>}</td>)}
  </tr>)}</tbody></table></div>;
}
export function Pager({ data, set }: { data?: Page; set: (p: Record<string, string>) => void }) {
  if (!data || data.total <= data.size) return data && data.total > 0 ? <p className="small">{data.total} {data.total === 1 ? "record" : "records"}</p> : null;
  const last = Math.ceil(data.total / data.size);
  return <div className="row" style={{ marginTop: 10 }}><Button disabled={data.page <= 1} onClick={() => set({ page: String(data.page - 1) })}>Previous</Button><span>Page {data.page} of {last}, {data.total} records</span><Button disabled={data.page >= last} onClick={() => set({ page: String(data.page + 1) })}>Next</Button></div>;
}

/* ---- Forms ---- */
export type Option = [string, string];
export type FieldSpec = { name: string; label: string; type?: "text" | "textarea" | "select" | "number" | "decimal" | "checkbox" | "date" | "datetime" | "tags" | "multi" | "password" | "file"; options?: Option[]; hint?: ReactNode; required?: boolean; wide?: boolean; rows?: number; when?: (v: Row) => boolean; placeholder?: string };
export function Form({ fields, initial = {}, submit, onSubmit, onCancel, extra }: { fields: FieldSpec[]; initial?: Row; submit: string; onSubmit: (v: Row, all: Row) => Promise<unknown>; onCancel?: () => void; extra?: (v: Row, set: (p: Row) => void) => ReactNode }) {
  const [v, setV] = useState<Row>(initial), [err, setErr] = useState<ApiError | null>(null), [busy, setBusy] = useState(false), base = useId();
  const set = (p: Row) => setV((o) => ({ ...o, ...p }));
  const shown = fields.filter((f) => !f.when || f.when(v));
  const go = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr(null);
    const out: Row = {};
    for (const f of shown) {
      const x = v[f.name];
      out[f.name] = f.type === "tags" ? (Array.isArray(x) ? x : lines(x ?? "")) : f.type === "checkbox" ? !!x : f.type === "number" ? (x === "" || x === undefined || x === null ? null : Number(x)) : f.type === "multi" ? x ?? [] : f.type === "datetime" ? (x ? new Date(x).toISOString() : null) : x === "" || x === undefined ? null : x;
    }
    try { await onSubmit(out, v); } catch (x) { setErr(x instanceof ApiError ? x : new ApiError(0, "error", String(x))); } finally { setBusy(false); }
  };
  const fieldError = (n: string) => err && Object.entries(err.fields ?? {}).find(([k]) => k === n || k.endsWith("." + n) || k.startsWith(n + "."))?.[1];
  return <form className="fields" onSubmit={go} noValidate={false}>
    {shown.map((f) => {
      const id = `${base}-${f.name}`, e = fieldError(f.name), common = { id, required: f.required, "aria-invalid": !!e, "aria-describedby": f.hint || e ? id + "-d" : undefined, placeholder: f.placeholder };
      const val = v[f.name] ?? "", on = (x: any) => set({ [f.name]: x });
      if (f.type === "checkbox") return <div className="field wide" key={f.name}><label className="check"><input type="checkbox" id={id} checked={!!v[f.name]} onChange={(x) => on(x.target.checked)} required={f.required} /><span>{f.label}{f.hint && <span className="hint"> {f.hint}</span>}</span></label>{e && <span className="err">{e}</span>}</div>;
      if (f.type === "multi") return <fieldset className="field wide" key={f.name} style={{ border: 0, padding: 0, margin: 0 }}><legend style={{ fontWeight: 580, fontSize: ".92rem", padding: 0 }}>{f.label}</legend><div className="choices">{(f.options ?? []).map(([k, t]) => <label className="check" key={k}><input type="checkbox" checked={(v[f.name] ?? []).includes(k)} onChange={(x) => on(x.target.checked ? [...(v[f.name] ?? []), k] : v[f.name].filter((y: string) => y !== k))} />{t}</label>)}</div>{f.hint && <span className="hint">{f.hint}</span>}{e && <span className="err">{e}</span>}</fieldset>;
      return <label className={"field" + (f.wide || f.type === "textarea" ? " wide" : "")} key={f.name} htmlFor={id}><span>{f.label}{f.required ? "" : <span className="hint"> (optional)</span>}</span>
        {f.type === "textarea" ? <textarea {...common} rows={f.rows ?? 4} value={val} onChange={(x) => on(x.target.value)} />
          : f.type === "select" ? <select {...common} value={val} onChange={(x) => on(x.target.value)}><option value="">Choose…</option>{(f.options ?? []).map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select>
          : f.type === "file" ? <input {...common} placeholder={undefined} type="file" onChange={(x) => on(x.target.files?.[0])} />
          : <input {...common} type={f.type === "decimal" || f.type === "tags" || !f.type ? "text" : f.type === "datetime" ? "datetime-local" : f.type} inputMode={f.type === "decimal" ? "decimal" : undefined} autoComplete={f.type === "password" ? "new-password" : "off"} value={f.type === "tags" && Array.isArray(val) ? val.join(", ") : val} onChange={(x) => on(x.target.value)} />}
        {(f.hint || e) && <span id={id + "-d"}>{e ? <span className="err">{e}</span> : <span className="hint">{f.hint}</span>}</span>}</label>;
    })}
    {extra && <div className="field wide">{extra(v, set)}</div>}
    {err && <div className="field wide"><Note tone="bad">{err.message}{Array.isArray(err.details) && <ul>{err.details.map((d: any, i: number) => <li key={i}>{d.message}{d.text && `: “${d.text}”`}</li>)}</ul>}</Note></div>}
    <div className="field wide"><div className="row"><button className="btn go" type="submit" disabled={busy}>{busy ? "Working…" : submit}</button>{onCancel && <Button onClick={onCancel}>Cancel</Button>}</div></div>
  </form>;
}

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null), id = useId();
  useEffect(() => { const d = ref.current!; if (!d.open) d.showModal(); }, []);
  return <dialog ref={ref} aria-labelledby={id} onCancel={(e) => { e.preventDefault(); onClose(); }}><header><h2 id={id}>{title}</h2><Button kind="quiet" onClick={onClose}>Close</Button></header>{children}</dialog>;
}
/** Button that opens a dialog. The content receives a function that closes it. */
export function Ask({ label, title, kind = "", disabled, children }: { label: ReactNode; title?: string; kind?: "" | "go" | "danger" | "quiet"; disabled?: boolean; children: (close: () => void) => ReactNode }) {
  const [open, setOpen] = useState(false);
  return <><Button kind={kind} disabled={disabled} onClick={() => setOpen(true)}>{label}</Button>{open && <Dialog title={title ?? String(label)} onClose={() => setOpen(false)}>{children(() => setOpen(false))}</Dialog>}</>;
}
export function ReasonAsk({ label, text, kind = "danger", run, required = true }: { label: string; text: ReactNode; kind?: "" | "go" | "danger"; run: (reason: string) => Promise<unknown>; required?: boolean }) {
  return <Ask label={label} kind={kind}>{(close) => <><p style={{ marginBottom: 12 }}>{text}</p><Form submit={label} onCancel={close} fields={[{ name: "reason", label: "Reason", type: "textarea", rows: 3, required }]} onSubmit={async (v) => { await run(v.reason ?? ""); close(); }} /></>}</Ask>;
}

export function Filters({ children }: { children: ReactNode }) { return <div className="filters" role="search">{children}</div>; }
export function Pick({ label, value, options, onChange, any = "All" }: { label: string; value?: string; options: Option[]; onChange: (v: string) => void; any?: string | null }) {
  return <label>{label}<select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>{any !== null && <option value="">{any}</option>}{options.map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select></label>;
}
export function Search({ value, onChange, label = "Search" }: { value?: string; onChange: (v: string) => void; label?: string }) {
  const [t, setT] = useState(value ?? ""), first = useRef(true);
  useEffect(() => { setT(value ?? ""); }, [value]);
  useEffect(() => { if (first.current) { first.current = false; return; } if (t === (value ?? "")) return; const h = setTimeout(() => onChange(t), 300); return () => clearTimeout(h); }, [t]);
  return <label>{label}<input type="search" value={t} onChange={(e) => setT(e.target.value)} /></label>;
}

/** Saved views keep a page's filters under a name. */
export function SavedViews({ page, search, load }: { page: string; search: string; load: (s: string) => void }) {
  const q = useApi<Row[]>(`/saved-views${query({ page })}`), del = useAction((id: string) => api("DELETE", `/saved-views/${id}`), "View deleted");
  return <div className="row" style={{ alignSelf: "end" }}>
    {!!q.data?.length && <label>Saved views<select value="" onChange={(e) => { const v = q.data!.find((x) => x.id === e.target.value); if (v) load(v.params); }}><option value="">Open a view…</option>{q.data.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}</select></label>}
    <Ask label="Save view" kind="quiet">{(close) => <div className="stack"><Form submit="Save view" onCancel={close} fields={[{ name: "name", label: "Name", required: true, wide: true }]} onSubmit={async (v) => { await api("POST", "/saved-views", { page, name: v.name, params: search }); await q.refetch(); close(); }} />
      {!!q.data?.length && <ul className="plain">{q.data.map((v) => <li key={v.id} className="row"><span style={{ flex: 1 }}>{v.name}</span><Button kind="quiet" onClick={() => del.mutate(v.id)}>Delete</Button></li>)}</ul>}</div>}</Ask>
  </div>;
}
