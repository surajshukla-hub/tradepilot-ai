import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, query, type Row } from "../api/client";
import { country, date, dateTime, list, num, words } from "../api/format";
import { useSession } from "../app/session";
import { Assessment, Budgets, Notes, Score, useCategories } from "../components/domain";
import { Ask, Badge, Button, Empty, Facts, Filters, Form, Note, PageHead, Pager, Panel, Pick, post, ReasonAsk, SavedViews, Search, State, Table, Tabs, useAction, useApi, useFilters, type FieldSpec, type Option } from "../components/ui";

export const MODES: Option[] = [["buyer-first", "Find buyers"], ["supplier-first", "Find markets for a supplier"], ["exploration", "Explore a market"], ["network-expansion", "Extend our network"], ["rfq-sourcing", "Source for a buyer's requirement"], ["catalogue-to-market", "Take a catalogue to market"]];
const mode = (m: string) => MODES.find(([k]) => k === m)?.[1] ?? words(m);
const TYPES: Option[] = [["wholesaler", "Wholesaler"], ["distributor", "Distributor"], ["importer", "Importer"], ["retailer", "Retailer"], ["manufacturer", "Manufacturer"], ["exporter", "Exporter"]];
const RUNNING = ["queued", "planning", "discovering", "fetching", "extracting", "consolidating", "qualifying"];
const CRIT = ["categories", "product_terms", "countries", "excluded_countries", "languages", "target_role", "business_types", "keywords", "negative_keywords", "excluded_domains", "seed_urls", "max_moq", "max_price", "currency", "required_certifications", "require_country", "require_role", "require_moq", "exclude_consumer_only", "assumptions", "origin_country", "delivery"];

