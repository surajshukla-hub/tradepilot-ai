import { lazy, Suspense, useState } from "react";
import { Link, NavLink, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { api, type Row } from "../api/client";
import { dateTime } from "../api/format";
import { Ask, Button, Empty, Form, PageHead, ReasonAsk, State, useAction, useApi } from "../components/ui";
import { useSession } from "./session";

const load = (f: () => Promise<any>, name: string) => lazy(() => f().then((m) => ({ default: m[name] })));
const research = () => import("../pages/research"), companies = () => import("../pages/companies"), outreach = () => import("../pages/outreach"), sourcing = () => import("../pages/sourcing"), work = () => import("../pages/work"), settings = () => import("../pages/settings");
const P: Record<string, any> = {
  Overview: load(work, "Overview"), Projects: load(research, "Projects"), Project: load(research, "Project"), Matches: load(research, "Matches"), Compare: load(research, "Compare"),
  Companies: load(companies, "Companies"), Company: load(companies, "Company"), Duplicates: load(companies, "Duplicates"), Products: load(companies, "Products"), Product: load(companies, "Product"), Catalogue: load(companies, "Catalogue"), Document: load(companies, "DocumentPage"),
  Crm: load(work, "Crm"), Opportunity: load(work, "Opportunity"), Tasks: load(work, "Tasks"), Inbox: load(work, "Inbox"), Thread: load(work, "Thread"), Knowledge: load(work, "Knowledge"), Source: load(work, "SourcePage"), Reports: load(work, "Reports"), Jobs: load(work, "Jobs"), Job: load(work, "JobPage"),
  Drafts: load(outreach, "Drafts"), Draft: load(outreach, "DraftPage"), Campaigns: load(outreach, "Campaigns"), Campaign: load(outreach, "CampaignPage"), Messages: load(outreach, "Messages"), Message: load(outreach, "MessagePage"),
  Rfqs: load(sourcing, "Rfqs"), Rfq: load(sourcing, "RfqPage"), Requirement: load(sourcing, "RequirementPage"), Economics: load(sourcing, "Economics"), Scenario: load(sourcing, "ScenarioPage"), Settings: load(settings, "Settings"),
};
const NAV: ([string, string] | null)[] = [["/", "Overview"], ["/projects", "Research projects"], ["/companies", "Companies"], ["/products", "Products and catalogues"], ["/matches", "Matches"], null, ["/crm", "Deal pipeline"], ["/outreach", "Outreach"], ["/inbox", "Inbox"], ["/rfqs", "RFQs and quotes"], ["/economics", "Trade economics"], null, ["/knowledge", "Knowledge and evidence"], ["/reports", "Analytics and reports"], ["/jobs", "Jobs and automation"], ["/settings", "Settings"]];

export function App() {
  const { me, org, can, switchOrg, signOut } = useSession(), nav = useNavigate(), at = useLocation();
  const sending = useApi("/sending", { refetchInterval: 15_000 }), unread = useApi("/threads?unread=true&size=1", { refetchInterval: 20_000 });
  const stop = useAction((b: { active: boolean; reason: string }) => api("POST", "/sending/stop", b), "Emergency stop updated");
  const s = sending.data ?? me.sending;
  return <div className="shell">
    <a className="skip" href="#main">Skip to content</a>
    <aside className="side"><div className="brand">TradePilot AI</div><nav aria-label="Main">{NAV.map((n, i) => n ? <NavLink key={n[0]} to={n[0]} end={n[0] === "/"}>{n[1]}{n[0] === "/inbox" && !!unread.data?.total && <span className="count" aria-label={`${unread.data.total} unread`}>{unread.data.total}</span>}</NavLink> : <hr key={i} />)}</nav></aside>
    <div className="main">
      <div className={`mode ${s.stopped ? "stopped" : s.mode}`}><span>{s.stopped ? `EMERGENCY STOP is active: ${s.stop_reason}. No message will be sent.` : s.detail}</span><span className="grow" />{org.synthetic && <span>All records here are synthetic</span>}
        {can("outreach.campaign") && (s.stopped ? can("admin") && <ReasonAsk label="Release the stop" kind="go" text="Paused campaigns stay paused until someone resumes them." run={(reason) => stop.mutateAsync({ active: false, reason })} /> : s.mode !== "disabled" && <ReasonAsk label="Stop all sending" text="No further message starts, in any campaign or organization. A message already handed to the mail server cannot be recalled." run={(reason) => stop.mutateAsync({ active: true, reason })} />)}</div>
      <div className="bar"><form role="search" onSubmit={(e) => { e.preventDefault(); const q = new FormData(e.currentTarget).get("q"); if (q) nav(`/knowledge?q=${encodeURIComponent(String(q))}`); }}><input name="q" type="search" aria-label="Search all records and sources" placeholder="Search records and sources" /></form>
        <div className="right">{me.organizations.length > 1 && <select aria-label="Organization" value={org.id} onChange={(e) => { switchOrg(e.target.value); nav("/"); }}>{me.organizations.map((o: Row) => <option key={o.id} value={o.id}>{o.display_name}</option>)}</select>}<Notifications /><Account name={me.user.display_name} signOut={signOut} /></div></div>
      <main id="main" className="page" key={org.id + at.pathname.split("/").slice(0, 3).join("/")}><Suspense fallback={<p className="empty">Loading…</p>}><Routes>
        <Route path="/" element={<P.Overview />} /><Route path="/projects" element={<P.Projects />} /><Route path="/projects/:id" element={<P.Project />} /><Route path="/projects/:id/compare" element={<P.Compare />} />
        <Route path="/companies" element={<P.Companies />} /><Route path="/companies/duplicates" element={<P.Duplicates />} /><Route path="/companies/:id" element={<P.Company />} />
        <Route path="/products" element={<P.Products />} /><Route path="/products/:id" element={<P.Product />} /><Route path="/catalogue" element={<P.Catalogue />} /><Route path="/catalogue/:id" element={<P.Document />} /><Route path="/matches" element={<P.Matches />} />
        <Route path="/crm" element={<P.Crm />} /><Route path="/crm/:id" element={<P.Opportunity />} /><Route path="/tasks" element={<P.Tasks />} />
        <Route path="/outreach" element={<P.Drafts />} /><Route path="/outreach/drafts/:id" element={<P.Draft />} /><Route path="/outreach/campaigns" element={<P.Campaigns />} /><Route path="/outreach/campaigns/:id" element={<P.Campaign />} /><Route path="/outreach/messages" element={<P.Messages />} /><Route path="/outreach/messages/:id" element={<P.Message />} />
        <Route path="/inbox" element={<P.Inbox />} /><Route path="/inbox/:id" element={<P.Thread />} /><Route path="/rfqs" element={<P.Rfqs />} /><Route path="/rfqs/:id" element={<P.Rfq />} /><Route path="/requirements/:id" element={<P.Requirement />} />
        <Route path="/economics" element={<P.Economics />} /><Route path="/economics/:id" element={<P.Scenario />} /><Route path="/knowledge" element={<P.Knowledge />} /><Route path="/knowledge/sources/:id" element={<P.Source />} /><Route path="/reports" element={<P.Reports />} />
        <Route path="/jobs" element={<P.Jobs />} /><Route path="/jobs/:id" element={<P.Job />} /><Route path="/settings" element={<Navigate to="/settings/organization" replace />} /><Route path="/settings/:tab" element={<P.Settings />} />
        <Route path="*" element={<><PageHead title="Page not found" /><Empty>This address does not exist. <Link to="/">Go to the overview</Link></Empty></>} />
      </Routes></Suspense></main>
    </div>
  </div>;
}

function Notifications() {
  const { can } = useSession(), count = useApi("/notifications?unread=true&size=1", { refetchInterval: 20_000 }), [open, setOpen] = useState(false), all = useApi(open ? "/notifications?size=30" : null);
  const read = useAction(() => api("POST", "/notifications/read"));
  return <><Button kind="quiet" onClick={() => setOpen(!open)} aria-expanded={open}>Notifications{count.data?.total ? ` (${count.data.total})` : ""}</Button>{open && <div className="panel" style={{ position: "absolute", right: 20, top: 92, width: "min(400px, 92vw)", maxHeight: "70vh", overflow: "auto", zIndex: 20, border: "1px solid var(--line)" }}>
    <header><h2>Notifications</h2>{can("crm") && <Button kind="quiet" onClick={() => read.mutate()}>Mark all read</Button>}<Button kind="quiet" onClick={() => setOpen(false)}>Close</Button></header>
    <State q={all} empty="Nothing new."><ul className="plain">{all.data?.items.map((n: Row) => <li key={n.id}>{n.link ? <Link to={n.link} onClick={() => setOpen(false)}>{n.title}</Link> : n.title}<div className="small">{n.body} {dateTime(n.created_at)}{!n.read_at && ", new"}</div></li>)}</ul></State></div>}</>;
}
function Account({ name, signOut }: { name: string; signOut: () => void }) {
  return <Ask label={name} title="Your account" kind="quiet">{() => <PasswordForm signOut={signOut} />}</Ask>;
}
function PasswordForm({ signOut }: { signOut: () => void }) {
  const [ok, setOk] = useState(false);
  return <div className="stack"><Button onClick={signOut}>Sign out</Button><h3>Change password</h3>{ok ? <p>Password changed. Your other sessions were ended.</p> : <Form submit="Change password" fields={[{ name: "current_password", label: "Current password", type: "password", required: true }, { name: "new_password", label: "New password", type: "password", required: true, hint: "At least 12 characters" }]} onSubmit={async (v) => { await api("POST", "/auth/password", v); setOk(true); }} />}</div>;
}
