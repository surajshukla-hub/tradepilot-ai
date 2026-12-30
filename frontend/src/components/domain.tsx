import { useState } from "react";
import { Link } from "react-router-dom";
import { api, query, type Row } from "../api/client";
import { country, date, dateTime, num, words } from "../api/format";
import { useSession } from "../app/session";
import { Badge, Button, Empty, Facts, Form, State, useAction, useApi, type Option } from "./ui";

export const PURPOSES: Option[] = [["buyer_inquiry", "Ask a possible buyer about their needs"], ["supplier_inquiry", "Ask a supplier about their range"], ["product_offer", "Introduce approved products"], ["rfq", "Request a quotation"], ["reply", "Answer a message"]];
export const LANGS: Option[] = [["en", "English"], ["hu", "Hungarian"], ["de", "German"]];
export const ROLES: Option[] = [["buyer", "Buyer"], ["supplier", "Supplier"], ["both", "Both"], ["unknown", "Unknown"]];
export const purpose = (p: string) => PURPOSES.find(([k]) => k === p)?.[1] ?? words(p);
export const useCategories = () => useApi<Row[]>("/categories").data ?? [];
export const useUsers = () => useApi<Row[]>("/users").data ?? [];

export function Cite({ e }: { e: Row }) {
  return <div className="cite"><q>{e.excerpt}</q><div className="small">{e.url ? <a href={e.url} target="_blank" rel="noopener noreferrer nofollow">{e.url}</a> : e.title}{e.location && `, ${e.location}`}. Read {date(e.retrieved_at)}. <Link to={`/knowledge/sources/${e.source_id}`}>Source details</Link>{e.synthetic && <> <Badge value="synthetic" /></>}</div></div>;
}
export function Claims({ claims, canReview }: { claims: Row[]; canReview?: boolean }) {
  const cats = useCategories();
  const review = useAction(({ id, action }: { id: string; action: string }) => api("POST", `/claims/${id}/review`, { action }), "Claim updated");
  if (!claims.length) return <Empty>No facts are recorded yet. Research this company, import it from a list, or add confirmed facts.</Empty>;
  return <div>{claims.map((c) => <div className="claim" key={c.id}>
    <div className="tight" style={{ alignContent: "start" }}><span className="small">{words(c.field)}{!c.is_current && " (earlier value)"}</span><span className="value">{c.value === null ? "Unknown" : c.field === "country" ? country(c.value) : c.field === "product_category" ? cats.find((x) => x.slug === c.value)?.name ?? c.value : c.value}{c.unit && ` ${c.unit}`}</span>
      <span className="row"><Badge value={c.state} />{!c.state.startsWith("user") && <span className="small">confidence {Math.round(Number(c.confidence) * 100)}%</span>}</span>
      {canReview && c.is_current && <span className="row">{c.state !== "user-confirmed" && <Button kind="quiet" onClick={() => review.mutate({ id: c.id, action: "confirm" })}>Confirm</Button>}{c.state !== "disputed" && <Button kind="quiet" onClick={() => review.mutate({ id: c.id, action: "dispute" })}>Dispute</Button>}</span>}</div>
    <div>{c.evidence?.length ? c.evidence.map((e: Row) => <Cite key={e.id} e={e} />) : <div className="cite none">Entered by a person{c.reviewer_notes && `: ${c.reviewer_notes}`}. There is no outside source.</div>}</div>
  </div>)}</div>;
}

export function Score({ a }: { a?: Row | null }) {
  if (!a) return <span className="small">Not assessed</span>;
  return <span title={`Points with evidence: ${a.known_weight} of 100`}><b>{Math.round(Number(a.effective_score))}</b><span className="small"> / 100, {a.known_weight}% known{a.override_score !== null && ", changed by hand"}</span></span>;
}
export function Assessment({ a }: { a: Row }) {
  return <div className="stack">
    <Facts rows={[["Fit score", <><b>{num(a.effective_score)}</b> of 100{a.override_score !== null && <> (calculated: {num(a.score)}; changed because “{a.override_reason}”)</>}</>], ["Known facts", `${a.known_weight} of 100 points have evidence. Unknown facts earn no points.`], ["Evidence confidence", `${Math.round(Number(a.evidence_confidence) * 100)}%`], ["Contact channel", words(a.contact_quality)], ["Scoring version", a.policy_version]]} />
    <div>{a.criteria.map((c: Row) => <div className="score" key={c.key}><span>{c.label}</span><div className="meter" aria-hidden="true"><i style={{ width: `${c.weight ? (100 * Number(c.points)) / c.weight : 0}%` }} /></div><span className="small" style={{ textAlign: "right" }}>{num(c.points)} / {c.weight}</span><span className="detail"><Badge value={c.result} /> {c.detail}</span></div>)}</div>
    {!!a.hard_checks.length && <div><h3>Must-have rules</h3><ul className="plain">{a.hard_checks.map((h: Row, i: number) => <li key={i}><Badge value={h.state} /> {words(h.rule)}: {h.detail}</li>)}</ul></div>}
    {a.explanation && <p>{a.explanation}</p>}
  </div>;
}