function ProjectForm({ initial, submit, onSubmit, onCancel }: { initial?: Row; submit: string; onSubmit: (v: Row) => Promise<unknown>; onCancel: () => void }) {
  const cats = useCategories(), reqs = useApi("/requirements?size=100").data?.items ?? [], docs = useApi("/documents?kind=catalogue&size=100").data?.items ?? [];
  const specs = initial?.criteria?.specs ?? {};
  const fields: FieldSpec[] = [
    { name: "title", label: "Title", required: true, wide: true }, { name: "mode", label: "Way of working", type: "select", options: MODES, required: true },
    { name: "target_role", label: "Organizations to find", type: "select", options: [["buyer", "Buyers"], ["supplier", "Suppliers"]], required: true }, { name: "objective", label: "Objective", type: "textarea", rows: 2 },
    { name: "requirement_id", label: "Buyer requirement", type: "select", options: reqs.map((r: Row) => [r.id, r.title]), when: (v) => v.mode === "rfq-sourcing", required: true, hint: "Create it under RFQs and quotes" },
    { name: "document_id", label: "Catalogue", type: "select", options: docs.map((d: Row) => [d.id, d.filename]), when: (v) => ["supplier-first", "catalogue-to-market"].includes(v.mode) },
    { name: "categories", label: "Product categories", type: "multi", options: cats.map((c) => [c.slug, c.name]), hint: "Add categories for any trade under Products and catalogues" },
    { name: "countries", label: "Target countries", type: "tags", hint: "Names or two-letter codes, separated by commas" }, { name: "languages", label: "Search languages", type: "tags", hint: "For example en, hu, de" },
    { name: "business_types", label: "Preferred business types", type: "multi", options: TYPES }, { name: "product_terms", label: "Extra product terms", type: "tags" }, { name: "keywords", label: "Keywords", type: "tags" }, { name: "negative_keywords", label: "Words to exclude", type: "tags" }, { name: "excluded_domains", label: "Websites to exclude", type: "tags" },
    { name: "specs", label: "Specifications", type: "textarea", rows: 3, hint: "One per line, for example Material: Cotton" }, { name: "seed_urls", label: "Websites to examine", type: "textarea", rows: 2, hint: "One address per line. These are read even without a search provider." },
    { name: "max_moq", label: "Highest acceptable MOQ", type: "decimal" }, { name: "max_price", label: "Highest unit price", type: "decimal" }, { name: "currency", label: "Currency", placeholder: "EUR" }, { name: "required_certifications", label: "Required certificates", type: "tags" },
    { name: "require_country", label: "Exclude companies outside the target countries", type: "checkbox" }, { name: "require_role", label: "Exclude companies with the wrong role", type: "checkbox" }, { name: "exclude_consumer_only", label: "Exclude shops that sell only to consumers", type: "checkbox" }, { name: "require_moq", label: "Exclude companies whose MOQ is too high", type: "checkbox" },
    { name: "assumptions", label: "Assumptions", type: "textarea", rows: 2 },
    { name: "max_queries", label: "Search queries at most", type: "number", required: true }, { name: "max_pages", label: "Pages at most", type: "number", required: true }, { name: "max_leads", label: "Companies at most", type: "number", required: true }, { name: "max_ai_requests", label: "AI requests at most", type: "number", required: true },
  ];
  const c = initial?.criteria ?? { target_role: "buyer", languages: ["en"], require_country: true, require_role: true, exclude_consumer_only: true }, l = initial?.limits ?? { max_queries: 8, max_pages: 40, max_leads: 25, max_ai_requests: 60 };
  return <Form fields={fields} submit={submit} onCancel={onCancel} initial={{ ...initial, ...c, ...l, specs: Object.entries(specs).map(([k, v]) => `${k}: ${v}`).join("\n"), seed_urls: (c.seed_urls ?? []).join("\n") }}
    onSubmit={(v) => {
      const criteria: Row = { ...(initial?.criteria ?? {}) };
      for (const k of CRIT) if (v[k] !== undefined) criteria[k] = v[k];
      criteria.specs = Object.fromEntries(String(v.specs ?? "").split("\n").map((x) => x.split(/:(.*)/s)).filter((x) => x[0]?.trim() && x[1]?.trim()).map((x) => [x[0].trim(), x[1].trim()]));
      criteria.seed_urls = String(v.seed_urls ?? "").split(/\s+/).filter(Boolean);
      for (const k of Object.keys(criteria)) if (criteria[k] === null) delete criteria[k];
      return onSubmit({ title: v.title, mode: v.mode, objective: v.objective ?? "", requirement_id: v.requirement_id ?? null, document_id: v.document_id ?? null, criteria, limits: { ...(initial?.limits ?? {}), max_queries: v.max_queries, max_pages: v.max_pages, max_leads: v.max_leads, max_ai_requests: v.max_ai_requests } });
    }} />;
}

export function Projects() {
  const { can } = useSession(), nav = useNavigate(), f = useFilters(), q = useApi(`/projects${query({ ...f.values })}`);
  return <><PageHead title="Research projects" sub="Each project keeps its criteria, plan, runs and findings together.">{can("research") && <Ask label="New project" kind="go">{(close) => <ProjectForm submit="Create project" onCancel={close} onSubmit={async (v) => { const p = await api("POST", "/projects", v); nav(`/projects/${p.id}`); }} />}</Ask>}</PageHead>
    <Filters><Search value={f.values.q} onChange={(q) => f.set({ q })} /><Pick label="Way of working" value={f.values.mode} options={MODES} onChange={(mode) => f.set({ mode })} /><Pick label="Status" value={f.values.status} any="Active and paused" options={[["active", "Active"], ["paused", "Paused"], ["archived", "Archived"]]} onChange={(status) => f.set({ status })} /><SavedViews page="projects" search={f.search} load={f.load} /></Filters>
    <Panel><State q={q} empty="No project matches. Create one to start researching."><Table caption="Projects" rows={q.data?.items ?? []} sort={f.values.sort} onSort={(sort) => f.set({ sort })} columns={[{ key: "title", label: "Project", sort: "title", render: (p) => <Link to={`/projects/${p.id}`}>{p.title}</Link> }, { key: "mode", label: "Way of working", render: (p) => mode(p.mode) }, { key: "countries", label: "Countries", render: (p) => list(p.criteria.countries?.map(country)) }, { key: "companies", label: "Companies", num: true }, { key: "last", label: "Last run", render: (p) => p.last_run_state ? <><Badge value={p.last_run_state} /> <span className="small">{date(p.last_run_at)}</span></> : <span className="small">Never</span> }, { key: "status", label: "Status", render: (p) => <Badge value={p.status} /> }]} /><Pager data={q.data} set={f.set} /></State></Panel></>;
}

