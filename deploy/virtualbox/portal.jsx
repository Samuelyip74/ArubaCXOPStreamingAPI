import React, {useEffect, useState} from "react";
import {createRoot} from "react-dom/client";

import {pages, Diagnostics, Backups, Updates} from "./operations";

import {WorkspacePanel} from "./workspaces";

function currentPage() {
  const id = location.hash.slice(1);
  return pages.some(([key]) => key === id && id !== "docs") ? id : "workspace";
}

function field(label, name, value, type = "text") {
  return <label>{label}<input name={name} defaultValue={value} type={type}/></label>;
}

function Portal() {
  const [page, setPage] = useState(currentPage);
  useEffect(() => {
    const move = () => {setPage(currentPage()); setMessage("");};
    window.addEventListener("hashchange", move);
    return () => window.removeEventListener("hashchange", move);
  }, []);
  const [view, setView] = useState(null);
  const [role, setRole] = useState("vm1");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  async function load() {
    const r = await fetch("/api/state");
    if (!r.ok) throw Error("Could not read appliance settings.");
    const state = await r.json();
    if (!location.hash && !state.settings.role) setPage("system");
    setView(state);
    setRole(state.settings.role || "vm1");
  }
  useEffect(() => {load().catch(e => setMessage(e.message));}, []);
  async function apply(path, data) {
    setBusy(true); setMessage("Applying changes…");
    try {
      const r = await fetch("/api/" + path, {method:"POST",headers:{"Content-Type":"application/json","X-CXOP":"portal"},body:JSON.stringify(data)});
      const result = await r.json();
      if (!r.ok) throw Error(result.error || "Request failed.");
      await load();
      const messages = {
        "test-workspace": "Inventory connection verified.",
        import: "Workspace imported. Open Schools in Grafana to inspect incoming telemetry.",
        "check-update": "Release media checked.",
        "install-update": "Installation started. Refresh after the portal restarts and check the installed build."
      };
      setMessage(messages[path] || "Changes applied.");
      return result;
    } catch (e) {setMessage(e.message);}
    finally {setBusy(false);}
  }
  function form(event) {event.preventDefault();return Object.fromEntries(new FormData(event.target));}
  const cfg = view?.settings || {};
  const title = pages.find(([id])=>id===page)[1];
  return <><header><strong>CXOP</strong><span>Appliance Administration</span><small>{cfg.role && cfg.role.toUpperCase() + " / "}admin</small></header>
    <div className="shell"><nav aria-label="Appliance navigation">{pages.map(([id,name])=>
      id==="docs" ? <a key={id} href="/administrator/" target="_blank" rel="noopener noreferrer">{name}</a> : <a key={id} aria-current={id===page?"page":undefined} href={"#"+id}>{name}</a>)}</nav>
    <main><h1>{title}</h1>
    {message && <output aria-live="polite">{message}</output>}
    {view && <fieldset disabled={busy} style={{border:0,padding:0}}>
    {page==="system" && <><section><h2>{cfg.role ? "Node configuration" : "First-time setup"}</h2>
    <form onSubmit={e=>{const d=form(e);apply("setup",{...d,role,days:Number(d.days)});}}>
    <label>Node role<select value={role} disabled={!!cfg.role} onChange={e=>setRole(e.target.value)}>
    <option value="vm1">VM1 · Collector and Grafana</option><option value="vm2">VM2 · Metrics replica</option></select></label>
    <p>Configure VM2 first. Both nodes use the dedicated VirtualBox link for metric replication.</p>
    <div key={role}>{field("Private replication address (CIDR)","address",cfg.address || (role==="vm1"?"10.77.0.1/24":"10.77.0.2/24"))}
    {field("Peer replication address (CIDR)","peer",cfg.peer || (role==="vm1"?"10.77.0.2/24":"10.77.0.1/24"))}</div>
    {field("Metrics retention (days)","days",cfg.days || 7,"number")}
    {!cfg.role && field("Initial Grafana admin password","grafana","","password")}
    <button>{cfg.role?"Apply settings":"Commission node"}</button></form></section>
    <section><details open><summary>Management network</summary><p>DHCP uses the bridged Windows interface. To use a static address, enter all three values. Reopen this portal at the new address and confirm within two minutes.</p>
    <form onSubmit={e=>apply("network",form(e))}>{field("Management address with prefix (blank for DHCP)","address","")}
    {field("Gateway","gateway","")}{field("DNS servers (comma-separated)","dns","")}<button>Apply address</button></form>
    {view.pending && <button onClick={()=>apply("confirm",{})}>Confirm reachable address</button>}</details></section>
    <section><details><summary>Portal administrator</summary><form onSubmit={e=>apply("password",form(e))}>
    {field("New password for admin","password","","password")}<button>Update password</button></form></details></section></>}
    {["monitor","logs"].includes(page) && <Diagnostics key={page} page={page} services={view.services} apply={apply}/>}
    {page==="backup" && <Backups cfg={cfg} apply={apply} report={setMessage}/>}
    {page==="update" && <Updates release={view.release} apply={apply}/>}
    {page==="workspace" && <WorkspacePanel view={view} apply={apply} report={setMessage}/>}
    </fieldset>}</main></div></>;
}
createRoot(document.getElementById("root")).render(<Portal/>);

