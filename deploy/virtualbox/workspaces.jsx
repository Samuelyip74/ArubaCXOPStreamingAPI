import React, {useState, useRef} from "react";

export function WorkspacePanel({view, apply, report}) {
  const fileInput = useRef(null);
  const [choosing, setChoosing] = useState(false);
  const [draft, setDraft] = useState([]);
  const [credentials, setCredentials] = useState({});
  const [imported, setImported] = useState(false);
  const [editing, setEditing] = useState(false);
  function open(list, fromFile=false, existing=false) {
    setChoosing(false); setDraft(list); setCredentials({}); setImported(fromFile); setEditing(existing);
  }
  if (view.settings.role === "cluster") return <section><p>Manage the shared production workspace profile on both cluster nodes using the Administrator Guide.</p></section>;
  if (!["vm1","standalone","handoff","san"].includes(view.settings.role)) return <section><p>Commission VM1 in System Settings and manage the workspaces on its portal.</p></section>;
  function update(i, key, value) {
    setDraft(draft.map((item,n)=>{
      if(n !== i) return item;
      const copy = {...item, [key]:value};
      if (value === undefined) delete copy[key];
      return copy;
    }));
  }
  async function upload(event) {
    const file = event.target.files[0];
    event.target.value = "";
    if (!file) return;
    try {
      if (file.size > 500000) throw Error("Select a manifest below 500 KB.");
      const data = JSON.parse(await file.text());
      const list = Array.isArray(data) ? data : [data];
      if (!list.length || list.some(x=>(x?.site_ids!==undefined && (!Array.isArray(x.site_ids) || x.site_ids.some(id=>typeof id!=="string"))) || typeof x?.id !== "string" || typeof x.inventory_url !== "string"))
        throw Error("Each workspace needs an ID and an inventory URL.");
      open(list,true);
    } catch(e) {report(e.message);}
  }
  async function submit(test) {
    const result = await apply(test ? "test-workspace" : "import",{manifest:draft.map(s=>s.site_ids?{...s,site_ids:s.site_ids.map(id=>id.trim())}:s),credentials});
    if(result && !test) open([]);
  }
  return <><section><h2>Configured workspaces</h2>
    {view.settings.role==="san" && <p>Saving restarts the Pacemaker application resource. Collection pauses briefly.</p>}
    {view.workspaces.length ? <ul>{view.workspaces.map(s=><li key={s.id}><strong>{s.id}</strong> · {s.simulation?s.simulation.schools+" simulated sites":"Live Aruba / "+(s.site_ids?.join(", ")||"all sites")} <button onClick={()=>open([s],false,true)}>Edit</button></li>)}</ul> : <p>No workspaces configured.</p>}
    <button onClick={()=>{open([]);setChoosing(true);}}>Add workspace</button>
    <button onClick={()=>fileInput.current.click()}>Import workspace</button>
    <input hidden aria-label="Import workspace JSON" ref={fileInput} type="file" accept=".json,application/json" onChange={upload}/>
    {choosing && <div><h3>Workspace type</h3><button onClick={()=>open([{id:"",inventory_url:""}])}>Live Aruba</button>
    <button onClick={()=>open([view.template])}>Emulator</button></div>}
    {view.imported && <a className="action" href={"https://"+(view.settings.role==="san"?view.settings.cluster.dns:location.hostname)+":"+(view.settings.grafana_port||3000)+"/d/cxop-schools/schools"}>Open Schools in Grafana</a>}
    </section>{draft.length>0 && <section><h2>{imported?"Review workspace import":"Workspace settings"}</h2><form onSubmit={e=>{e.preventDefault();submit(false);}}>
    {draft.map((s,i)=>{
      function input(label,key,type="text",locked=false) {
        return <label>{label}<input type={type} value={s[key]||""} required disabled={locked || imported} onChange={e=>update(i,key,e.target.value)}/></label>;
      }
      function secret(label,key,multiline=false) {
        const props = {value:credentials[s.id]?.[key]||"",onChange:e=>setCredentials({...credentials,[s.id]:{...credentials[s.id],[key]:e.target.value}})};
        return <label key={key}>{label}{multiline ? <textarea {...props}/> : <input autoComplete="new-password" type="password" {...props}/>}</label>;
      }
      return <fieldset key={i}><legend>{s.simulation?"Emulator":"Live Aruba"}</legend>
        {input("Workspace ID","id","text",editing || !!s.simulation)}
        {s.simulation ? Object.entries(s.simulation).map(([key,value])=><label key={key}>{key.replaceAll("_"," ")}<input type="number" required min="1" value={value} onChange={e=>update(i,"simulation",{...s.simulation,[key]:Number(e.target.value)})}/></label>) : <>
        {input("Inventory HTTPS URL","inventory_url","url")}
        <label>Inventory site IDs (comma-separated, blank for all)
          <input disabled={imported} value={(s.site_ids||[]).join(",")} onChange={e=>update(i,"site_ids",e.target.value?e.target.value.split(","):undefined)}/>
        </label>
        <p>Limits AP inventory by site ID. Existing historical data remains available.</p>
        <label>Authentication<select disabled={imported} value={s.token_endpoint!==undefined?"oauth":"bearer"} onChange={e=>{update(i,"token_endpoint",e.target.value==="oauth"?"":undefined);setCredentials({});}}>
        <option value="bearer">Bearer token</option><option value="oauth">OAuth client credentials</option></select></label>
        {s.token_endpoint!==undefined ? <>{input("Token HTTPS endpoint","token_endpoint","url")}
          <label>OAuth client authentication<select disabled={imported} value={s.client_auth||"client_secret_post"} onChange={e=>update(i,"client_auth",e.target.value)}>
          <option>client_secret_post</option><option>client_secret_basic</option></select></label>
          {secret("Client ID","client-id")}{secret("Client secret","client-secret")}</> : secret("Inventory bearer token","inventory-token")}
        <label><input type="checkbox" disabled={imported} checked={!!s.private_ca} onChange={e=>{update(i,"private_ca",e.target.checked);setCredentials({});}}/>Use private certificate authority</label>
        {s.private_ca && secret("CA certificate (PEM)","ca.crt",true)}
        <label><input type="checkbox" disabled={imported} checked={!!s.stream_enabled} onChange={e=>update(i,"stream_enabled",e.target.checked)}/>Enable streaming</label>
        {s.stream_enabled && <>{input("Streaming WSS base URL","stream_base_url","url")}<p>Install the approved decoder and capture profile for this workspace before enabling streaming.</p></>}
        <p>Leave credentials blank to reuse this workspace’s stored credentials for the same endpoints.</p></>}
      </fieldset>;
    })}
    {draft.every(s=>!s.simulation) && <button type="button" onClick={()=>submit(true)}>Test inventory connection</button>}
    <button>{imported?"Import workspaces":"Apply workspace settings"}</button> <button type="button" onClick={()=>open([])}>Cancel</button></form></section>}</>;
}
