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

export function SharedHA({cfg,apply,pending,refresh}) {
  const {cluster:c,status:s,phase}=cfg;
  const [details,setDetails]=useState("");
  const member=s.members?.includes(c.local);
  const initial=cfg.initial==="active";
  const grafana="https://"+c.dns+":"+cfg.grafana_port+"/d/cxop-schools/schools";
  function stage(step,label,confirmation,auth=false) {
    return <form key={step} onSubmit={e=>{
      e.preventDefault();
      const form=e.currentTarget;
      const values=Object.fromEntries(new FormData(form));
      form.reset();
      apply("san",{...values,step,confirmed:true});
    }}>
      {step==="join" && <><label>Profile code from prepared Standby<input name="signature" required pattern="[a-f0-9]{64}"/></label>
        <label>Standby watchdog<input name="watchdog" required defaultValue="/dev/watchdog"/></label></>}
      {auth && <label>Shared pcsd hacluster password<input type="password" name="password" autoComplete="off" required minLength={12}/></label>}
      <label><input type="checkbox" required/>{confirmation}</label>
      <button disabled={pending}>{label}</button>
    </form>;
  }
  return <section><h2>Pacemaker HA / {c.local}</h2>
    <p>Initial role {cfg.initial} / Local stage {phase}</p>
    <p>Service owner <strong>{s.owner || "Awaiting cluster status"}</strong> / {s.paired?"Both nodes eligible":"Redundancy unavailable"}</p>
    <p>{c.dns} / {c.vip} / {c.target} at {c.portal}</p>
    {cfg.initiator && <p>Local initiator <code>{cfg.initiator}</code></p>}
    {cfg.signature && <p>Profile code <code style={{overflowWrap:"anywhere"}}>{cfg.signature}</code></p>}
    <button type="button" onClick={async()=>{
      await refresh();
      const r=await fetch("/api/cluster-status");
      setDetails(r.ok?(await r.json()).text:"Cluster status unavailable");
    }}>Refresh cluster status</button>
    {details && <pre>{details}</pre>}
    {pending && <p>Confirm the management address below to continue.</p>}
    {phase==="configured" && stage("install","Install cluster and iSCSI tools","This is a new appliance with access to Ubuntu repositories.")}
    {phase==="installed" && stage("prepare","Connect LUNs and prepare node","I authorized this initiator on the target, verified the LUNs and tested the watchdog.",true)}
    {initial && ["prepared","created"].includes(phase) && stage("start","Start application with Pacemaker","No other cluster owns these LUNs. The data filesystem is empty and fencing has been validated.",true)}
    {!initial && phase==="prepared" && !member && <p>Leave this node online. Enter its profile code and watchdog path on Active to authorize the join.</p>}
    {s.local_owner && <><p><a href="#workspace">Configure workspaces and sites</a> / <a href={grafana} target="_blank" rel="noreferrer">Open Schools in Grafana</a></p>
      {initial && s.members?.length===1 && stage("join","Join prepared Standby","I verified the peer, matching storage and SBD settings, and tested both watchdogs.",true)}
      {s.paired && stage("test","Test failover","Allow a brief outage while Pacemaker moves the group and restores this node to eligibility.")}</>}
    {member && !s.local_owner && <p>Pacemaker manages takeover. Leave this VM powered on. Manage workspaces on the current service owner.</p>}
    {s.unavailable && <p>Cluster status unavailable. Check pcs and the node journal.</p>}
  </section>;
}
