import React, {useEffect, useState} from "react";

import {BackupPolicy} from "./backup";

export const pages = [
  ["workspace", "Workspace Configuration"], ["system", "System Settings"],
  ["monitor", "Service Monitoring"], ["logs", "Logs"], ["backup", "Backup and Restore"],
  ["update", "Software Update"], ["docs", "Documentation"]
];

export function Diagnostics({page, services, apply}) {
  const [source, setSource] = useState("portal");
  const [content, setContent] = useState(null);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const monitoring = page === "monitor";
  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function read() {
      try {
        const url = monitoring ? "/api/services" : "/api/logs?source=" + encodeURIComponent(source);
        const response = await fetch(url, {signal:controller.signal});
        const data = await response.json();
        if (!response.ok) throw Error(data.error);
        setContent(data);
        setError("");
      } catch(e) {
        if (!controller.signal.aborted) setError(e.message);
      } finally {
        if (monitoring && !controller.signal.aborted) timer = setTimeout(read, 15000);
      }
    }
    setContent(null);
    read();
    return () => {controller.abort(); clearTimeout(timer);};
  }, [monitoring, source, refresh]);
  return <section><h2>{monitoring ? "Local services" : "Recent log entries"}</h2>
    {monitoring ? <p>Service state refreshes every 15 seconds. Reload configuration recreates the container with its saved Compose settings.</p> :
      <label>Log source<select value={source} onChange={e=>setSource(e.target.value)}>
      {["system","kernel","network","docker","containerd","portal","update","backup-job","backup-timer",...services].map(name=><option key={name}>{name}</option>)}</select></label>}
    <button onClick={()=>setRefresh(n=>n+1)}>Refresh</button>
    {error && <p role="alert">{error}</p>}
    {content === null && !error && <p>Loading…</p>}
    {monitoring && Array.isArray(content) && <table><thead><tr><th>Service</th><th>State</th><th>Details</th><th>Actions</th></tr></thead>
      <tbody>{content.map(row=><tr key={row.container || row.service}><td>{row.container || row.service}</td><td>{row.state}</td><td>{row.detail}</td><td>{row.actions?.map(op=><button key={op} onClick={async()=>{if(window.confirm(op+" "+row.service+" on this node?")) {await apply("service-action",{service:row.service,operation:op});setRefresh(n=>n+1);}}}>{op}</button>)}</td></tr>)}</tbody></table>}
    {!monitoring && content && <pre>{content.text || "No entries for this service."}</pre>}
  </section>;
}

export function Backups({cfg, apply, report}) {
  const [backup, setBackup] = useState(null);
  async function choose(event) {
    setBackup(null);
    try {
      const file = event.target.files[0];
      if (!file) return;
      if (file.size > 500000) throw Error("This file exceeds the configuration backup limit.");
      const data = JSON.parse(await file.text());
      if (data.format !== "cxop-settings-v1" || data.node?.role !== cfg.role)
        throw Error("Select a CXOP backup matching this node role.");
      setBackup(data);
    } catch(e) {report(e.message);}
  }
  return <><BackupPolicy apply={apply} commissioned={!!cfg.role}/><section><h2>Configuration backup</h2><p>Download this node’s replication addresses, metrics retention and workspace definitions. Credentials, management connectivity and telemetry are maintained separately.</p>
    {cfg.role && cfg.role !== "cluster" ? <a className="action" href="/api/backup" download>Download configuration</a> : <p>Commission the node in System Settings to enable backups.</p>}
    </section>{cfg.role && cfg.role !== "cluster" && <section><h2>Restore configuration</h2>
    <label>Backup file<input type="file" accept=".json" onChange={choose}/></label>
    {backup && <><p>Apply {backup.node.peer && `replication addresses ${backup.node.address} and ${backup.node.peer}, with`} {backup.node.days} days of retention on {cfg.role.toUpperCase()}. Workspace services may restart.</p>
    <button onClick={async()=>{if (await apply("restore",{backup})) setBackup(null);}}>Restore these settings</button></>}</section>}</>;
}

export function Updates({release, apply}) {
  const [media, setMedia] = useState(null);
  return <section><h2>Installed portal</h2>
    <p>Version {release.version} build {String(release.build).padStart(2,"0")}</p>
    <p>Attach a trusted CXOP portal release ISO to this VM’s first optical drive. Check the package before installing it.</p>
    <button onClick={async()=>{setMedia(null); const data=await apply("check-update",{}); if(data) setMedia(data);}}>Check release media</button>
    {media && <><h3>Release {media.version}</h3><pre>SHA-256  {media.sha256}</pre>
    {media.newer ? <button onClick={()=>apply("install-update",{sha256:media.sha256})}>Install portal update</button>
    : <p>The installed version is current or newer than this disc.</p>}</>}</section>;
}