function Plan({ p }: { p: Row }) {
  const { can } = useSession(), plan = p.plan, [edit, setEdit] = useState<Row[] | null>(null);
  const make = useAction(post(`/projects/${p.id}/plan`), "Plan proposed"), ok = useAction(post(`/plans/${plan?.id}/approve`), "Plan approved"), run = useAction(post(`/projects/${p.id}/runs`), "Run started");
  const save = useAction((queries: Row[]) => api("PATCH", `/plans/${plan.id}`, { queries: queries.map(({ text, language, country, purpose }) => ({ text, language: language || null, country: country || null, purpose })) }), () => setEdit(null));
  const stale = plan && plan.project_version !== p.version, rows = edit ?? plan?.queries ?? [], change = (i: number, patch: Row) => setEdit(rows.map((r: Row, n: number) => (n === i ? { ...r, ...patch } : r)));
  return <Panel title="Research plan" actions={can("research") && <><Button busy={make.isPending} onClick={() => make.mutate()}>{plan ? "Propose a new plan" : "Propose a plan"}</Button>{plan?.status === "proposed" && !stale && !edit && <Button kind="go" busy={ok.isPending} onClick={() => ok.mutate()}>Approve plan</Button>}{plan?.status === "approved" && !stale && <Button kind="go" busy={run.isPending} onClick={() => run.mutate()}>Start run</Button>}</>}>
    {!plan ? <Empty>The plan lists the exact searches before anything runs. Propose one, change it as you like, then approve it.</Empty> : <div className="stack">
      {stale && <Note tone="warn">The project changed after this plan was made. Propose a new plan before the next run.</Note>}
      <div className="row"><Badge value={plan.status} /><span className="small">Made by {plan.generated_by.startsWith("rules") ? "built-in keyword rules" : plan.generated_by}. At most {plan.summary.estimate?.pages_at_most} pages and {plan.summary.estimate?.ai_requests_at_most} AI requests.</span></div>
      <div className="scroll"><table aria-label="Planned searches"><thead><tr><th>Search text</th><th>Language</th><th>Country</th><th>Purpose</th>{edit && <th />}</tr></thead><tbody>{rows.map((r: Row, i: number) => edit ? <tr key={i}><td><input aria-label={`Search ${i + 1}`} value={r.text} onChange={(e) => change(i, { text: e.target.value })} style={{ width: "100%" }} /></td><td><input aria-label="Language" size={3} value={r.language ?? ""} onChange={(e) => change(i, { language: e.target.value })} /></td><td><input aria-label="Country" size={3} value={r.country ?? ""} onChange={(e) => change(i, { country: e.target.value })} /></td><td><input aria-label="Purpose" value={r.purpose ?? ""} onChange={(e) => change(i, { purpose: e.target.value })} /></td><td><Button kind="quiet" onClick={() => setEdit(rows.filter((_: Row, n: number) => n !== i))}>Remove</Button></td></tr> : <tr key={i}><td>{r.text}</td><td>{r.language ?? "Any"}</td><td>{r.country ? country(r.country) : "Any"}</td><td className="small">{r.purpose}</td></tr>)}</tbody></table></div>
      {plan.status === "proposed" && can("research") && (edit ? <div className="row"><Button kind="go" busy={save.isPending} onClick={() => save.mutate(edit)}>Save searches</Button><Button onClick={() => setEdit([...rows, { text: "", language: "en", country: "", purpose: "Added by hand" }])}>Add a search</Button><Button kind="quiet" onClick={() => setEdit(null)}>Discard changes</Button></div> : <div><Button onClick={() => setEdit(rows)}>Edit searches</Button></div>)}
      <p className="small">{plan.summary.coverage_note}</p></div>}
  </Panel>;
}

