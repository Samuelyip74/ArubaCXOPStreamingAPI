import React, {useEffect, useState} from "react";
import {createRoot} from "react-dom/client";

import {pages, Diagnostics, Backups, Updates} from "./operations";

import {FirstBoot} from "./firstboot";
import {ClusterSetup, SharedHA} from "./cluster";
import {WorkspacePanel} from "./workspaces";

function currentPage() {
  const id = location.hash.slice(1);
  return pages.some(([key]) => key === id && id !== "docs") ? id : "workspace";
}

function field(label, name, value, type = "text") {
  return <label>{label}<input name={name} defaultValue={value} type={type}/></label>;
}

function PlannedHA({cfg,apply,pending}) {
  const running = cfg.phase==="running";
  const takeover = cfg.initial==="standby" || cfg.phase==="released";
  function action(operation,label,confirmation) {
    return <form key={operation+cfg.phase} onSubmit={e=>{
      e.preventDefault();
      apply("handoff",{operation,confirmed:true});
    }}>
      <label><input type="checkbox" required/>{confirmation}</label>
      <button disabled={pending}>{label}</button>
    </form>;
  }
  return <section><h2>Planned HA / {running?"Active":cfg.attached?"Disk mounted":takeover?"Standby":"Active setup"}</h2>
    <p>Initial role {cfg.initial} / {cfg.days} days retention / Grafana HTTPS port {cfg.grafana_port}</p>
    <p>Application disk UUID <code>{cfg.uuid}</code></p>
    {pending && <p>Confirm the management address below before continuing.</p>}
    {running && <p><a href="#workspace">Configure workspaces and sites, then launch Grafana</a></p>}
    {!running && <><p>{takeover?"Release the disk on the current owner first. Move the same disk to this VM, then start it here. Verify the same Schools dashboard and fresh samples.":"Start Grafana and storage now. Add collectors in Workspace Configuration."}</p>
      {action("start",takeover?"Test failover / Start application":"Start application","Only this VM has the application disk attached.")}</>}
    {cfg.attached && <><h3>Planned failover</h3><p>Stopping interrupts collection. Wait for release before moving the disk to the other VM.</p>
      {action("release","Stop application and release disk","I am ready to stop services and unmount the disk.")}</>}
    {cfg.phase==="released" && <p>Disk released. Detach it here before attaching it to the other VM.</p>}
  </section>;
}

