import React, {useEffect, useState} from "react";

const steps = ["Deployment mode", "Network addresses", "Grafana", "Portal administrator password", "Review and apply"];
const defaults = {mode:"", policy:"san",initial:"active",ip1:"",ip2:"",target:"",storageIP:"",watchdog:"/dev/watchdog", role:"vm1", management:"dhcp", address:"", gateway:"", dns:"",
  localIP:"10.77.0.1/24", peerIP:"10.77.0.2/24", days:7, grafana_port:3000, grafana:"", confirm:"",
  node1:"", node2:"", local:"", vip:"", serviceDNS:"", data_device:"", sbd_device:"", timeout:"120s"};
const draftKey = "cxop.firstboot.v3";

function resume() {
  try {return JSON.parse(sessionStorage.getItem(draftKey)) || {};} catch {return {};}
}

export function FirstBoot({apply}) {
  const [d,setDraft] = useState(()=>({...defaults,...resume().values,grafana:"",confirm:"",portal:"",portalConfirm:""}));
  const [step,setStep] = useState(()=>Math.min(resume().step || 0,2));
  const [error,setError] = useState("");
  const automatic = d.mode==="ha" && d.policy==="automatic";
  const san = d.mode==="ha" && d.policy==="san";
  const pair = d.mode==="ha" && d.policy==="pair";
  useEffect(()=>{
    const {grafana,confirm,portal,portalConfirm,...values}=d;
    sessionStorage.setItem(draftKey,JSON.stringify({values,step}));
  },[d,step]);
  function set(k,v) {setDraft(old=>({...old,[k]:v}));setError("");}
  function field(label,key,type="text",props={}) {
    return <label>{label}<input required type={type} value={d[key]} onChange={e=>set(key,e.target.value)} {...props}/></label>;
  }
  function select(label,key,choices) {
    return <label>{label}<select required value={d[key]} onChange={e=>set(key,e.target.value)}>
      {choices.map(([v,title])=><option key={v} value={v} disabled={!v}>{title}</option>)}</select></label>;
  }
  async function next(e) {
    e.preventDefault();setError("");
    if(step===2 && d.grafana!==d.confirm){setError("The Grafana passwords must match.");return;}
    if(step===3 && d.portal!==d.portalConfirm){setError("The portal administrator passwords must match.");return;}
    if(step<steps.length-1){setStep(step+1);return;}
    const management=d.management==="static"?{address:d.address,gateway:d.gateway,dns:d.dns}:{};
    const common={management,portal_password:d.portal,grafana:d.grafana,grafana_port:Number(d.grafana_port)};
    const payload=automatic?{...common,step:"prepare",node1:d.node1,node2:d.node2,local:d.local,vip:d.vip,
      dns:d.serviceDNS,data_device:d.data_device,sbd_device:d.sbd_device,timeout:d.timeout}:
      san?{...common,role:"san",initial:d.initial,days:Number(d.days),node1:d.node1,node2:d.node2,
        ip1:d.ip1,ip2:d.ip2,portal:d.storageIP,target:d.target,vip:d.vip,dns:d.serviceDNS,
        data_device:d.data_device,sbd_device:d.sbd_device,timeout:d.timeout,watchdog:d.watchdog}:
      {...common,role:pair?d.role:"standalone",days:Number(d.days),...(pair?{address:d.localIP,peer:d.peerIP}:{})};
    if(await apply(automatic?"ha":"setup",payload))sessionStorage.removeItem(draftKey);
  }
  return <section className="commission"><aside><h2>Appliance setup</h2><p>Step {step+1} of {steps.length}</p>
    <ol>{steps.map((title,i)=><li key={title} aria-current={step===i?"step":undefined}><b>{i<step?"✓":i+1}</b>{title}</li>)}</ol></aside>
    <form onSubmit={next}><progress max={steps.length} value={step+1}/><h2>{steps[step]}</h2>
    {step===0 && <>{select("Deployment mode","mode",[["","Choose a mode"],["ha","High availability"],["standalone","Standalone"]])}
      {d.mode==="ha" && select("HA configuration","policy",[["san","Active / Standby (Pacemaker and shared iSCSI)"],["automatic","Production cluster with separate storage replicas"],["pair","Replicated laptop pair (fixed roles)"]])}
      {san && <>{select("Initial role","initial",[["active","Active"],["standby","Standby"]])}
        <p>Both nodes connect to the same two LUNs. Pacemaker mounts the application disk on one owner at a time. Provision the LUNs and test hardware watchdogs before starting.</p>
        {field("Active hostname","node1")}{field("Standby hostname","node2")}
        {field("iSCSI target IPv4 (TCP 3260)","storageIP")}{field("Target IQN","target")}
        {field("Ext4 data LUN (/dev/disk/by-id/scsi-...)","data_device")}
        {field("Initialized SBD LUN (/dev/disk/by-id/scsi-...)","sbd_device")}
        {field("Local watchdog","watchdog")}{field("Fencing timeout","timeout")}</>}
      {pair && <label>Node role<select value={d.role} onChange={e=>{const role=e.target.value;setDraft({...d,role,
        localIP:role==="vm1"?"10.77.0.1/24":"10.77.0.2/24",peerIP:role==="vm1"?"10.77.0.2/24":"10.77.0.1/24"});}}>
        <option value="vm1">VM1 · Collector and Grafana</option><option value="vm2">VM2 · Metrics replica</option></select></label>}
      {automatic && <>{field("Preferred node name","node1")}{field("Second node name","node2")}{field("This node’s cluster name","local")}
        {field("Shared ext4 device","data_device")}{field("Initialized SBD device","sbd_device")}{field("Approved fencing timeout","timeout")}</>}
      {!automatic && field("Metrics retention (days)","days","number",{min:1,max:3650})}</>}
    {step===1 && <>{select("Management addressing","management",[["dhcp","DHCP (automatic)"],["static","Static IPv4"]])}
      {d.management==="static" && <>{field("Management IPv4 address with prefix","address")}{field("Gateway","gateway")}{field("DNS servers (comma-separated)","dns")}</>}
      {pair && <>{field("Private replication address with prefix","localIP")}{field("Peer replication address with prefix","peerIP")}</>}
      {san && <>{field("Active cluster IPv4","ip1")}{field("Standby cluster IPv4","ip2")}
        <p>Use static or reserved addresses reachable by Corosync and pcsd.</p></>}
      {(automatic || san) && <>{field("Floating service IPv4 address with prefix","vip")}{field("Floating service DNS name","serviceDNS")}</>}</>}
    {step===2 && <>{field("Grafana HTTPS port","grafana_port","number",{min:1,max:65535})}
      {field("Grafana admin password","grafana","password",{autoComplete:"new-password",pattern:"[a-zA-Z0-9_.@+!\\-]{4,96}",title:"4–96 letters, digits or _.@+!-"})}
      {field("Confirm password","confirm","password",{autoComplete:"new-password"})}
      {pair && d.role==="vm2" && <p>VM2 stores the commissioning settings. Grafana runs on VM1 in this profile.</p>}</>}
    {step===3 && <><p>Set the password for this node's portal account <strong>admin</strong>.</p>
      {field("New portal password","portal","password",{minLength:4,maxLength:96,autoComplete:"new-password"})}
      {field("Confirm portal password","portalConfirm","password",{autoComplete:"new-password"})}</>}
    {step===4 && <><dl><dt>Portal administrator</dt><dd>admin (password supplied)</dd><dt>Deployment</dt><dd>{san?"Pacemaker HA / "+d.initial:automatic?"Automatic HA":pair?"Replicated pair · "+d.role:"Standalone"}</dd>
      <dt>Management network</dt><dd>{d.management==="dhcp"?"DHCP":d.address+" · gateway "+d.gateway+" · DNS "+d.dns}</dd>
      {san && <><dt>Cluster</dt><dd>{d.node1} ({d.ip1}) / {d.node2} ({d.ip2})</dd>
        <dt>Floating address</dt><dd>{d.serviceDNS} / {d.vip}</dd>
        <dt>iSCSI target</dt><dd>{d.storageIP} / {d.target}</dd>
        <dt>Data and SBD</dt><dd>{d.data_device} / {d.sbd_device}</dd>
        <dt>Watchdog and timeout</dt><dd>{d.watchdog} / {d.timeout}</dd></>}
      {pair && <><dt>Replication</dt><dd>{d.localIP} ↔ {d.peerIP}</dd></>}
      {automatic && <><dt>Cluster</dt><dd>{d.node1} / {d.node2} · this node {d.local}</dd><dt>Floating service</dt><dd>{d.serviceDNS} · {d.vip}</dd>
        <dt>Shared storage and fencing</dt><dd>{d.data_device} · {d.sbd_device} · {d.timeout}</dd></>}
      {!automatic && <><dt>Metrics retention</dt><dd>{d.days} days</dd></>}
      <dt>Grafana</dt><dd>HTTPS port {d.grafana_port} · admin password supplied</dd></dl>
      {d.management==="static" && <p>After applying, reconnect at https://{d.address.split("/")[0]}:9443/ and confirm the new address within two minutes.</p>}</>}
    {error && <p role="alert">{error}</p>}<footer>{step>0 && <button type="button" onClick={()=>{setError("");setStep(step-1);}}>Back</button>}
    <button>{step===steps.length-1?"Apply configuration":"Continue"}</button></footer></form></section>;
}