function Run({ id }: { id: string }) {
  const { can } = useSession(), q = useApi(`/runs/${id}`, { refetchInterval: (x) => (RUNNING.includes((x.state.data as Row)?.state) ? 1500 : false) }), items = useApi(`/runs/${id}/items?size=100`, { refetchInterval: RUNNING.includes(q.data?.state) ? 3000 : false });
  const act = useAction((a: string) => api("POST", `/runs/${id}/${a}`), "Run updated"), r = q.data;
  // Polling stops as soon as the run ends, so the pages finished since the last poll are read once more.
  const state = q.data?.state, reload = items.refetch;
  useEffect(() => { if (state && !RUNNING.includes(state)) void reload(); }, [state, reload]);
  return <State q={q}>{r && <div className="stack"><div className="row" aria-live="polite"><Badge value={r.state} /><span>{r.counts.companies ?? 0} companies examined, {r.counts.qualified ?? 0} kept, {r.counts.excluded ?? 0} excluded, {r.counts.failed ?? 0} pages failed</span><span style={{ flex: 1 }} />
    {can("research") && <>{RUNNING.includes(r.state) && <><Button onClick={() => act.mutate("pause")}>Pause</Button><Button kind="danger" onClick={() => act.mutate("cancel")}>Cancel run</Button></>}{r.state === "paused" && <><Button kind="go" onClick={() => act.mutate("resume")}>Resume</Button><Button kind="danger" onClick={() => act.mutate("cancel")}>Cancel run</Button></>}{["failed", "partial", "cancelled"].includes(r.state) && <Button onClick={() => act.mutate("retry")}>Try the rest again</Button>}</>}</div>
    {r.error && <Note tone="warn">{r.error}</Note>}
    <div className="halves"><div><h3>Allowance used</h3><Budgets rows={r.budget} /></div><div><h3>Searches</h3><ul className="plain">{r.queries.map((s: Row) => <li key={s.id}>{s.text} <span className="small">{s.state === "done" ? `${s.result_count} results${s.cached ? `, stored result from ${dateTime(s.retrieved_at)}` : ""}` : words(s.state)}{s.error && `: ${s.error}`}</span></li>)}</ul></div></div>
    {r.counts.left_out && Object.keys(r.counts.left_out).length > 0 && <Note>Results that were left out: {Object.entries(r.counts.left_out).map(([k, n]) => `${k} (${n})`).join("; ")}. Their details are not kept, because the search plan has no storage rights.</Note>}
    <h3>Pages</h3><Table caption="Pages of this run" rows={items.data?.items ?? []} columns={[{ key: "url", label: "Address", render: (x) => <span className="break">{x.title && <>{x.title}<br /></>}<span className="small">{x.url}</span></span> }, { key: "state", label: "Result", render: (x) => <Badge value={x.state === "discarded" ? "excluded" : x.state} label={words(x.state)} /> }, { key: "reason", label: "Reason", render: (x) => x.reason ?? "" }, { key: "company", label: "", render: (x) => x.company_id && <Link to={`/companies/${x.company_id}`}>Open company</Link> }]} /></div>}</State>;
}