export function Notes({ type, id }: { type: string; id: string }) {
  const { can } = useSession(), q = useApi(`/notes${query({ subject_type: type, subject_id: id })}`), [n, setN] = useState(0);
  const del = useAction((x: string) => api("DELETE", `/notes/${x}`), "Note deleted");
  return <div className="stack">{can("crm") && <Form key={n} submit="Add note" fields={[{ name: "body", label: "Note", type: "textarea", rows: 2, required: true }]} onSubmit={async (v) => { await api("POST", "/notes", { subject_type: type, subject_id: id, body: v.body }); setN(n + 1); await q.refetch(); }} />}
    <State q={q} empty="No notes yet."><ul className="plain">{q.data?.items.map((x: Row) => <li key={x.id}><div style={{ whiteSpace: "pre-wrap" }}>{x.body}</div><span className="small">{x.author ?? "Unknown"}, {dateTime(x.created_at)} </span>{can("crm") && <Button kind="quiet" onClick={() => del.mutate(x.id)}>Delete</Button>}</li>)}</ul></State></div>;
}

const TASK_LINK: Record<string, (id: string) => string> = { Company: (i) => `/companies/${i}`, Opportunity: (i) => `/crm/${i}`, Project: (i) => `/projects/${i}`, Thread: (i) => `/inbox/${i}`, Rfq: (i) => `/rfqs/${i}`, Campaign: (i) => `/outreach/campaigns/${i}`, CampaignItem: (i) => `/outreach/messages/${i}`, Document: (i) => `/catalogue/${i}`, Source: (i) => `/knowledge/sources/${i}`, Suppression: () => "/settings/suppression" };
export function TaskList({ tasks }: { tasks: Row[] }) {
  const { can } = useSession(), done = useAction((id: string) => api("PATCH", `/tasks/${id}`, { status: "done" }), "Task done");
  if (!tasks.length) return <Empty>No open tasks.</Empty>;
  return <ul className="plain">{tasks.map((t) => { const to = t.subject_type && TASK_LINK[t.subject_type]?.(t.subject_id), late = t.due_at && new Date(t.due_at) < new Date() && t.status === "open"; return <li key={t.id} className="row"><div style={{ flex: 1, minWidth: 180 }}>{to ? <Link to={to}>{t.title}</Link> : t.title}<div className="small">{t.due_at ? <>{late ? "Overdue since" : "Due"} {date(t.due_at)}</> : "No due date"}{t.assignee && `, ${t.assignee}`}</div></div>{late && <Badge value="failed" label="Overdue" />}{t.status === "open" && can("crm") ? <Button kind="quiet" onClick={() => done.mutate(t.id)}>Mark done</Button> : t.status !== "open" && <Badge value={t.status} />}</li>; })}</ul>;
}

/* Single-series charts with the exact number next to every mark */
export function Bars({ rows, label = words, empty = "No data for this selection." }: { rows: { key: string; count: number }[]; label?: (k: string) => string; empty?: string }) {
  if (!rows.length) return <Empty>{empty}</Empty>;
  const max = Math.max(...rows.map((r) => r.count));
  return <div className="bars">{rows.slice(0, 12).map((r) => <div key={r.key} style={{ display: "contents" }}><span>{label(r.key)}</span><span className="track" aria-hidden="true"><i style={{ width: `${(100 * r.count) / max}%` }} /></span><b>{r.count}</b></div>)}</div>;
}
export function Days({ data, start, end, unit }: { data: Record<string, number>; start: string; end: string; unit: string }) {
  const days: string[] = [];
  for (let d = new Date(start + "T00:00:00Z"); d <= new Date(end + "T00:00:00Z") && days.length < 400; d.setUTCDate(d.getUTCDate() + 1)) days.push(d.toISOString().slice(0, 10));
  const [hover, setHover] = useState<string | null>(null), max = Math.max(0, ...Object.values(data)), total = Object.values(data).reduce((a, b) => a + b, 0);
  if (!total) return <Empty>Nothing in this period.</Empty>;
  const w = 600 / days.length;
  return <div><p className="small" aria-live="polite">{hover ? `${date(hover)}: ${data[hover] ?? 0} ${unit}` : `${total} ${total === 1 ? unit.replace(/ies$/, "y").replace(/s$/, "") : unit} in this period. Highest day: ${max}.`}</p>
    <svg className="days" viewBox="0 0 600 130" preserveAspectRatio="none" role="img" aria-label={`${unit} per day, ${total} in total`} onMouseLeave={() => setHover(null)}><line x1="0" x2="600" y1="110" y2="110" stroke="#8a9ba0" strokeWidth="1" vectorEffect="non-scaling-stroke" />{days.map((d, i) => { const h = ((data[d] ?? 0) / max) * 100; return <g key={d} onMouseEnter={() => setHover(d)}><rect className="b" x={i * w + w * 0.15} width={w * 0.7} y={110 - h} height={h} /><rect className="hit" x={i * w} width={w} y="0" height="130" /></g>; })}</svg>
    <div className="row small" style={{ justifyContent: "space-between" }}><span>{date(start)}</span><span>{date(end)}</span></div>
    <details><summary className="small">Show as a table</summary><table><tbody>{Object.entries(data).sort().map(([d, n]) => <tr key={d}><td>{date(d)}</td><td className="n">{n}</td></tr>)}</tbody></table></details></div>;
}
export function Budgets({ rows }: { rows: Row[] }) {
  if (!rows.length) return <Empty>Nothing has been used today.</Empty>;
  return <div>{rows.map((b) => <div className="score" key={b.metric}><span>{words(b.metric)}</span><div className="meter" aria-hidden="true"><i style={{ width: `${Math.min(100, (100 * (b.used + b.reserved)) / Math.max(1, b.limit))}%` }} /></div><span className="small" style={{ textAlign: "right" }}>{num(b.used)} / {num(b.limit)}</span></div>)}</div>;
}
