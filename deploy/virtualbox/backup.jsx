import React, {useEffect,useState} from "react";

export function BackupPolicy({apply,commissioned}) {
  const [p,setPolicy]=useState(null);
  const [error,setError]=useState("");
  useEffect(()=>{let active=true;
    fetch("/api/backup-settings").then(async r=>{if(!r.ok)throw Error("Unable to load backup settings.");return r.json();})
      .then(value=>{if(active)setPolicy(value);}).catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[]);
  if(!p)return <section><h2>Scheduled backups</h2><p>{error || "Loading backup settings…"}</p></section>;
  function set(k,v){setPolicy({...p,[k]:v});}
  function field(label,k,type="text",required=true){
    return <label>{label}<input type={type} value={p[k]??""} required={required} autoComplete={type==="password"?"new-password":"off"}
      min={type==="number"?1:undefined} max={type==="number"?3650:undefined}
      onChange={e=>set(k,e.target.value)}/></label>;
  }
  async function save(e){
    e.preventDefault();
    const result=await apply("backup-settings",{...p,local_days:Number(p.local_days),remote_days:Number(p.remote_days)});
    if(result)setPolicy(result);
  }
  return <section><h2>Scheduled backups</h2><form onSubmit={save}><fieldset disabled={!commissioned}>
    <label><input type="checkbox" checked={p.enabled} onChange={e=>set("enabled",e.target.checked)}/>Enable daily backup</label>
    {field("Local backup retention (days)","local_days","number")}
    <label><input type="checkbox" checked={p.s3} onChange={e=>set("s3",e.target.checked)}/>Publish backups to S3</label>
    {p.s3 && <>{field("S3 bucket","bucket")}{field("Object prefix (optional)","prefix","text",false)}
      {field("AWS region","region")}{field("S3 backup retention (days)","remote_days","number")}
      <label>Authentication<select value={p.auth} onChange={e=>set("auth",e.target.value)}>
        <option value="role">Node IAM role</option><option value="keys">Access key credentials</option></select></label>
      {p.auth==="keys" && <>{p.has_credentials && <p>Leave credential fields blank to keep the stored keys for this bucket and region.</p>}
        {field("Access key ID","access_key","password",!p.has_credentials)}{field("Secret access key","secret_key","password",!p.has_credentials)}
        {field("Session token (optional)","session_token","password",false)}</>}</>}
    {!commissioned && <p>Complete first boot to enable scheduled backups.</p>}
    <button>Save backup settings</button></fieldset></form></section>;
}