const LINK: Option[] = [["candidate", "Candidate"], ["shortlisted", "Shortlisted"], ["accepted", "Accepted"], ["rejected", "Rejected"], ["excluded", "Excluded"]];
function Findings({ p }: { p: Row }) {
  const { can } = useSession(), nav = useNavigate(), f = useFilters(), q = useApi(`/projects/${p.id}/companies${query({ state: f.values.state, page: f.values.page, size: 25 })}`), [ids, setIds] = useState<string[]>([]);
  const mark = useAction(async ({ state, reason }: { state: string; reason?: string }) => { for (const i of ids) await api("POST", `/projects/${p.id}/companies/${i}`, { state, reason }); setIds([]); }, "Companies updated");
  const re = useAction(post(`/projects/${p.id}/assessments`), "Scores recalculated"), known = useAction(post(`/projects/${p.id}/match`), "Known companies assessed");
  return <Panel title="Companies" actions={can("research") && <><Button busy={known.isPending} onClick={() => known.mutate()}>Assess known companies</Button><Button busy={re.isPending} onClick={() => re.mutate()}>Recalculate scores</Button></>}>
    <Filters><Pick label="State" value={f.values.state} options={LINK} onChange={(state) => f.set({ state })} />{ids.length > 0 && <div className="row"><span>{ids.length} selected</span>{ids.length >= 2 && ids.length <= 6 && <Button onClick={() => nav(`/projects/${p.id}/compare${query({ ids })}`)}>Compare</Button>}{can("research") && <><Button onClick={() => mark.mutate({ state: "shortlisted" })}>Shortlist</Button><ReasonAsk label="Reject" text="Rejected companies stay on record and are left out of campaigns for this project." run={(reason) => mark.mutateAsync({ state: "rejected", reason })} /></>}{can("crm") && <OpportunityAsk p={p} rows={(q.data?.items ?? []).filter((r: Row) => ids.includes(r.company_id))} />}</div>}</Filters>
    <State q={q} empty="No companies yet. Start a run, import a list, or assess companies you already know."><Table caption="Companies in this project" select={{ ids, set: setIds, id: (r) => r.company_id }} rows={q.data?.items ?? []} columns={[
      { key: "company", label: "Company", render: (r) => <><Link to={`/companies/${r.company_id}`}>{r.company.name}</Link><div className="small">{r.company.country ? country(r.company.country) : "Country unknown"}, {words(r.company.role)}</div></> },
      { key: "score", label: "Fit", render: (r) => <Score a={r.assessment} /> }, { key: "conf", label: "Evidence", num: true, render: (r) => (r.assessment ? `${Math.round(Number(r.assessment.evidence_confidence) * 100)}%` : "") }, { key: "chan", label: "Contact channel", render: (r) => words(r.assessment?.contact_quality ?? "none") },
      { key: "state", label: "State", render: (r) => <><Badge value={r.state} />{r.reason && <div className="small">{r.reason}</div>}{!!r.changes?.length && <div className="small">Changed since last run: {[...new Set(r.changes.map((c: Row) => words(c.field)))].join(", ")}</div>}</> },
      { key: "why", label: "", render: (r) => r.assessment && <Ask label="Why this score" kind="quiet" title={r.company.name}>{(close) => <div className="stack"><Assessment a={r.assessment} />{can("research") && <><h3>Change the score by hand</h3><Form submit="Save changed score" onCancel={close} fields={[{ name: "score", label: "Score (0 to 100)", type: "decimal", hint: "Leave empty to go back to the calculated score" }, { name: "reason", label: "Reason", required: true }]} onSubmit={async (v) => { await api("POST", `/assessments/${r.assessment.id}/override`, v); await q.refetch(); close(); }} /></>}</div>}</Ask> }]} /><Pager data={q.data} set={f.set} /></State></Panel>;
}
function OpportunityAsk({ p, rows }: { p: Row; rows: Row[] }) {
  const nav = useNavigate();
  return <Ask label="Create opportunity" title="New opportunity">{(close) => <><p style={{ marginBottom: 10 }}>With {rows.map((r) => r.company.name).join(", ")}</p><Form submit="Create opportunity" onCancel={close} initial={{ title: rows[0]?.company.name }} fields={[{ name: "title", label: "Title", required: true, wide: true }, { name: "next_action", label: "Next step" }, { name: "next_action_due", label: "Due", type: "date" }]} onSubmit={async (v) => { const o = await api("POST", "/opportunities", { ...v, origin: "match", stage: "qualified", project_id: p.id, parties: rows.map((r) => ({ company_id: r.company_id, role: p.criteria.target_role })) }); nav(`/crm/${o.id}`); }} /></>}</Ask>;
}

