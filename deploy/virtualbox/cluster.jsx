import React, {useState} from "react";

export function ClusterSetup({settings, apply}) {
  const [status,setStatus] = useState("");
  const phase = settings.phase;
  const cfg = settings.cluster || {};
  const primary = cfg.local === cfg.node1;
  const fence = phase === "node ready" && primary;
  const activate = phase === "fence configured" && primary;
  async function prepare(e) {
    e.preventDefault();
    await apply("ha", {...Object.fromEntries(new FormData(e.currentTarget)), step:"prepare"});
  }
  function field(label, name, placeholder) {
    return <label>{label}<input required name={name} defaultValue={cfg[name] || ""} placeholder={placeholder}/></label>;
  }
  return <><p>Automatic failover uses Pacemaker, a shared ext4 application disk, a separate SBD fencing disk and a tested watchdog on each node.</p>
    {phase && <p>Local commissioning stage: <strong>{phase}</strong></p>}
    {phase && <><button onClick={async()=>{try{const r=await fetch("/api/cluster-status");if(!r.ok) throw Error();setStatus((await r.json()).text);}catch{setStatus("Unable to retrieve cluster status.");}}}>Read cluster status</button>{status && <pre>{status}</pre>}</>}
    {(!phase || phase==="preparing") && <form onSubmit={prepare}>
      {field("Preferred node name","node1","cxop-vm1")}{field("Second node name","node2","cxop-vm2")}
      {field("This node’s cluster name","local","cxop-vm1")}{field("Floating service DNS name","dns","grafana.example.org")}
      {field("Floating IPv4 address and prefix","vip","192.168.0.120/24")}
      {field("Shared ext4 device","data_device","/dev/disk/by-id/...")}{field("Initialized SBD device","sbd_device","/dev/disk/by-id/...")}
      {field("Approved fencing timeout","timeout","120s")}
      <button>Prepare automatic HA on this node</button></form>}
    {phase==="packages installed" && <form onSubmit={e=>{e.preventDefault();apply("ha",{step:"node",...Object.fromEntries(new FormData(e.currentTarget))});}}>
      <p>Supply the production site configuration, TLS files and workspace credentials. Prepare the shared Grafana and outbox directories as described in the <a target="_blank" rel="noreferrer" href="/administrator/installation/">installation guide</a>.</p>
      <label>Tested watchdog device<input name="watchdog" defaultValue="/dev/watchdog" required/></label>
      <label>Set pcsd hacluster password (leave blank to retain existing)<input name="password" type="password" autoComplete="new-password"/></label>
      <button>Validate devices and prepare node services</button></form>}
    {phase==="node ready" && !primary && <p>Continue on the preferred node after both nodes reach this stage.</p>}
    {fence && <><form onSubmit={e=>{e.preventDefault();const password=new FormData(e.currentTarget).get("password");apply("ha",{step:"bootstrap",password,confirmed:true});}}>
      <h3>New cluster</h3><label>Shared pcsd hacluster password<input name="password" required type="password" autoComplete="off"/></label>
      <label><input required type="checkbox"/>Both nodes are prepared and their watchdogs have been tested.</label><button>Create and start cluster</button></form>
      <h3>Running cluster</h3><form onSubmit={e=>{e.preventDefault();apply("ha",{step:"fence",confirmed:true});}}>
      <label><input type="checkbox" required/>Both nodes belong to this cluster and use the selected SBD device.</label><button>Configure SBD fencing</button></form></>}
    {activate && <form onSubmit={e=>{e.preventDefault();apply("ha",{step:"activate",confirmed:true});}}>
      <label><input type="checkbox" required/>I verified fencing in both directions, both production profiles and the prepared, unmounted shared filesystem.</label>
      <button>Register automatic failover group</button></form>}
    {phase==="group registered" && <p>Verify the floating service address, active owner and fenced takeover in the Administrator Guide.</p>}
  </>;
}
