"use strict";
const $ = id => document.getElementById(id);
const contacts = ["first_name","last_name","email","phone","city","country"];
const prefs = ["roles","skills","regions","exclude"];
const tabs = new Set(["profile","jobs","questions","applications","saved"]);
const stageNames = {saved:"Saved",drafted:"Drafted",applied:"Applied",interview:"Interview",offer:"Offer",rejected:"Rejected",withdrawn:"Withdrawn",skipped:"Skipped"};
const completedStages = ["applied","interview","offer","rejected","withdrawn"];
const stageBuckets = {all:null,active:new Set(["applied","interview","offer"]),interviewing:new Set(["interview","offer"]),applied:new Set(["applied"]),closed:new Set(["rejected","withdrawn"])};
const manualFields = ["manual_company","manual_title","manual_location","manual_url","manual_pay","manual_note","manual_description"];
const selected = new Set(), skipped = new Set(), pending = new Map(), suggestedMatches = new Map(), draftedAnswers = new Map(), openDrafts = new Set();
let uploadedFacts, pendingUpload, lastAutoAnswered = [], lastAutoJobId = null;
let state, scanned = null, tab, fileBusy = false;
for(const b of document.querySelectorAll("nav button")) b.disabled=true;
function el(tag,text,cls) {
  const node=document.createElement(tag);
  if(text!=null) node.textContent=text;
  if(cls) node.className=cls;
  return node;
}
function message(text="",error=false,action=null){
  const node=$("message");
  node.replaceChildren();
  if(text) node.append(el("span",text));
  if(action) node.append(button(action.label,action.fn));
  if(text){
    const close=el("button","×","toast-close");
    close.type="button"; close.setAttribute("aria-label","Dismiss");
    close.onclick=()=>{node.hidden=true};
    node.append(close);
  }
  node.hidden=!text;
  node.className=error?"error":(!action&&text.endsWith("…"))?"working":"";
}
function metaPills(items){
  const wrap=el("div",null,"meta-pills");
  for(const item of items){
    if(!item||!item.text) continue;
    wrap.append(el("span",item.text,"pill"+(item.cls?" "+item.cls:"")));
  }
  return wrap;
}
async function api(path,data={}){
  const response=await fetch("/api/"+path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  const value=await response.json();
  if(!response.ok) throw new Error(value.error||"Action failed");
  return value;
}
async function busy(control,fn){
  control.disabled=true; message();
  try {await fn()} catch(e){message(e.message,true)} finally{control.disabled=false}
}
function button(title,fn,cls){
  const b=el("button",title,cls);b.type="button";b.onclick=()=>busy(b,fn);return b;
}
function go(name){
  if(!state) return;
  tab=name;
  message();
  if(location.hash!=="#"+name) history.replaceState(null,"","#"+name);
  for(const section of document.querySelectorAll("section")) section.hidden=section.id!==name;
  for(const b of document.querySelectorAll("nav button")) b.setAttribute("aria-current",b.dataset.tab===name?"page":"false");
  if(name==="profile") renderChromeSetup();
  if(name==="jobs") renderJobs();
  if(name==="applications") renderApplications();
  if(name==="questions"||name==="saved") renderQuestions();
  renderFill();
  window.scrollTo(0,0);
}
function canFill(j){
  if(/^greenhouse\/[a-zA-Z0-9_-]+\/\d+$/.test(j.id)) return true;
  return /^ashby\/[a-zA-Z0-9_-]+\/[0-9a-f-]{36}$/i.test(j.id) &&
    new URL(j.url).hostname==="jobs.ashbyhq.com";
}
function updateRuntime(rt){
  if(!rt) return;
  if(state) state.runtime=rt;
  const host=$("runtime");
  if(!host) return;
  host.replaceChildren();
  host.className="local"+(rt.warm?" warm":"");
  const label=rt.adapter||rt.model||"On this Mac";
  const count=(rt.traces||0)+(rt.feedback||0);
  const text=el("span",label+(count?" · "+count+" logged":""));
  host.title="Model: "+rt.model+(rt.adapter?" · Adapter: "+rt.adapter:"")+(rt.warm?" · Warm in RAM":" · Idle")+(rt.trace_logging?" · Trace logging on":" · Trace logging off");
  host.append(text);
  if(rt.warm){
    host.append(button("Unload",async()=>{
      const res=await api("model_unload");
      updateRuntime(res.runtime);
      message(res.unloaded?"Warm model unloaded from memory.":"Model was already stopped.");
    },"runtime-unload"));
  }
}
function renderDraftBox(job,onRefresh){
  const box=el("div",null,"draft-box");
  const d=state?.drafts?.[job.id];
  if(!d){box.hidden=true;return box}
  box.hidden=!openDrafts.has(job.id);
  const head=el("div",null,"line");
  head.append(el("small","Local draft · "+job.company+(d.edited?" · Edited":"")),
    el("span",d.evidence?.length?d.evidence.length+" résumé bullets":"Saved draft","badge"));
  box.append(head);
  if(d.assessment) box.append(el("p","Verify: "+d.assessment,"source"));
  if(d.evidence?.length){
    const evList=el("ul",null,"draft-evidence");
    for(const b of d.evidence) evList.append(el("li",b));
    box.append(evList);
  }
  const ta=el("textarea");
  ta.rows=6; ta.maxLength=12000; ta.value=d.draft||"";
  ta.setAttribute("aria-label","Cover letter draft for "+job.company);
  const acts=el("div",null,"actions");
  acts.append(
    button("Copy draft",async()=>{
      await navigator.clipboard.writeText(ta.value);
      message("Draft copied to clipboard.");
    },"primary"),
    button("Save edit",async()=>{
      const res=await api("draft_save",{
        id:job.id, draft:ta.value, assessment:d.assessment||"",
        model_draft:d.model_draft||d.draft||"",
      });
      state.drafts=state.drafts||{};
      state.drafts[job.id]=res.draft;
      updateRuntime(res.runtime);
      message(res.draft.edited?"Saved edited draft (logged for future post-training).":"Draft saved.");
      if(onRefresh) onRefresh();
    }),
    button("Regenerate",async()=>{
      message("Drafting with local Qwen…");
      const res=await api("draft",{id:job.id});
      state.drafts=state.drafts||{};
      state.drafts[job.id]=res.draft;
      openDrafts.add(job.id);
      updateRuntime(res.runtime);
      message("Draft updated for "+job.company+".");
      if(onRefresh) onRefresh();
    }),
    button("Hide",()=>{openDrafts.delete(job.id);box.hidden=true},"ghost")
  );
  box.append(ta,acts);
  return box;
}
function makeDraftButton(job,onRefresh){
  const has=!!state?.drafts?.[job.id];
  const isOpen=has&&openDrafts.has(job.id);
  return button(has?(isOpen?"Hide draft":"View draft"):"Draft",async()=>{
    if(state?.drafts?.[job.id]){
      if(openDrafts.has(job.id)) openDrafts.delete(job.id);
      else openDrafts.add(job.id);
      if(onRefresh) onRefresh();
      return;
    }
    message("Drafting note for "+job.company+" with local Qwen…");
    const res=await api("draft",{id:job.id});
    state.drafts=state.drafts||{};
    state.drafts[job.id]=res.draft;
    openDrafts.add(job.id);
    updateRuntime(res.runtime);
    message("Draft ready for "+job.company+".");
    if(onRefresh) onRefresh();
  });
}
function renderCurrent(){
  updateCounts();
  updateRuntime(state?.runtime);
  renderFill();
  if(tab==="profile") renderChromeSetup();
  if(tab==="jobs") renderJobs();
  if(tab==="applications") renderApplications();
  if(tab==="questions"||tab==="saved") renderQuestions();
}
async function prepareAndFill(j){
  if(state.fill?.active&&state.fill.job_id===j.id){$("fillPanel").scrollIntoView({behavior:"smooth"});return}
  message("Preparing "+j.company+": scanning questions, auto-answering with local Qwen, and filling Chrome…");
  const res=await api("prepare_fill",{id:j.id});
  state.fill=res.fill;
  if(res.groups) state.groups=res.groups;
  if(res.applications) state.applications=res.applications;
  if(res.chrome_profile) state.chrome_profile=res.chrome_profile;
  lastAutoAnswered=res.auto_answered||[];
  lastAutoJobId=j.id;
  updateRuntime(res.runtime);
  renderCurrent();
  window.scrollTo(0,0);
  if(!state.fill.verified){
    message("Chrome opened, but the page redirected away from the verified application URL.",true);
    return;
  }
  const parts=[];
  if(res.matched_count||res.drafted_count){
    const sub=[];
    if(res.matched_count) sub.push(res.matched_count+" reused");
    if(res.drafted_count) sub.push(res.drafted_count+" drafted by Qwen");
    parts.push("Auto-answered "+(res.matched_count+res.drafted_count)+" ("+sub.join(" · ")+")");
  }
  if(res.agent_actions?.length) parts.push("Qwen agent filled "+res.agent_actions.length+" live "+(res.agent_actions.length===1?"field":"fields"));
  if(res.filled?.length) parts.push("filled "+res.filled.length+" "+(res.filled.length===1?"item":"items")+" in Chrome");
  const prefix=parts.length?parts.join(", ")+".":"Chrome opened for "+j.company+".";
  const count=res.verification?.issues?.length||0;
  message(count?prefix+" Review "+count+(count===1?" item":" items")+" below, then click Submit in Chrome.":prefix+" All verified — review Chrome and click Submit.",count>0);
}
async function openFill(j){
  if(state.fill?.active&&state.fill.job_id===j.id){$("fillPanel").scrollIntoView({behavior:"smooth"});return}
  message("Opening "+j.company+" in Chrome and reading the form…");
  const res=await api("fill_open",{id:j.id});
  state.fill=res.fill;
  if(res.chrome_profile) state.chrome_profile=res.chrome_profile;
  renderCurrent();
  window.scrollTo(0,0);
  if(!state.fill.verified){
    message("Chrome opened, but the page redirected away from the verified application URL.",true);
    return;
  }
  const prevRes=await api("fill_preview");
  state.fill=prevRes.fill;
  renderFill();
  const p=prevRes.fill.preview;
  const total=p?(p.contacts.length+p.answers.length+(p.actions?.length||0)+(p.resume?1:0)):0;
  let prefix="Chrome opened for "+j.company+".";
  if(total){
    message("Filling "+total+(total===1?" field":" fields")+" in Chrome…");
    const appRes=await api("fill_apply",{
      token:p.token,
      contacts:p.contacts.map(c=>c.key),
      answers:p.answers.map(a=>a.label),
      actions:(p.actions||[]).map(a=>a.key),
      resume:!!p.resume,
    });
    state.fill=appRes.fill;
    renderFill();
    prefix="Filled "+appRes.filled.length+(appRes.filled.length===1?" item":" items")+" in Chrome.";
  }
  message(prefix+" Verifying form with Form check + local Qwen…");
  const verRes=await api("fill_verify");
  state.fill=verRes.fill;
  updateRuntime(verRes.runtime);
  renderFill();
  const count=verRes.verification.issues.length;
  message(count?prefix+" Verification found "+count+(count===1?" item":" items")+" to answer or review below.":prefix+" All verified — review Chrome and click Submit.",count>0);
}
window.onhashchange=()=>{const h=location.hash.slice(1);if(tabs.has(h)&&h!==tab)go(h)};
for(const button of document.querySelectorAll("nav button")) button.onclick=()=>go(button.dataset.tab);
$("back").onclick=()=>go("jobs");
function loadProfile(data){
  for(const id of contacts) $(id).value=data.profile[id]||"";
  $("resume").value=data.resume;
  $("preview").textContent=data.resume?data.resume.split("\n").length+" experience lines · Review before saving":"";
}
function formatSize(bytes){
  return bytes>=1048576?(bytes/1048576).toFixed(1)+" MB":Math.max(1,Math.round(bytes/1024))+" KB";
}
function readBase64(file){
  if(file.size>8000000) throw new Error("Choose a résumé under 8 MB.");
  return new Promise((resolve,reject)=>{
    const r=new FileReader(); r.onload=()=>resolve(r.result.split(",")[1]);r.onerror=()=>reject(r.error);r.readAsDataURL(file);
  });
}
function renderChromeSetup(){
  const host=$("chromeSetup");
  if(!state||!host) return;
  host.replaceChildren();
  const rf=state.resume_file;
  const p1=el("p");
  if(rf){
    p1.append(document.createTextNode("Chrome attachment: "),el("strong",rf.name),document.createTextNode(" ("+formatSize(rf.size)+")"));
  }else{
    p1.textContent="No résumé file saved for Fill in Chrome yet (your extracted text bullets stay separate).";
  }
  const a1=el("div",null,"actions");
  const pick=el("button",rf?"Replace résumé file":"Save résumé file for Chrome");
  pick.type="button"; pick.onclick=()=>$("attachFile").click();
  a1.append(pick);
  if(rf){
    a1.append(button("Remove file",async()=>{
      const res=await api("resume_file_delete");
      state.resume_file=res.resume_file;
      renderChromeSetup();
      message("Saved résumé file removed.");
    }));
  }
  host.append(p1,a1);
  const sep=el("div",null,"sep");
  const cp=state.chrome_profile;
  sep.append(el("p",cp?.exists
    ?"Persistent Chrome profile active (.local/chrome-profile) — keeps logins and cookies separate from your main Chrome."
    :"Fill in Chrome uses an isolated persistent profile (.local/chrome-profile) once opened."));
  if(cp?.exists){
    const a2=el("div",null,"actions");
    a2.append(button("Reset Chrome profile",async()=>{
      if(!confirm("Close Job Agent's Chrome window and clear its saved cookies and logins?")) return;
      const res=await api("chrome_profile_reset");
      state.fill=res.fill; state.chrome_profile=res.chrome_profile;
      renderChromeSetup();
      message("Job Agent Chrome profile cleared.");
    }));
    sep.append(a2);
  }
  host.append(sep);
}
$("attachFile").onchange=async()=>{
  const file=$("attachFile").files[0];
  $("attachFile").value="";
  if(!file) return;
  await busy($("save"),async()=>{
    const encoded=await readBase64(file);
    const res=await api("resume_file_save",{filename:file.name,data:encoded});
    state.resume_file=res.resume_file;
    renderChromeSetup();
    message("Saved "+res.resume_file.name+" locally for Fill in Chrome.");
  });
};
$("file").onchange=async()=>{
  const file=$("file").files[0];
  if(!file) return;
  fileBusy=true;
  await busy($("save"),async()=>{
    const encoded=await readBase64(file);
    const upload=await api("extract",{data:encoded,filename:file.name});
    uploadedFacts=upload.profile.resume_facts;
    pendingUpload=/\.(pdf|docx|txt)$/i.test(file.name)?{filename:file.name,data:encoded}:null;
    loadProfile(upload);
    $("filename").textContent=file.name;
    $("edit").open=true;
  });
  fileBusy=false;
};
const values=keys=>Object.fromEntries(keys.map(k=>[k,$(k).value]));
$("save").onclick=()=>busy($("save"),async()=>{
  if(fileBusy) return;
  const resume_upload=$("keep_file").checked&&pendingUpload?pendingUpload:undefined;
  state=await api("profile",{resume_facts:uploadedFacts,resume_upload,profile:values(contacts),resume:$("resume").value,search:{...values(prefs),remote:$("remote").checked}});
  uploadedFacts=undefined; pendingUpload=null;
  selected.clear(); scanned=null; $("filter").value="";
  updateCounts();
  go("jobs");
});
$("refresh").onclick=()=>busy($("refresh"),async()=>{
  message("Refreshing the public boards…");
  const result=await api("refresh");
  state=await api("state"); selected.clear(); scanned=null;
  renderJobs(); message(result.cached+" listings in the local cache. "+(result.errors.length?"Unavailable boards: "+result.errors.join(", "):""),result.errors.length>0);
});
function selection(){
  $("scan").disabled=!selected.size;
  $("scan").textContent=selected.size?"Read questions ("+selected.size+")":"Read questions";
}
function updateCounts(){
  $("count").textContent=state.jobs.length;
  const total=(state.applications||[]).length+readyJobs().length;
  $("appcount").textContent=total||"";
}
function formatDate(value){
  const date=new Date(value);
  return Number.isNaN(date.getTime())?value:date.toLocaleDateString(undefined,{dateStyle:"medium"});
}
function formatTime(value){
  const date=new Date(value);
  return Number.isNaN(date.getTime())?value:date.toLocaleString(undefined,{dateStyle:"medium",timeStyle:"short"});
}
function renderFill(){
  const host=$("fillPanel"), f=state?.fill;
  host.replaceChildren();
  if(!f||!f.active||(tab!=="jobs"&&tab!=="applications")){host.hidden=true;return}
  host.hidden=false;
  const panel=el("article",null,"fill-panel"), line=el("div",null,"line");
  const status=f.preview?"Preview ready":f.filled?.length?"Filled "+f.filled.length:"Chrome open";
  line.append(el("small","Chrome review session · "+f.company+(f.persistent?" · Persistent profile":"")),el("span",status,"badge"));
  panel.append(line,el("h3",f.title),el("p",f.page_url||f.url,"fill-url"));
  if(!f.verified) panel.append(el("p","Chrome navigated away from the verified application URL. Return to the application form, then click Preview fields.","warn"));
  else if(f.preview) panel.append(el("p","Review every field below and uncheck anything you want to handle manually. Approved items are filled in Chrome when you click Fill; Submit always stays manual."));
  else if(f.filled?.length){
    const items=f.filled_items?.length?f.filled_items:f.filled.map(label=>({label,value:"Filled"}));
    const det=el("details",null,"filled-summary");
    det.open=!f.verification?.issues?.length;
    det.append(el("summary","Filled "+items.length+(items.length===1?" field":" fields")+" in Chrome (Submit stays manual)"));
    const rows=el("div",null,"filled-rows");
    for(const item of items){
      const r=el("div",null,"filled-row");
      r.append(el("strong",item.label),el("span",item.value));
      rows.append(r);
    }
    det.append(rows);
    panel.append(det);
  }
  else panel.append(el("p","Checking the application form in Chrome…"));
  if(f.agent_actions?.length){
    const ldet=el("details",null,"filled-summary auto-summary");
    ldet.open=true;
    ldet.append(el("summary","Live Qwen agent filled "+f.agent_actions.length+(f.agent_actions.length===1?" field":" fields")+" directly in Chrome — review before submitting"));
    const lrows=el("div",null,"filled-rows");
    for(const item of f.agent_actions){
      const r=el("div",null,"filled-row auto-row");
      const left=el("div",null,"auto-label");
      left.append(el("strong",item.field),el("span","Qwen agent","pill qwen-pill"));
      const right=el("span",String(item.value)+(item.reason?" · "+item.reason:""));
      r.append(left,right);
      lrows.append(r);
    }
    ldet.append(lrows);
    panel.append(ldet);
  }
  if(lastAutoJobId===f.job_id&&lastAutoAnswered.length){
    const reused=lastAutoAnswered.filter(a=>a.source==="match").length;
    const qwen=lastAutoAnswered.filter(a=>a.source==="qwen").length;
    const sub=[];
    if(reused) sub.push(reused+" reused");
    if(qwen) sub.push(qwen+" drafted by Qwen");
    const adet=el("details",null,"filled-summary auto-summary");
    adet.open=true;
    adet.append(el("summary","Agent auto-answered "+lastAutoAnswered.length+(lastAutoAnswered.length===1?" question":" questions")+(sub.length?" ("+sub.join(" · ")+")":"")+" — review in Chrome before submitting"));
    const arows=el("div",null,"filled-rows");
    for(const item of lastAutoAnswered){
      const r=el("div",null,"filled-row auto-row");
      const left=el("div",null,"auto-label");
      left.append(el("strong",item.label),el("span",item.source==="qwen"?"Qwen":"Reused","pill"+(item.source==="qwen"?" qwen-pill":" good")));
      const ansText=Array.isArray(item.answer)?item.answer.join(", "):String(item.answer);
      const right=el("span",ansText+(item.reason?" · "+item.reason:""));
      r.append(left,right);
      arows.append(r);
    }
    adet.append(arows);
    panel.append(adet);
  }
  const checkedContacts=new Set(), checkedAnswers=new Set(), checkedActions=new Set();
  let attachResume=false, applyBtn=null;
  const syncApply=()=>{
    if(!applyBtn) return;
    const n=checkedContacts.size+checkedAnswers.size+checkedActions.size+(attachResume?1:0);
    applyBtn.disabled=!n;
    applyBtn.textContent=n?"Fill "+n+" approved "+(n===1?"item":"items"):"Select items to fill";
  };
  const previewTotal=p=>p?(p.contacts.length+p.answers.length+(p.actions?.length||0)+(p.resume?1:0)):0;
  if(f.preview){
    const readyCount=f.preview.contacts.length+f.preview.answers.length+(f.preview.resume?1:0);
    const pageActions=f.preview.actions||[];
    const addItem=(list,set,id,labelText,val,tag)=>{
      set.add(id);
      const item=el("label",null,"fill-item check"), cb=el("input"), text=el("div");
      cb.type="checkbox";cb.checked=true;
      cb.onchange=()=>{cb.checked?set.add(id):set.delete(id);syncApply()};
      const head=el("strong",labelText);
      if(tag) head.append(el("small"," · "+tag));
      text.append(head,el("span",val));
      item.append(cb,text);
      list.append(item);
    };
    if(readyCount){
      panel.append(el("h4","Ready to fill ("+readyCount+")"));
      const list=el("div",null,"fill-list");
      for(const c of f.preview.contacts) addItem(list,checkedContacts,c.key,c.label,c.value);
      for(const a of f.preview.answers) addItem(list,checkedAnswers,a.label,a.label,a.value,a.sensitive?"Review carefully":"");
      if(f.preview.resume){
        attachResume=true;
        const item=el("label",null,"fill-item check"), cb=el("input"), text=el("div");
        cb.type="checkbox";cb.checked=true;
        cb.onchange=()=>{attachResume=cb.checked;syncApply()};
        text.append(el("strong",f.preview.resume.label+" (file upload)"),el("span",f.preview.resume.filename));
        item.append(cb,text);
        list.append(item);
      }
      panel.append(list);
    }
    if(pageActions.length){
      panel.append(el("h4","Confirmations & voluntary demographics ("+pageActions.length+")"));
      const alist=el("div",null,"fill-list");
      for(const a of pageActions){
        addItem(alist,checkedActions,a.key,a.label,a.value,a.category==="consent"?"Consent":"Voluntary EEO");
      }
      panel.append(alist);
    }
    if(!readyCount&&!pageActions.length) panel.append(el("p","No empty supported fields detected on this page yet. Make sure the application form is open in Chrome, then try Preview fields again.","empty"));
    if(!f.preview.has_resume_file){
      const tip=el("p","No local résumé file saved for Chrome attachment yet. ");
      const link=el("a","Save one under Profile →");
      link.href="#profile"; link.onclick=e=>{e.preventDefault();go("profile")};
      tip.append(link);
      panel.append(tip);
    }
    if(f.preview.needs_city){
      const tip=el("p","This form asks for Location (City), and no city is saved in your profile yet. ");
      const link=el("a","Add your City under Profile →");
      link.href="#profile"; link.onclick=e=>{e.preventDefault();go("profile");$("edit").open=true;$("city").focus()};
      tip.append(link);
      panel.append(tip);
    }
    if(f.preview.manual.length){
      panel.append(el("h4","Manual review ("+f.preview.manual.length+")"));
      for(const m of f.preview.manual){
        const row=el("div",null,"qa fill-manual"), body=el("div");
        const head=el("strong",m.label);
        if(m.reason) head.append(el("small"," · "+m.reason));
        body.append(head,el("p",m.value));
        row.append(body,button("Copy",async()=>{await navigator.clipboard.writeText(m.value);message("Copied "+m.label+".")}));
        panel.append(row);
      }
    }
    if(!f.preview.scanned_answers) panel.append(el("p","No saved question answers for this listing yet — contact and résumé fields only. Select this job and click Read questions if you want to prepare form answers first."));
  }
  if(f.verification){
    const v=f.verification, s=v.summary;
    const tag=v.model_checked?"Form check + local Qwen":"Form check";
    panel.append(el("h4","Verification · "+tag));
    const stats=[s.filled+" of "+s.total+" fields filled"];
    if(s.required_missing) stats.push(s.required_missing+" required missing");
    if(s.optional_empty) stats.push(s.optional_empty+" optional empty");
    const optionalFields=v.optional_fields||[];
    if(!v.issues.length){
      panel.append(el("p","Looks ready to submit · "+stats.join(" · ")+(v.model_note?" ("+v.model_note+")":""),"source"));
    }else{
      panel.append(el("p",stats.join(" · ")+(v.model_note?" · "+v.model_note:"")));
    }
    if(v.issues.length||optionalFields.length){
      const vlist=el("div",null,"verify-list");
      const applyResolved=res=>{
        state.fill=res.fill;
        if(res.profile){state.profile=res.profile;for(const id of contacts) $(id).value=res.profile[id]||""}
        if(res.groups) state.groups=res.groups;
        updateRuntime(res.runtime);
        updateCounts();
        renderFill();
        const rem=res.verification.issues.length;
        const savedNote=res.saved==="profile"?"Saved to Profile & filled ":res.saved==="answers"?"Saved answer & filled ":"Filled ";
        message(savedNote+res.resolved+(rem?" · "+rem+(rem===1?" issue":" issues")+" left.":" · All verified and ready to submit!"));
      };
      const makeDismissBtn=issue=>button("Looks fine",async()=>{
        const res=await api("fill_dismiss",{
          field:issue.field, severity:issue.severity, message:issue.message, source:issue.source,
        });
        state.fill=res.fill;
        updateRuntime(res.runtime);
        renderFill();
        const rem=res.verification.issues.length;
        message("Dismissed Qwen note on "+issue.field+(rem?" · "+rem+(rem===1?" issue":" issues")+" left.":" · All verified and ready to submit!"));
      },"ghost");
      const batchReaders=[];
      let syncBatch=()=>{};
      const buildVerifyRow=issue=>{
        const isOpt=issue.severity==="optional";
        const row=el("div",null,"verify-item "+(isOpt?"opt":issue.severity==="error"?"err":"wrn"));
        const title=el("strong",issue.field);
        title.append(el("small"," · "+(isOpt?"Optional":(issue.severity==="error"?"Fix before submitting":"Review")+" · "+(issue.source==="qwen"?"Qwen":"Form check"))));
        row.append(title);
        if(!isOpt) row.append(el("p",issue.message));
        else if(issue.description) row.append(el("p",issue.description));
        const fix=el("div",null,"verify-fix");
        if(issue.kind==="file"){
          const act=el("div",null,"actions");
          if(issue.resume_file){
            act.append(button("Attach "+issue.resume_file.name,async()=>{
              const res=await api("fill_resolve",{field:issue.field,kind:"file",save:false});
              applyResolved(res);
            },"primary"));
          }else{
            const link=el("a","Save a résumé file under Profile →");
            link.href="#profile"; link.onclick=e=>{e.preventDefault();go("profile")};
            act.append(link);
          }
          fix.append(act);
        }else if(issue.kind==="checkbox"&&!(issue.options&&issue.options.length)){
          const act=el("div",null,"actions");
          act.append(button("Check box in Chrome",async()=>{
            const res=await api("fill_resolve",{field:issue.field,kind:"checkbox",value:"Checked",save:false});
            applyResolved(res);
          },"primary"));
          fix.append(act);
        }else if(issue.kind){
          let input, counter=null, asyncMenu=null, isMultiCheckbox=(issue.kind==="checkbox"||issue.multi)&&issue.options&&issue.options.length;
          let isAsyncSelect=issue.kind==="combobox"&&!(issue.options&&issue.options.length);
          if(isMultiCheckbox){
            input=el("fieldset",null,"verify-multi");
            input.append(el("legend","Select all that apply"));
            const preset=Array.isArray(issue.value)?issue.value
              :issue.value?String(issue.value).split(",").map(s=>s.trim()).filter(Boolean)
              :Array.isArray(issue.suggested)?issue.suggested
              :issue.suggested?[String(issue.suggested)]:[];
            const presetSet=new Set(preset.map(s=>s.toLowerCase()));
            for(const opt of issue.options){
              const lbl=el("label",null,"check"), cb=el("input");
              cb.type="checkbox"; cb.value=opt; cb.checked=presetSet.has(opt.toLowerCase());
              lbl.append(cb,document.createTextNode(opt));
              input.append(lbl);
            }
          }else if(issue.options&&issue.options.length){
            input=el("select");
            const blank=el("option","Choose an answer…"); blank.value=""; input.append(blank);
            for(const opt of issue.options){const o=el("option",opt); o.value=opt; input.append(o)}
            input.value=issue.value||issue.suggested||"";
          }else if(issue.kind==="textarea"){
            input=el("textarea"); input.rows=3; input.value=issue.value||issue.suggested||"";
            input.placeholder="Enter your answer…";
          }else{
            input=el("input"); input.type=issue.kind==="email"?"email":issue.kind==="tel"?"tel":"text";
            input.value=issue.value||issue.suggested||"";
            input.placeholder=issue.kind==="date"?"MM/DD/YYYY, ASAP, or 2 weeks":isAsyncSelect?"Type to search live dropdown options…":issue.contact_key==="city"?"e.g. Austin, TX":issue.contact_key==="country"?"e.g. United States":"Enter your answer…";
          }
          if(isAsyncSelect){
            asyncMenu=el("div",null,"async-options");
            let timer=null, seq=0;
            const loadOpts=async(q)=>{
              const my=++seq;
              asyncMenu.replaceChildren(el("small","Searching live Chrome dropdown…"));
              try{
                const res=await api("fill_combobox_options",{field:issue.field,query:q});
                if(my!==seq) return;
                asyncMenu.replaceChildren();
                const opts=res.options||[];
                if(!opts.length){asyncMenu.append(el("small","No live options matched "+(q?'"'+q+'"':"that query")));return}
                for(const opt of opts){
                  const pick=el("button",opt,"async-opt");
                  pick.type="button";
                  pick.onclick=()=>{input.value=opt;asyncMenu.replaceChildren();syncBatch()};
                  asyncMenu.append(pick);
                }
              }catch(e){
                if(my===seq) asyncMenu.replaceChildren(el("small",e.message));
              }
            };
            input.addEventListener("input",()=>{
              clearTimeout(timer);
              const q=input.value.trim();
              if(q.length<2){asyncMenu.replaceChildren();return}
              timer=setTimeout(()=>loadOpts(q),350);
            });
          }
          if(!isMultiCheckbox&&issue.max_length&&input.tagName!=="SELECT"){
            input.maxLength=issue.max_length;
            counter=el("small",null,"char-count");
            const syncCount=()=>{
              const n=input.value.length;
              counter.textContent=n+" / "+issue.max_length+" chars";
              counter.classList.toggle("at-limit",n>=issue.max_length);
            };
            syncCount();
            input.addEventListener("input",syncCount);
          }
          input.setAttribute("aria-label","Answer for "+issue.field);
          const act=el("div",null,"actions");
          let saveCb=null;
          if(issue.saveable){
            const lbl=el("label",null,"check");
            saveCb=el("input"); saveCb.type="checkbox"; saveCb.checked=true;
            lbl.append(saveCb,document.createTextNode(issue.contact_key?"Save to Profile":"Save for future applications"));
            act.append(lbl);
          }
          const readValue=()=>isMultiCheckbox
            ?Array.from(input.querySelectorAll("input:checked"),c=>c.value)
            :input.value.trim();
          const hasValue=val=>isMultiCheckbox?val.length>0:Boolean(val);
          const buildPayload=()=>{
            const val=readValue();
            if(!hasValue(val)) return null;
            return {
              field:issue.field, kind:issue.kind, multi:!!issue.multi, value:val,
              save:saveCb?saveCb.checked:false,
              contact_key:issue.contact_key||null,
              options:issue.options||[],
              description:issue.description||"",
              required:!!issue.required,
            };
          };
          batchReaders.push(buildPayload);
          input.addEventListener("input",()=>syncBatch());
          input.addEventListener("change",()=>syncBatch());
          const btn=button(issue.saveable?"Save & fill in Chrome":"Fill in Chrome",async()=>{
            const payload=buildPayload();
            if(!payload) throw new Error(isMultiCheckbox?"Select at least one option first.":"Enter or choose an answer first.");
            const res=await api("fill_resolve",payload);
            applyResolved(res);
          },isOpt?"":"primary");
          if(saveCb) saveCb.onchange=()=>{btn.textContent=saveCb.checked?"Save & fill in Chrome":"Fill in Chrome";syncBatch()};
          act.prepend(btn);
          if(issue.source==="qwen") act.append(makeDismissBtn(issue));
          fix.append(input);
          if(asyncMenu) fix.append(asyncMenu);
          if(counter) fix.append(counter);
          fix.append(act);
        }else if(issue.source==="qwen"){
          const act=el("div",null,"actions");
          act.append(makeDismissBtn(issue));
          fix.append(act);
        }
        if(fix.childElementCount) row.append(fix);
        return row;
      };
      for(const issue of v.issues) vlist.append(buildVerifyRow(issue));
      if(optionalFields.length){
        const optWrap=el("details",null,"known optional-fields");
        optWrap.open=true;
        optWrap.append(el("summary","Optional empty fields ("+optionalFields.length+")"));
        const optList=el("div",null,"verify-list");
        for(const item of optionalFields) optList.append(buildVerifyRow(item));
        optWrap.append(optList);
        vlist.append(optWrap);
      }
      if(batchReaders.length>1){
        const bar=el("div",null,"verify-batch");
        const countEl=el("small");
        const applyAllBtn=button("Save & fill all in Chrome",async()=>{
          const items=batchReaders.map(r=>r()).filter(Boolean);
          if(!items.length) throw new Error("Fill in at least one answer above first.");
          message("Saving and filling "+items.length+" "+(items.length===1?"field":"fields")+" in Chrome, then verifying once…");
          const res=await api("fill_resolve_batch",{items});
          state.fill=res.fill;
          if(res.profile) state.profile=res.profile;
          if(res.groups) state.groups=res.groups;
          updateRuntime(res.runtime);
          renderFill();
          const n=res.resolved.length, rem=res.verification.issues.length;
          const savedText=res.saved_count?" ("+res.saved_count+" saved)":"";
          const errText=res.errors?.length?" · Could not fill: "+res.errors.join("; "):"";
          message("Filled "+n+" "+(n===1?"field":"fields")+savedText+(rem?" · "+rem+(rem===1?" issue":" issues")+" left.":" · All verified and ready to submit!")+errText, Boolean(res.errors?.length));
        },"primary");
        syncBatch=()=>{
          const items=batchReaders.map(r=>r()).filter(Boolean);
          applyAllBtn.disabled=!items.length;
          applyAllBtn.textContent=items.length?"Save & fill all in Chrome ("+items.length+")":"Save & fill all in Chrome";
          countEl.textContent=items.length
            ?items.length+" of "+batchReaders.length+" answered — click once to fill all & verify once."
            :"Fill in any answers above, then click once to apply them all together.";
        };
        syncBatch();
        bar.append(applyAllBtn,countEl);
        vlist.append(bar);
      }
      panel.append(vlist);
    }
  }
  const actions=el("div",null,"actions");
  const runPreview=async()=>{
    const res=await api("fill_preview");
    state.fill=res.fill;
    renderFill();
    const n=previewTotal(res.fill.preview);
    message(n?"Preview ready: "+n+" empty "+(n===1?"item":"items")+" matched.":"No empty supported fields found on the open page.");
  };
  const runVerify=async(prefix="")=>{
    message((prefix?prefix+" ":"")+"Verifying all form fields with Form check + local Qwen…");
    const res=await api("fill_verify");
    state.fill=res.fill;
    updateRuntime(res.runtime);
    renderFill();
    const count=res.verification.issues.length;
    message(count?"Verification found "+count+(count===1?" item":" items")+" to answer or review below.":"All verified — ready to submit in Chrome.",count>0);
  };
  const runAgentFill=async()=>{
    message("Inspecting remaining live Chrome fields and dropdown options with local Qwen…");
    const res=await api("fill_agent");
    state.fill=res.fill;
    updateRuntime(res.runtime);
    renderFill();
    const n=res.agent_actions?.length||0;
    const rem=res.verification?.issues?.length||0;
    const head=n?"Qwen agent filled "+n+" live "+(n===1?"field":"fields")+".":"No additional live fields filled by Qwen agent.";
    message(rem?head+" "+rem+(rem===1?" item":" items")+" left to review below.":head+" All verified — ready to submit in Chrome.",rem>0);
  };
  if(previewTotal(f.preview)){
    applyBtn=button("",async()=>{
      const res=await api("fill_apply",{
        token:f.preview.token,
        contacts:[...checkedContacts],
        answers:[...checkedAnswers],
        actions:[...checkedActions],
        resume:attachResume,
      });
      state.fill=res.fill;
      renderFill();
      if(res.filled.length) await runVerify("Filled "+res.filled.length+" items.");
      else message("No fields were filled.");
    },"primary");
    syncApply();
    actions.append(applyBtn,button("Agent fill remaining",runAgentFill),button("Refresh preview",runPreview),button("Verify form",()=>runVerify()));
  }else{
    actions.append(
      button("Agent fill remaining",runAgentFill,f.verification?.issues?.length?"primary":""),
      button(f.filled?.length?"Preview again":"Preview fields",runPreview,f.filled?.length?"":"primary"),
      button(f.verification?"Re-verify form":"Verify form",()=>runVerify(),f.filled?.length&&!f.verification?"primary":"")
    );
  }
  const applyBox=el("div",null,"apply-box"), noteInput=el("input");
  applyBox.hidden=true;
  noteInput.placeholder="Submitted in Chrome? Add an optional note (referral, résumé used…)";
  noteInput.maxLength=4000; noteInput.setAttribute("aria-label","Application note");
  const confirmApplied=button("Confirm applied",async()=>{
    state=await api("track",{id:f.job_id,stage:"applied",note:noteInput.value.trim()});
    selected.delete(f.job_id);
    renderCurrent();
    message("Marked as applied. Find it under Applications.");
  },"primary");
  const cancelApplied=el("button","Cancel","ghost"); cancelApplied.type="button";
  cancelApplied.onclick=()=>{applyBox.hidden=true;noteInput.value=""};
  noteInput.onkeydown=e=>{
    if(e.key==="Enter"){e.preventDefault();confirmApplied.click()}
    if(e.key==="Escape"){e.preventDefault();cancelApplied.click()}
  };
  applyBox.append(noteInput,confirmApplied,cancelApplied);
  if(state.jobs.some(j=>j.id===f.job_id)){
    const markBtn=el("button","Mark applied"); markBtn.type="button";
    if(f.filled?.length&&f.verification) markBtn.className="primary";
    markBtn.onclick=()=>{applyBox.hidden=!applyBox.hidden;if(!applyBox.hidden)noteInput.focus()};
    actions.append(markBtn);
  }
  actions.append(
    button("Close Chrome",async()=>{
      const res=await api("fill_close");
      state.fill=res.fill;
      lastAutoAnswered=[]; lastAutoJobId=null;
      renderCurrent();
      message("Chrome session closed.");
    },"danger"),
    button("Copy CLI command",async()=>{
      await navigator.clipboard.writeText("job-agent fill "+f.job_id);
      message("Command copied. Run it in Terminal to review the fields before filling.");
    },"ghost")
  );
  panel.append(actions,applyBox);
  host.append(panel);
}
function renderJobs(){
  updateCounts();
  renderFill();
  const term=$("filter").value.trim().toLowerCase();
  const list=$("rows"); list.replaceChildren();
  for (const j of state.jobs){
    if(![j.title,j.company,j.location].join(" ").toLowerCase().includes(term)) continue;
    const row=el("div",null,"row");
    const check=el("input"); check.type="checkbox"; check.checked=selected.has(j.id);
    check.setAttribute("aria-label",j.company+" · "+j.title);
    check.onchange=()=>{
      if(check.checked&&selected.size>=10){check.checked=false;message("Select up to ten jobs.",true);return}
      message(); check.checked?selected.add(j.id):selected.delete(j.id); selection();
    };
    const info=el("div",null,"info");
    info.append(el("span",j.title),metaPills([
      {text:j.company,cls:"company"},
      {text:j.location},
      {text:j.pay,cls:"pay"},
    ]));
    const link=el("a","View job ↗");link.target="_blank";link.rel="noopener noreferrer";link.href=j.url;
    if (canFill(j)) {
      const openNow=state.fill?.active&&state.fill.job_id===j.id;
      row.append(button(openNow?"Chrome open":"Prepare & Fill",()=>prepareAndFill(j),openNow?"":"primary"));
    }
    const draftBtn=makeDraftButton(j,renderJobs);
    const draftBox=renderDraftBox(j,renderJobs);
    row.append(draftBtn);
    const applyBox=el("div",null,"apply-box"), noteInput=el("input");
    applyBox.hidden=true;
    noteInput.placeholder="Submitted manually? Add an optional note (referral, résumé used…)";
    noteInput.maxLength=4000; noteInput.setAttribute("aria-label","Application note");
    const confirmApplied=button("Confirm applied",async()=>{
      state=await api("track",{id:j.id,stage:"applied",note:noteInput.value.trim()});
      selected.delete(j.id);
      renderJobs();
      message("Marked as applied. Find it under Applications.");
    },"primary");
    const cancelApplied=el("button","Cancel","ghost"); cancelApplied.type="button";
    cancelApplied.onclick=()=>{applyBox.hidden=true;noteInput.value=""};
    noteInput.onkeydown=e=>{
      if(e.key==="Enter"){e.preventDefault();confirmApplied.click()}
      if(e.key==="Escape"){e.preventDefault();cancelApplied.click()}
    };
    applyBox.append(noteInput,confirmApplied,cancelApplied);
    const applied=el("button","Mark applied","ghost"); applied.type="button";
    applied.onclick=()=>{applyBox.hidden=!applyBox.hidden;if(!applyBox.hidden)noteInput.focus()};
    const skip=button("Skip",async()=>{
      state=await api("track",{id:j.id,stage:"skipped",note:""});
      selected.delete(j.id);
      renderJobs();
      message("Skipped "+j.title+" at "+j.company+".",false,{label:"Undo",fn:async()=>{
        state=await api("track",{id:j.id,stage:"saved",note:""});
        renderJobs();
        message("Restored to Matches.");
      }});
    },"danger");
    row.onclick=e=>{if(!e.target.closest("button,a,input,textarea,select,.apply-box,.draft-box"))check.click()};
    row.prepend(check,info);
    row.append(applied,skip,link,draftBox,applyBox);
    list.append(row);
  }
  if(!list.childElementCount) list.append(el("p","No matches. Try different titles or locations, or refresh the boards.","empty"));
  selection();
}
$("filter").oninput=renderJobs;
$("scan").onclick=()=>busy($("scan"),async()=>{
  message("Reading blank application forms. No applicant information is sent.");
  const result=await api("scan",{ids:[...selected]});
  skipped.clear(); suggestedMatches.clear(); draftedAnswers.clear(); scanned=new Set(result.scanned);state.groups=result.groups;
  $("errors").textContent=result.errors.length?"Could not read: "+result.errors.join(" · "):"";
  go("questions");
});
function stageName(stage){
  return stageNames[stage]||stage;
}
function resetManual(open=false){
  for(const id of manualFields) $(id).value="";
  $("manual_stage").value="applied";
  $("manual_details").open=false;
  $("manualForm").hidden=!open;
  $("toggleManual").textContent=open?"Close form":"Add application";
  if(open) $("manual_company").focus();
}
$("toggleManual").onclick=()=>resetManual($("manualForm").hidden);
$("cancelManual").onclick=()=>resetManual(false);
$("saveManual").onclick=()=>busy($("saveManual"),async()=>{
  state=await api("manual",{
    company:$("manual_company").value,
    title:$("manual_title").value,
    location:$("manual_location").value,
    stage:$("manual_stage").value,
    url:$("manual_url").value,
    pay:$("manual_pay").value,
    note:$("manual_note").value,
    description:$("manual_description").value
  });
  resetManual(false);
  renderApplications();
  window.scrollTo(0,0);
  message("Application added.");
});
function applicationCard(app){
  const card=el("article",null,"card application"), line=el("div",null,"line");
  line.append(el("small",(app.company||"Unknown company")+(app.manual?" · Manual entry":"")),
    el("span",stageName(app.stage),"badge stage-"+app.stage));
  card.append(line,el("h3",app.title||"Unknown title"));
  const dates=app.applied_at&&app.applied_at!==app.at
    ?["Applied "+formatDate(app.applied_at),"Updated "+formatTime(app.at)]
    :[(app.stage==="applied"?"Applied ":"Updated ")+formatTime(app.at)];
  const info=metaPills([
    {text:app.location},
    {text:app.pay,cls:"pay"},
    ...dates.map(d=>({text:d,cls:"subtle"})),
  ]);
  if(app.url){
    const link=el("a","View job ↗");link.target="_blank";link.rel="noopener noreferrer";link.href=app.url;
    info.append(link);
  }
  card.append(info);
  if(app.note) card.append(el("p",app.note,"source"));
  const answers=app.answers||[];
  if(app.description||app.draft||answers.length){
    const snap=el("details",null,"snapshot"), parts=[];
    if(app.description) parts.push("job description");
    if(answers.length) parts.push(answers.length+(answers.length===1?" answer":" answers"));
    if(app.draft) parts.push("draft");
    snap.append(el("summary","Saved snapshot · "+parts.join(" · ")));
    if(answers.length){
      snap.append(el("h4","Saved answers"));
      for(const item of answers){
        const qa=el("div",null,"qa");
        qa.append(el("strong",item.label),el("p",item.answer));
        snap.append(qa);
      }
    }
    if(app.draft){
      snap.append(el("h4","Saved draft"));
      if(app.draft.assessment) snap.append(el("p","Verify: "+app.draft.assessment,"source"));
      if(app.draft.draft) snap.append(el("p",app.draft.draft,"posting"));
    }
    if(app.description) snap.append(el("h4","Posting description"),el("p",app.description,"posting"));
    card.append(snap);
  }
  const history=el("details");
  history.append(el("summary","History · "+app.history.length+(app.history.length===1?" event":" events")));
  for(const event of app.history)
    history.append(el("p",formatTime(event.at)+" — "+stageName(event.stage)+(event.note?"\n"+event.note:"")));
  card.append(history);
  const update=el("details",null,"update");
  update.append(el("summary","Update status"));
  const statusLabel=el("label","Status"), select=el("select");
  const stages=app.reopenable?[...completedStages,"saved"]:completedStages;
  for(const stage of stages) select.append(new Option(stage==="saved"?"Reopen as saved":stageName(stage),stage));
  select.value=app.stage;
  statusLabel.append(select);
  const noteLabel=el("label","Note"), note=el("textarea");
  note.rows=2;note.maxLength=4000;note.placeholder="Optional note about this update";
  noteLabel.append(note);
  const actions=el("div",null,"actions");
  actions.append(button("Save update",async()=>{
    const stage=select.value, text=note.value.trim();
    if(stage===app.stage&&!text) throw new Error("Choose a new status or add a note.");
    state=await api("track",{id:app.job_id,stage,note:text});
    renderJobs();renderApplications();
    message(stage==="saved"?"Application moved back to Matches.":"Application updated.");
  },"primary"));
  update.append(statusLabel,noteLabel,actions);
  card.append(update);
  return card;
}
function renderApplications(){
  const apps=state.applications||[], ready=readyJobs(), list=$("applicationRows"), readyHost=$("readyApps");
  updateCounts();list.replaceChildren();readyHost.replaceChildren();
  const readyCard=readyJobsCard(ready);
  if(readyCard) readyHost.append(readyCard);
  $("appControls").hidden=!apps.length;
  const stats=[];
  if(ready.length) stats.push(ready.length+" ready to fill");
  if(apps.length){
    stats.push(apps.length+" completed");
    for(const s of completedStages){
      const n=apps.filter(a=>a.stage===s).length;
      if(n) stats.push(n+" "+stageName(s).toLowerCase());
    }
  }
  $("appstats").textContent=stats.length?stats.join("  /  "):"Application tracker";
  const term=$("appFilter").value.trim().toLowerCase();
  const allowed=stageBuckets[$("appStageFilter").value];
  for(const app of apps){
    if(allowed&&!allowed.has(app.stage)) continue;
    const text=[app.company,app.title,app.location,app.pay,app.note,...app.history.map(h=>h.note)].join(" ").toLowerCase();
    if(term&&!text.includes(term)) continue;
    list.append(applicationCard(app));
  }
  if(!list.childElementCount) list.append(el("p",apps.length?"No applications match the current filter.":ready.length?"No completed applications yet. Submit a role in Chrome, then click Mark applied above or Add application.":"Completed applications will appear here after you mark a job as applied or add one above.","empty"));
}
$("appFilter").oninput=renderApplications;
$("appStageFilter").onchange=renderApplications;
function formStatus(jobId){
  const active=(state?.jobs||[]).find(j=>j.id===jobId);
  if(active) return {state:"pending",label:"Pending",job:active};
  const app=(state?.applications||[]).find(a=>a.job_id===jobId);
  if(app) return {state:"applied",label:stageName(app.stage),app};
  return {state:"inactive",label:"Closed / skipped"};
}
function card(group,forms){
  const saved=group.answer!==null, q=forms[0], box=el("article",null,"card");
  const line=el("div",null,"line");
  line.append(el("small", [...new Set(forms.map(f=>f.company))].join(", ")),
     el("span",group.evidence?"From résumé":saved?"Saved":forms.length>1?"Asked "+forms.length+" times":q.required?"Required":"Unanswered","badge"));
  box.append(line,el("h3",q.label));
  if(q.description) box.append(el("p",q.description));
  if(group.evidence) box.append(el("p",group.evidence,"source"));
  if(group.hint) box.append(el("p",group.hint,"source"));
  const appsWrap=el("div",null,"question-apps");
  const seenJobs=new Set();
  for(const f of forms){
    if(seenJobs.has(f.job_id)) continue;
    seenJobs.add(f.job_id);
    const st=formStatus(f.job_id);
    const chip=el("span",null,"app-chip "+st.state);
    chip.append(el("span",f.company+" · "+f.title+" ("+st.label+")"));
    if(!saved&&st.state!=="applied"){
      const rm=el("button","×","chip-x");
      rm.type="button";
      rm.title="Remove pending questions for "+f.company+" · "+f.title;
      rm.setAttribute("aria-label","Remove "+f.company+" · "+f.title);
      rm.onclick=()=>busy(rm,async()=>{
        const res=await api("remove_scanned_job",{job_id:f.job_id});
        state.groups=res.groups; if(res.applications) state.applications=res.applications;
        if(scanned) scanned.delete(f.job_id);
        renderQuestions();
        message("Removed questions for "+f.company+" · "+f.title+".");
      });
      chip.append(rm);
    }
    appsWrap.append(chip);
  }
  box.append(appsWrap);
  const details=el("details");
  const scope=q.scope==="all"?"Reusable on matching forms":q.scope===q.job_id?"For this listing":q.scope.includes("@")?"Same employer and location":"For this employer";
  details.append(el("summary",scope+" · "+forms.length+(forms.length===1?" job":" jobs")));
  for(const f of forms) details.append(el("p",f.company+" · "+f.title+" · "+f.location+"\n"+f.label+(f.required?" (required)":"")));
  box.append(details);
  const multi=q.kind==="multi";
  const field=el(multi?"fieldset":q.options.length?"select":"textarea");
  const initial=pending.get(group.id)??group.answer??group.prefix??"";
  field.setAttribute("aria-label",q.label);
  if(multi){
    field.append(el("legend","Select all that apply"));
    for(const option of q.options){
      const label=el("label",null,"check"), checkbox=el("input");
      checkbox.type="checkbox"; checkbox.value=option;
      checkbox.checked=Array.isArray(initial)&&initial.includes(option);
      label.append(checkbox,document.createTextNode(option));field.append(label);
    }
  }else{
    if(q.options.length){
      field.append(new Option("Choose an answer",""));
      for(const option of q.options) field.append(new Option(option,option));
    }else {field.rows=2;field.placeholder="Your answer";field.maxLength=6000}
    field.value=initial;
  }
  const read=()=>multi?Array.from(field.querySelectorAll("input:checked"),c=>c.value):field.value;
  field.oninput=()=>pending.set(group.id,read());
  const actions=el("div",null,"actions");
  const match=!saved?suggestedMatches.get(group.id):null;
  const draft=!saved&&!match?draftedAnswers.get(group.id):null;
  async function update(answer){
    if(answer!==null&&(multi?!answer.length:!answer.trim()||answer.trim()===group.prefix?.trim())) throw new Error("Enter an answer or skip this question.");
    const payload={id:group.id,answer};
    if(answer!==null&&(match||draft)){
      payload.source=match?"match":"qwen";
      payload.proposed_answer=match?match.answer:draft.answer;
      payload.label=q.label;
    }
    const result=await api("answer",payload);
    state.groups=result.groups;if(result.applications) state.applications=result.applications;
    if(result.runtime) updateRuntime(result.runtime);
    pending.delete(group.id);suggestedMatches.delete(group.id);draftedAnswers.delete(group.id);renderQuestions();
    message(answer===null?"Answer removed.":"Answer saved on this Mac.");
    setTimeout(()=>{if(!$("message").className) message()},2200);
  }
  if(match){
    const matchBox=el("div",null,"match-box");
    const displayAnswer=Array.isArray(match.answer)?match.answer.join(", "):String(match.answer);
    matchBox.append(
      el("strong","Matches “"+match.known_label+"” · "+match.reason),
      el("p",displayAnswer,"match-answer")
    );
    const matchActions=el("div",null,"actions");
    if(match.can_merge!==false){
      matchActions.append(button("Merge & reuse",async()=>{
        const result=await api("merge_question",{source:group.id,target:match.known_id});
        state.groups=result.groups;if(result.applications) state.applications=result.applications;
        pending.delete(group.id);suggestedMatches.delete(group.id);draftedAnswers.delete(group.id);renderQuestions();
        message("Merged with “"+match.known_label+"”.");
      },"primary"));
    }
    matchActions.append(
      button("Fill answer",()=>{
        if(multi){
          const vals=new Set(Array.isArray(match.answer)?match.answer:[match.answer]);
          for(const cb of field.querySelectorAll("input[type=checkbox]")) cb.checked=vals.has(cb.value);
          field.oninput();
        }else{
          field.value=match.answer;field.oninput();field.focus();
        }
      },match.can_merge===false?"primary":""),
      button("Dismiss",()=>{
        suggestedMatches.delete(group.id);pending.delete(group.id);renderQuestions();
      })
    );
    matchBox.append(matchActions);
    box.append(matchBox);
  }else if(draft){
    const draftBox=el("div",null,"match-box qwen-box");
    draftBox.append(el("strong","Drafted by Qwen · "+draft.reason));
    const draftActions=el("div",null,"actions");
    draftActions.append(
      button("Clear draft",()=>{
        draftedAnswers.delete(group.id);pending.delete(group.id);renderQuestions();
      },"ghost")
    );
    draftBox.append(draftActions);
    box.append(draftBox);
  }
  actions.append(button(saved?"Update answer":"Save answer",()=>update(read()),"primary"));
  if(!saved&&group.suggestion) actions.append(button("Use résumé summary",()=>{
    field.value=group.suggestion;field.oninput();field.focus();
  }));
  if(saved) {
    actions.append(button("Copy",async()=>{await navigator.clipboard.writeText(multi?read().join(", "):read());message("Copied.")},"ghost"),
      button("Forget",()=>{if(confirm("Remove this saved answer for all matching applications?"))return update(null)},"danger"));
  } else {
    actions.append(
      button("Skip for now",()=>{skipped.add(group.id);renderQuestions()},"ghost"),
      button("Delete",async()=>{
        const res=await api("delete_question",{id:group.id});
        state.groups=res.groups; if(res.applications) state.applications=res.applications;
        pending.delete(group.id); suggestedMatches.delete(group.id); draftedAnswers.delete(group.id); skipped.delete(group.id);
        renderQuestions();
        message("Question deleted.");
      },"danger")
    );
  }
  box.append(field,actions);
  return box;
}
function readyJobs(scope=null){
  const activeById=new Map((state?.jobs||[]).map(j=>[j.id,j]));
  const counts=new Map();
  const ensure=id=>{
    if(!activeById.has(id)) return null;
    let entry=counts.get(id);
    if(!entry){entry={answered:new Set(),reqMissing:new Set(),optMissing:new Set()};counts.set(id,entry)}
    return entry;
  };
  if(scope) for(const id of scope) ensure(id);
  for(const group of (state?.groups||[])){
    for(const f of group.forms){
      if(scope&&!scope.has(f.job_id)) continue;
      const entry=ensure(f.job_id);
      if(!entry) continue;
      if(group.answer!==null) entry.answered.add(group.id);
      else if(!skipped.has(group.id)) (f.required?entry.reqMissing:entry.optMissing).add(group.id);
    }
  }
  return (state?.jobs||[]).filter(j=>counts.has(j.id)&&!counts.get(j.id).reqMissing.size)
    .map(j=>({job:j,answered:counts.get(j.id).answered.size,optional:counts.get(j.id).optMissing.size}));
}
function readyJobsCard(finished){
  if(!finished.length) return null;
  const box=el("article",null,"card ready-box"), head=el("div",null,"line");
  head.append(el("small","Ready to fill"),el("span",finished.length+(finished.length===1?" job ready":" jobs ready"),"badge"));
  box.append(head,el("p","All required questions for "+(finished.length===1?"this role are":"these roles are")+" answered. Launch Chrome to review and fill."));
  for(const {job,answered,optional} of finished){
    const row=el("div",null,"ready-row"), info=el("div",null,"info"), actions=el("div",null,"actions");
    info.append(el("span",job.title),metaPills([
      {text:job.company,cls:"company"},
      {text:job.location},
      {text:job.pay,cls:"pay"},
      {text:answered+(answered===1?" answer ready":" answers ready"),cls:"good"},
      optional?{text:optional+" optional left",cls:"subtle"}:null,
    ]));
    if(canFill(job)){
      const openNow=state.fill?.active&&state.fill.job_id===job.id;
      actions.append(button(openNow?"Chrome open":"Fill in Chrome",()=>openFill(job),openNow?"":"primary"));
    }
    const applyBox=el("div",null,"apply-box"), noteInput=el("input");
    applyBox.hidden=true;
    noteInput.placeholder="Submitted manually? Add an optional note (referral, résumé used…)";
    noteInput.maxLength=4000; noteInput.setAttribute("aria-label","Application note");
    const confirmApplied=button("Confirm applied",async()=>{
      state=await api("track",{id:job.id,stage:"applied",note:noteInput.value.trim()});
      selected.delete(job.id);
      renderCurrent();
      message("Marked as applied.");
    },"primary");
    const cancelApplied=el("button","Cancel","ghost"); cancelApplied.type="button";
    cancelApplied.onclick=()=>{applyBox.hidden=true;noteInput.value=""};
    noteInput.onkeydown=e=>{
      if(e.key==="Enter"){e.preventDefault();confirmApplied.click()}
      if(e.key==="Escape"){e.preventDefault();cancelApplied.click()}
    };
    applyBox.append(noteInput,confirmApplied,cancelApplied);
    const applied=el("button","Mark applied"); applied.type="button";
    applied.onclick=()=>{applyBox.hidden=!applyBox.hidden;if(!applyBox.hidden)noteInput.focus()};
    const remove=button("Remove",async()=>{
      state=await api("track",{id:job.id,stage:"skipped",note:""});
      selected.delete(job.id);
      renderCurrent();
      message("Removed "+job.title+" at "+job.company+" from Ready to fill.",false,{label:"Undo",fn:async()=>{
        state=await api("track",{id:job.id,stage:"saved",note:""});
        renderCurrent();
        message("Restored "+job.title+" at "+job.company+" to Ready to fill.");
      }});
    },"danger");
    const link=el("a","View job ↗");link.target="_blank";link.rel="noopener noreferrer";link.href=job.url;
    const draftBox=renderDraftBox(job,renderApplications);
    actions.append(makeDraftButton(job,renderApplications),applied,remove,link);
    row.append(info,actions,draftBox,applyBox);
    box.append(row);
  }
  return box;
}
function renderQuestions(){
  updateCounts();
  const library=tab==="saved",list=library?$("library"):$("queue");
  list.replaceChildren();
  let total=0, unanswered=0, skippedInView=0;
  const ready=[];
  for(const group of state.groups){
    const forms=group.forms.filter(f=>library||!scanned||scanned.has(f.job_id));
    if(!forms.length)continue;
    if(library&&group.answer===null)continue;
    if(!library&&skipped.has(group.id)){skippedInView++;continue}
    total+=forms.length;
    const item=card(group,forms);
    if(group.answer!==null) ready.push(item);
    else {list.append(item);unanswered++}
  }
  $("stats").textContent=total+" prompts  /  "+unanswered+" unanswered  /  "+ready.length+" saved";
  const hasKnown=state.groups.some(g=>g.answer!==null);
  $("matchQuestions").disabled=!unanswered||!hasKnown;
  $("autoAnswer").disabled=!unanswered;
  const proposedCount=state.groups.filter(g=>{
    if(g.answer!==null||skipped.has(g.id)) return false;
    if(!g.forms.some(f=>library||!scanned||scanned.has(f.job_id))) return false;
    return suggestedMatches.has(g.id)||draftedAnswers.has(g.id);
  }).length;
  $("acceptAll").hidden=library||!proposedCount;
  $("acceptAll").textContent="Accept all ("+proposedCount+")";
  if(library)list.append(...ready);
  else{
    const pendingJobs=new Map();
    let inactiveUnanswered=0;
    for(const group of state.groups){
      if(group.answer!==null||skipped.has(group.id)) continue;
      const forms=group.forms.filter(f=>!scanned||scanned.has(f.job_id));
      if(!forms.length) continue;
      let hasPending=false;
      for(const f of forms){
        const st=formStatus(f.job_id);
        if(st.state==="pending"){
          hasPending=true;
          const entry=pendingJobs.get(f.job_id)||{job:st.job,company:f.company,title:f.title,count:0};
          entry.count++;
          pendingJobs.set(f.job_id,entry);
        }
      }
      if(!hasPending) inactiveUnanswered++;
    }
    if(ready.length){
      const known=el("details",null,"known");
      known.append(el("summary","Review "+ready.length+" answers already available"),...ready);
      list.prepend(known);
    }
    if(pendingJobs.size||inactiveUnanswered){
      const summary=el("article",null,"card pending-apps");
      const head=el("div",null,"line");
      head.append(el("small","Pending applications for these questions"),
        el("span",(pendingJobs.size?pendingJobs.size+(pendingJobs.size===1?" pending job":" pending jobs"):"No pending jobs")+(inactiveUnanswered?" · "+inactiveUnanswered+" inactive":""),"badge"));
      summary.append(head);
      for(const [jid,entry] of pendingJobs){
        const row=el("div",null,"ready-row"), info=el("div",null,"info"), act=el("div",null,"actions");
        info.append(el("span",entry.title),metaPills([
          {text:entry.company,cls:"company"},
          {text:entry.count+" unanswered",cls:"subtle"},
        ]));
        if(entry.job&&canFill(entry.job)){
          act.append(button("Prepare & Fill",()=>prepareAndFill(entry.job),"primary"));
        }
        act.append(button("Delete",async()=>{
          const res=await api("remove_scanned_job",{job_id:jid});
          state.groups=res.groups; if(res.applications) state.applications=res.applications;
          if(scanned) scanned.delete(jid);
          renderQuestions();
          message("Removed pending questions for "+entry.company+" · "+entry.title+".");
        },"danger"));
        row.append(info,act);
        summary.append(row);
      }
      if(inactiveUnanswered){
        const row=el("div",null,"ready-row"), info=el("div",null,"info"), act=el("div",null,"actions");
        info.append(el("span",inactiveUnanswered+(inactiveUnanswered===1?" unanswered question belongs":" unanswered questions belong")+" only to already-applied or closed roles."));
        act.append(button("Delete "+inactiveUnanswered+" inactive",async()=>{
          const res=await api("prune_inactive_questions");
          state.groups=res.groups; if(res.applications) state.applications=res.applications;
          renderQuestions();
          message("Removed "+res.removed+" inactive unanswered "+(res.removed===1?"question":"questions")+".");
        },"danger"));
        row.append(info,act);
        summary.append(row);
      }
      list.prepend(summary);
    }
    if(ready.length&&!unanswered){
      const done=el("p","All questions in this selection are finished. ","empty");
      const link=el("a","Open Applications to fill in Chrome →");
      link.href="#applications"; link.onclick=e=>{e.preventDefault();go("applications")};
      done.append(link);
      list.append(done);
    }
    if(skippedInView){
      const bar=el("div",null,"empty skip-note");
      bar.append(el("span",skippedInView+(skippedInView===1?" question":" questions")+" skipped for this session."),
        button("Show skipped",()=>{skipped.clear();renderQuestions()}));
      list.append(bar);
    }
  }
  if(!list.childElementCount) list.append(el("p",library?"Saved answers will appear here.":scanned?"No supported questions found. Check the employer forms for additional fields.":"Select jobs under Matches, then choose Read questions.","empty"));
}
$("autoAnswer").onclick=()=>busy($("autoAnswer"),async()=>{
  message("Matching previous answers and drafting remaining questions with local Qwen…");
  const result=await api("auto_answer",{ids:scanned?[...scanned]:null});
  suggestedMatches.clear(); draftedAnswers.clear();
  for(const m of result.matches){
    suggestedMatches.set(m.unanswered_id,m);
    if(!pending.has(m.unanswered_id)) pending.set(m.unanswered_id,m.answer);
  }
  for(const d of result.drafted){
    draftedAnswers.set(d.id,d);
    if(!pending.has(d.id)) pending.set(d.id,d.answer);
  }
  updateRuntime(result.runtime);
  renderQuestions();
  const total=result.matches.length+result.drafted.length;
  if(total){
    const parts=[];
    if(result.matches.length) parts.push(result.matches.length+" reused");
    if(result.drafted.length) parts.push(result.drafted.length+" drafted by Qwen");
    message("Auto-answered "+total+" "+(total===1?"question":"questions")+" ("+parts.join(" · ")+"). Review below or click Accept all.");
  }else{
    message("Could not auto-answer remaining questions from your résumé and saved answers.");
  }
});
$("acceptAll").onclick=()=>busy($("acceptAll"),async()=>{
  const items=[];
  for(const g of state.groups){
    if(g.answer!==null||skipped.has(g.id)) continue;
    if(scanned&&!g.forms.some(f=>scanned.has(f.job_id))) continue;
    const m=suggestedMatches.get(g.id), d=draftedAnswers.get(g.id);
    if(!m&&!d) continue;
    const val=pending.has(g.id)?pending.get(g.id):(m?m.answer:d.answer);
    const empty=Array.isArray(val)?!val.length:!String(val||"").trim();
    if(empty) continue;
    items.push({
      id:g.id,
      answer:val,
      label:g.forms[0].label,
      source:m?"match":"qwen",
      proposed_answer:m?m.answer:d.answer,
      merge_target:m&&m.can_merge!==false?m.known_id:null,
    });
  }
  if(!items.length) throw new Error("No proposed answers ready to accept.");
  const res=await api("answer_batch",{items});
  state.groups=res.groups;
  if(res.applications) state.applications=res.applications;
  for(const item of items){
    pending.delete(item.id); suggestedMatches.delete(item.id); draftedAnswers.delete(item.id);
  }
  updateRuntime(res.runtime);
  renderQuestions();
  const total=(res.saved||0)+(res.merged||0);
  const parts=[];
  if(res.merged) parts.push(res.merged+" merged");
  if(res.saved) parts.push(res.saved+" saved");
  message("Accepted "+total+(total===1?" answer":" answers")+(parts.length?" ("+parts.join(" · ")+")":"")+".");
});
$("matchQuestions").onclick=()=>busy($("matchQuestions"),async()=>{
  message("Checking unanswered labels against saved questions with local Qwen…");
  const result=await api("match_questions",{ids:scanned?[...scanned]:null});
  suggestedMatches.clear();
  for(const m of result.matches) suggestedMatches.set(m.unanswered_id,m);
  updateRuntime(result.runtime);
  renderQuestions();
  message(result.matches.length
    ?"Found "+result.matches.length+" similar "+(result.matches.length===1?"question":"questions")+". Review and merge below."
    :"No matching questions found.");
});
api("state").then(data=>{
  state=data;
  for(const b of document.querySelectorAll("nav button")) b.disabled=false;
  loadProfile(data);
  for(const id of prefs) $(id).value=data.search[id];
  $("remote").checked=data.search.remote;
  updateCounts();
  updateRuntime(data.runtime);
  const initial=location.hash.slice(1);
  go(tabs.has(initial)?initial:data.resume?"jobs":"profile");
}).catch(e=>message(e.message,true));