export function Project() {
  const { id } = useParams(), { can } = useSession(), nav = useNavigate(), [sp, setSp] = useSearchParams(), tab = sp.get("tab") ?? "findings", q = useApi(`/projects/${id}`, { refetchInterval: 5000 }), runs = useApi(`/runs${query({ project_id: id, size: 10 })}`, { refetchInterval: 4000 }), [chosen, setChosen] = useState<string>();
  const p = q.data, status = useAction((s: string) => api("PATCH", `/projects/${id}`, { status: s, version: p!.version }), "Project updated"), copy = useAction(post(`/projects/${id}/duplicate`), (n: Row) => nav(`/projects/${n.id}`));
  const runId = chosen ?? runs.data?.items[0]?.id;
  return <State q={q}>{p && <><PageHead title={p.title} crumbs={[["Research projects", "/projects"]]} sub={p.objective || mode(p.mode)}>{can("research") && <><Ask label="Edit criteria" title="Edit project">{(close) => <ProjectForm initial={p} submit="Save project" onCancel={close} onSubmit={async (v) => { await api("PATCH", `/projects/${id}`, { ...v, version: p.version }); await q.refetch(); close(); }} />}</Ask><Button onClick={() => copy.mutate()}>Copy as new project</Button>{p.status === "archived" ? <Button onClick={() => status.mutate("active")}>Restore</Button> : <Button onClick={() => status.mutate("archived")}>Archive</Button>}</>}</PageHead>
    <Tabs value={tab} onChange={(t) => setSp({ tab: t }, { replace: true })} tabs={[["findings", "Companies"], ["plan", "Plan"], ["runs", `Runs (${runs.data?.total ?? 0})`], ["criteria", "Criteria"], ["notes", "Notes"]]} />
    {tab === "findings" && <Findings p={p} />}{tab === "plan" && <Plan p={p} />}{tab === "notes" && <Panel title="Notes"><Notes type="project" id={p.id} /></Panel>}
    {tab === "runs" && <Panel title="Runs" actions={(runs.data?.items.length ?? 0) > 1 && <label>Show run <select value={runId} onChange={(e) => setChosen(e.target.value)}>{runs.data!.items.map((r: Row) => <option key={r.id} value={r.id}>{dateTime(r.created_at)}, {words(r.state)}</option>)}</select></label>}>{runId ? <Run id={runId} key={runId} /> : <Empty>No run yet. Approve a plan, then start a run from the Plan tab.</Empty>}</Panel>}
    {tab === "criteria" && <Criteria p={p} />}</>}</State>;
}
function Criteria({ p }: { p: Row }) {
  const c = p.criteria, revs = useApi<Row[]>(`/projects/${p.id}/revisions`);
  return <div className="cols"><Panel title="Criteria"><Facts rows={[["Way of working", mode(p.mode)], ["Looking for", c.target_role === "supplier" ? "Suppliers" : "Buyers"], ["Categories", list(c.categories)], ["Countries", list(c.countries?.map(country))], ["Languages", list(c.languages)], ["Business types", list(c.business_types)], ["Keywords", list([...(c.product_terms ?? []), ...(c.keywords ?? [])])], ["Excluded words", list(c.negative_keywords)], ["Excluded websites", list(c.excluded_domains)], ["Specifications", list(Object.entries(c.specs ?? {}).map(([k, v]) => `${k}: ${v}`))], ["Highest MOQ", c.max_moq ? num(c.max_moq) : ""], ["Websites to examine", list(c.seed_urls)], ["Assumptions", c.assumptions], ["Limits", `${p.limits.max_queries} searches, ${p.limits.max_pages} pages, ${p.limits.max_leads} companies`]]} /></Panel>
    <Panel title="Earlier versions"><ul className="plain">{revs.data?.map((r) => <li key={r.number}>Version {r.number}<div className="small">{dateTime(r.created_at)}: {r.snapshot.title}, {list(r.snapshot.criteria.countries)}</div></li>)}</ul></Panel></div>;
}