function Portal() {
  const [requestedPage, setPage] = useState(currentPage);
  useEffect(() => {
    const move = () => {setPage(currentPage()); setMessage("");};
    window.addEventListener("hashchange", move);
    return () => window.removeEventListener("hashchange", move);
  }, []);
  const [view, setView] = useState(null);
  const [mode, setMode] = useState("");
  const [haPolicy, setHaPolicy] = useState("automatic");
  const [role, setRole] = useState("vm1");
  const [message, setMessage] = useState("");
  const [signIn,setSignIn] = useState("");
  const [busy, setBusy] = useState(false);
  async function load() {
    const r = await fetch("/api/state");
    if (!r.ok) throw Error("Could not read appliance settings.");
    const state = await r.json();
    if (!location.hash && (!state.settings.role || ["cluster","handoff","san"].includes(state.settings.role))) setPage("system");
    setView(state);
    if (state.settings.role) {
      setMode(state.settings.role === "standalone" ? "standalone" : "ha");
      setHaPolicy(state.settings.role === "cluster" ? "automatic" : "pair");
      setRole(state.settings.role);
    }
  }
  useEffect(() => {load().catch(e => setMessage(e.message));}, []);
  async function apply(path, data) {
    setBusy(true); setMessage("Applying changes…");
    try {
      const r = await fetch("/api/" + path, {method:"POST",headers:{"Content-Type":"application/json","X-CXOP":"portal"},body:JSON.stringify(data)});
      const result = await r.json();
      if (!r.ok) throw Error(result.error || "Request failed.");
      if (data.portal_password || path==="password" || result.portal_password_changed) {
        const address=data.management?.address?.split("/")[0];
        setSignIn(address ? "https://"+address+":9443/#system" : location.href.split("#")[0]+"#system");
        return result;
      }
      await load();
      const messages = {
        "test-workspace": "Inventory connection verified.",
        import: "Workspace imported. Open Schools in Grafana to inspect incoming telemetry.",
        "check-update": "Release media checked.",
        "install-update": "Installation started. Refresh after the portal restarts and check the installed build."
      };
      setMessage(messages[path] || "Changes applied.");
      return result;
    } catch (e) {
      setMessage(e.message);
      if(path==="handoff" || path==="san") await load().catch(()=>setMessage("Refresh to verify disk ownership."));
    }
    finally {setBusy(false);}
  }
  function form(event) {event.preventDefault();return Object.fromEntries(new FormData(event.target));}
  const cfg = view?.settings || {};
  const planned = cfg.role === "handoff";
  const san = cfg.role==="san";
  useEffect(()=>{
    if(!san || busy) return;
    const timer=setInterval(()=>load().catch(()=>setMessage("Unable to refresh cluster status.")),15000);
    return ()=>clearInterval(timer);
  },[san,busy]);
  const commissioned = san ? !!cfg.status?.local_owner : planned ? cfg.phase==="running" : cfg.role === "cluster"
    ? (cfg.phase === "group registered" || (cfg.phase === "node ready" && cfg.cluster?.local === cfg.cluster?.node2))
    : ["standalone","vm1","vm2"].includes(cfg.role);
  const page = commissioned && !((planned || san) && requestedPage==="backup") && !(san && requestedPage==="update") ? requestedPage : "system";
  const navigation = commissioned ? pages.filter(([id])=>san?!["backup","update"].includes(id):!planned || id!=="backup") : pages.filter(([id])=>id==="system" || id==="docs");
  useEffect(()=>{
    if (view && !commissioned && requestedPage !== "system") {
      history.replaceState(null, "", "#system");
      setPage("system");
    } else if (view && !commissioned && location.hash && location.hash !== "#system") {
      history.replaceState(null, "", "#system");
    }
  }, [view, commissioned, requestedPage]);
  const title = pages.find(([id])=>id===page)[1];
  if (signIn) return <main><h1>Portal password saved</h1><p>Sign in as <strong>admin</strong> with your new portal password to continue.</p>
    <button onClick={()=>{if(new URL(signIn).origin===location.origin)location.reload();else location.assign(signIn);}}>Sign in to the portal</button></main>;
  return <><header><strong>CXOP</strong><span>Appliance Administration</span><small>{cfg.role && cfg.role.toUpperCase() + " / "}admin</small></header>
    <div className="shell"><nav aria-label="Appliance navigation">{navigation.map(([id,name])=>
      id==="docs" ? <a key={id} href="/administrator/" target="_blank" rel="noopener noreferrer">{name}</a> : <a key={id} aria-current={id===page?"page":undefined} href={"#"+id}>{name}</a>)}</nav>
    <main><h1>{title}</h1>
    {message && <output aria-live="polite">{message}</output>}
    {view && <fieldset disabled={busy} style={{border:0,padding:0}}>
    {page==="system" && <>{!cfg.role ? <FirstBoot apply={apply}/> : san ? <SharedHA cfg={cfg} apply={apply} pending={view.pending} refresh={load}/> : planned ? <PlannedHA cfg={cfg} pending={view.pending} apply={apply}/> : <section><h2>{cfg.role ? "Node configuration" : "First-time setup"}</h2>
    <label>Deployment mode<select value={mode} disabled={!!cfg.role} onChange={e=>setMode(e.target.value)}>
    <option value="" disabled>Choose a deployment mode</option><option value="ha">High availability</option>
    <option value="standalone">Standalone</option></select></label>
    {mode==="ha" && <label>HA configuration<select value={haPolicy} disabled={!!cfg.role} onChange={e=>setHaPolicy(e.target.value)}>
    <option value="automatic">Automatic failover (Pacemaker and SBD)</option><option value="pair">Replicated laptop pair (fixed roles)</option></select></label>}
    {mode==="ha" && haPolicy==="automatic" && <ClusterSetup settings={cfg} apply={apply}/>}
    {(mode==="standalone" || (mode==="ha" && haPolicy==="pair")) && <form onSubmit={e=>{const d=form(e);apply("setup",{...d,role:mode==="standalone"?"standalone":role,days:Number(d.days)});}}>
    {mode==="standalone" && <p>This node runs the collectors, Grafana and local metrics storage.</p>}
    {mode==="ha" && <>
    <label>Node role<select value={role} disabled={!!cfg.role} onChange={e=>setRole(e.target.value)}>
    <option value="vm1">VM1 · Collector and Grafana</option><option value="vm2">VM2 · Metrics replica</option></select></label>
    <p>Configure VM2 first. Both nodes use the dedicated VirtualBox link for metric replication.</p>
    <div key={role}>{field("Private replication address (CIDR)","address",cfg.address || (role==="vm1"?"10.77.0.1/24":"10.77.0.2/24"))}
    {field("Peer replication address (CIDR)","peer",cfg.peer || (role==="vm1"?"10.77.0.2/24":"10.77.0.1/24"))}</div>
    </>}
    {field("Metrics retention (days)","days",cfg.days || 7,"number")}
    {!cfg.role && field("Initial Grafana admin password","grafana","","password")}
    <button>{cfg.role?"Apply settings":"Commission node"}</button></form>}</section>}
    {cfg.role && (!san || view.pending) && <section><details open><summary>Management network</summary><p>DHCP uses the bridged Windows interface. To use a static address, enter all three values. Reopen this portal at the new address and confirm within two minutes.</p>
    {!san && <form onSubmit={e=>apply("network",form(e))}>{field("Management address with prefix (blank for DHCP)","address","")}
    {field("Gateway","gateway","")}{field("DNS servers (comma-separated)","dns","")}<button>Apply address</button></form>}
    {view.pending && <button onClick={()=>apply("confirm",{})}>Confirm reachable address</button>}</details></section>}
    {cfg.role && <section><details><summary>Portal administrator</summary><form onSubmit={e=>apply("password",form(e))}>
    {field("New password for admin","password","","password")}<button>Update password</button></form></details></section>}</>}
    {["monitor","logs"].includes(page) && <Diagnostics key={page} page={page} services={view.services} apply={apply}/>}
    {page==="backup" && <Backups cfg={cfg} apply={apply} report={setMessage}/>}
    {page==="update" && <Updates release={view.release} apply={apply}/>}
    {page==="workspace" && <WorkspacePanel view={view} apply={apply} report={setMessage}/>}
    </fieldset>}</main></div></>;
}
createRoot(document.getElementById("root")).render(<Portal/>);

