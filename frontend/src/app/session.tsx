import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, getOrg, setCsrf, setOrg, type Row } from "../api/client";
import { setZone } from "../api/format";
import { Note } from "../components/ui";

type Session = { me: Row; org: Row; can: (p: string) => boolean; switchOrg: (id: string) => void; signOut: () => void; reload: () => Promise<void> };
const Ctx = createContext<Session>(null as unknown as Session);
export const useSession = () => useContext(Ctx);

export function SessionGate({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Row | null | undefined>(undefined), [orgId, setId] = useState(getOrg()), [offline, setOffline] = useState(""), qc = useQueryClient();
  const accept = (m: Row) => {
    setCsrf(m.csrf_token);
    const o = m.organizations.find((x: Row) => x.id === getOrg()) ?? m.organizations[0];
    if (o) { setOrg(o.id); setId(o.id); setZone(o.timezone); }
    setMe(m);
  };
  const load = async () => { try { accept(await api("GET", "/auth/me")); setOffline(""); } catch (e) { if (e instanceof ApiError && e.status === 401) setMe(null); else setOffline((e as Error).message); } };
  useEffect(() => { void load(); const out = () => { qc.clear(); setMe(null); }; window.addEventListener("tp:signed-out", out); return () => window.removeEventListener("tp:signed-out", out); }, []);
  if (offline) return <div className="login"><main><h1>TradePilot AI</h1><Note tone="bad">{offline}</Note><button className="btn go" onClick={() => void load()}>Try again</button></main></div>;
  if (me === undefined) return <p className="empty" style={{ padding: 30 }}>Loading…</p>;
  if (me === null) return <Login onDone={accept} />;
  const org = me.organizations.find((o: Row) => o.id === orgId);
  if (!org) return <div className="login"><main><h1>No organization</h1><p>Your account does not belong to an organization yet. Ask an owner to add you.</p></main></div>;
  return <Ctx.Provider value={{
    me, org, can: (p) => org.permissions.includes(p), reload: load,
    switchOrg: (id) => { setOrg(id); setId(id); setZone(me.organizations.find((o: Row) => o.id === id)?.timezone); qc.clear(); },
    signOut: () => { void api("POST", "/auth/logout").catch(() => {}).then(() => { qc.clear(); setMe(null); }); },
  }}>{children}</Ctx.Provider>;
}

function Login({ onDone }: { onDone: (m: Row) => void }) {
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  return <div className="login"><main><h1>TradePilot AI</h1><p className="small">Trade research, sourcing and reviewed outreach.</p>
    <form className="tight" style={{ gap: 12 }} onSubmit={async (e) => { e.preventDefault(); setBusy(true); setError(""); const f = new FormData(e.currentTarget); try { onDone(await api("POST", "/auth/login", { email: f.get("email"), password: f.get("password") })); } catch (x) { setError((x as Error).message); setBusy(false); } }}>
      <label className="field"><span>Email</span><input name="email" type="email" autoComplete="username" required autoFocus /></label>
      <label className="field"><span>Password</span><input name="password" type="password" autoComplete="current-password" required /></label>
      {error && <Note tone="bad">{error}</Note>}<button className="btn go" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button></form></main></div>;
}