export function Matches() {
  const f = useFilters(), ps = useApi("/projects?size=100"), items: Row[] = ps.data?.items ?? [], id = f.values.project ?? items.find((p) => p.companies)?.id ?? items[0]?.id, p = useApi(id ? `/projects/${id}` : null);
  return <><PageHead title="Matches" sub="Compare how companies fit a project. Fit, evidence, contact channel and permission to write are four separate things." /><State q={ps} empty="Create a research project first."><Filters><Pick label="Project" any={null} value={id} options={items.map((x) => [x.id, x.title])} onChange={(project) => f.set({ project })} /></Filters>{p.data && <Findings key={id} p={p.data} />}</State></>;
}

export function Compare() {
  const { id } = useParams(), [sp] = useSearchParams(), q = useApi<Row[]>(`/projects/${id}/compare${query({ ids: sp.getAll("ids") })}`), rows = q.data ?? [];
  const claim = (r: Row, f: string) => { const c = r.claims.filter((x: Row) => x.field === f); return c.length ? c.map((x: Row) => <div key={x.id}>{x.field === "country" ? country(x.value) : String(x.value)} <Badge value={x.state} />{x.evidence[0]?.url && <> <a className="small" href={x.evidence[0].url} target="_blank" rel="noopener noreferrer nofollow">source</a></>}</div>) : <span className="small">Unknown</span>; };
  const line = (label: string, f: (r: Row) => React.ReactNode) => <tr key={label}><th scope="row" style={{ whiteSpace: "normal", verticalAlign: "top" }}>{label}</th>{rows.map((r) => <td key={r.company.id}>{f(r)}</td>)}</tr>;
  return <><PageHead title="Compare companies" crumbs={[["Research projects", "/projects"], ["Project", `/projects/${id}`]]} /><Panel><State q={q}><div className="scroll"><table aria-label="Comparison"><thead><tr><th />{rows.map((r) => <th key={r.company.id}><Link to={`/companies/${r.company.id}`}>{r.company.name}</Link></th>)}</tr></thead><tbody>
    {line("Fit", (r) => <Score a={r.assessment} />)}{["country", "role", "business_type", "product_category", "moq", "certification"].map((f) => line(words(f), (r) => claim(r, f)))}
    {rows[0]?.assessment?.criteria.map((c: Row) => line(c.label, (r) => { const x = r.assessment?.criteria.find((y: Row) => y.key === c.key); return x ? <><Badge value={x.result} /> {num(x.points)} / {x.weight}<div className="small">{x.detail}</div></> : ""; }))}
    {line("Must-have rules", (r) => r.assessment?.hard_checks.map((h: Row, i: number) => <div key={i}><Badge value={h.state} /> <span className="small">{h.detail}</span></div>))}{line("Offers", (r) => (r.offers.length ? r.offers.map((o: Row) => <div key={o.id}>{o.product}: {o.unit_price ? `${num(o.unit_price)} ${o.currency}` : "price unknown"}, MOQ {num(o.moq)}</div>) : <span className="small">None</span>))}
    {line("Open questions", (r) => <ul style={{ margin: 0, paddingLeft: 16 }}>{r.assessment?.questions.map((x: string, i: number) => <li key={i} className="small">{x}</li>)}</ul>)}{line("Notes", (r) => r.notes.map((n: Row) => <div key={n.id} className="small">{n.body}</div>))}</tbody></table></div></State></Panel></>;
}
