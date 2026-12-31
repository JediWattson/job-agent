"use strict";
const $ = id => document.getElementById(id);
const contacts = ["first_name","last_name","email","phone"];
const prefs = ["roles","skills","regions","exclude"];
const selected = new Set(), skipped = new Set(), pending = new Map();
let state, scanned = null, tab, fileBusy = false;
for(const b of document.querySelectorAll("nav button")) b.disabled=true;
function el(tag,text,cls) {
  const node=document.createElement(tag);
  if(text!=null) node.textContent=text;
  if(cls) node.className=cls;
  return node;
}
function message(text="",error=false){
  $("message").textContent=text;
  $("message").hidden=!text;
  $("message").className=error?"error":"";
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
function go(name){
  if(!state) return;
  tab=name;
  message();
  for(const section of document.querySelectorAll("section")) section.hidden=section.id!==name;
  for(const b of document.querySelectorAll("nav button")) b.setAttribute("aria-current",b.dataset.tab===name?"page":"false");
  if(name==="jobs") renderJobs();
  if(name==="questions"||name==="saved") renderQuestions();
  window.scrollTo(0,0);
}
for(const button of document.querySelectorAll("nav button")) button.onclick=()=>go(button.dataset.tab);
$("back").onclick=()=>go("jobs");
function loadProfile(data){
  for(const id of contacts) $(id).value=data.profile[id]||"";
  $("resume").value=data.resume;
  $("preview").textContent=data.resume?data.resume.split("\n").length+" experience lines · Review before saving":"";
}
$("file").onchange=async()=>{
  const file=$("file").files[0];
  if(!file) return;
  fileBusy=true;
  await busy($("save"),async()=>{
    if(file.size>8000000) throw new Error("Choose a résumé under 8 MB.");
    const encoded=await new Promise((resolve,reject)=>{
      const r=new FileReader(); r.onload=()=>resolve(r.result.split(",")[1]);r.onerror=()=>reject(r.error);r.readAsDataURL(file);
    });
    loadProfile(await api("extract",{data:encoded,filename:file.name}));
    $("filename").textContent=file.name;
    $("edit").open=true;
  });
  fileBusy=false;
};
const values=keys=>Object.fromEntries(keys.map(k=>[k,$(k).value]));
$("save").onclick=()=>busy($("save"),async()=>{
  if(fileBusy) return;
  state=await api("profile",{profile:values(contacts),resume:$("resume").value,search:{...values(prefs),remote:$("remote").checked}});
  selected.clear(); scanned=null; $("filter").value="";
  $("count").textContent=state.jobs.length;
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
function renderJobs(){
  $("count").textContent=state.jobs.length;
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
    info.append(el("span",j.title),el("small",[j.company,j.location,j.pay].filter(Boolean).join("  ·  ")));
    const link=el("a","View job ↗");link.target="_blank";link.rel="noopener noreferrer";link.href=j.url;
    if (/^(greenhouse|ashby)\/[a-zA-Z0-9_-]+\/[a-zA-Z0-9-]+$/.test(j.id) &&
        ["job-boards.greenhouse.io","boards.greenhouse.io","jobs.ashbyhq.com"].includes(new URL(j.url).hostname)) {
      const copy=button("Copy fill command",async()=>{
        await navigator.clipboard.writeText("job-agent fill "+j.id);
        message("Command copied. Run it in Terminal to review the fields before filling.");
      });
      copy.addEventListener("click", e=>e.stopPropagation());
      row.append(copy);
    }
    row.onclick=e=>{if(e.target!==check&&e.target!==link)check.click()};
    row.prepend(check,info);row.append(link);list.append(row);
  }
  if(!list.childElementCount) list.append(el("p","No matches. Try different titles or locations, or refresh the boards.","empty"));
  selection();
}
$("filter").oninput=renderJobs;
$("scan").onclick=()=>busy($("scan"),async()=>{
  message("Reading blank application forms. No applicant information is sent.");
  const result=await api("scan",{ids:[...selected]});
  skipped.clear(); scanned=new Set(result.scanned);state.groups=result.groups;
  $("errors").textContent=result.errors.length?"Could not read: "+result.errors.join(" · "):"";
  go("questions");
});
function button(title,fn,cls){
  const b=el("button",title,cls);b.onclick=()=>busy(b,fn);return b;
}
function card(group,forms){
  const saved=group.answer!==null, q=forms[0], box=el("article",null,"card");
  const line=el("div",null,"line");
  line.append(el("small", [...new Set(forms.map(f=>f.company))].join(", ")),
     el("span",saved?"Saved":forms.length>1?"Asked "+forms.length+" times":q.required?"Required":"Unanswered","badge"));
  box.append(line,el("h3",q.label));
  const details=el("details");
  const scope=q.scope==="all"?"Reusable on matching forms":q.scope===q.job_id?"For this listing":q.scope.includes("@")?"Same employer and location":"For this employer";
  details.append(el("summary",scope+" · "+forms.length+(forms.length===1?" job":" jobs")));
  for(const f of forms) details.append(el("p",f.company+" · "+f.title+" · "+f.location+"\n"+f.label+(f.required?" (required)":"")));
  box.append(details);
  const field=el(q.options.length?"select":"textarea");
  field.setAttribute("aria-label",q.label);
  if(q.options.length){
    field.append(new Option("Choose an answer",""));
    for(const option of q.options) field.append(new Option(option,option));
  } else {field.rows=2;field.placeholder="Your answer";field.maxLength=6000}
  field.value=pending.get(group.id)??group.answer??"";
  field.oninput=()=>pending.set(group.id,field.value);
  const actions=el("div",null,"actions");
  async function update(answer){
    if(answer!==null&&!answer.trim()) throw new Error("Enter an answer or skip this question.");
    const result=await api("answer",{id:group.id,answer});
    state.groups=result.groups;pending.delete(group.id);renderQuestions();
    message(answer===null?"Answer removed.":"Answer saved on this Mac.");
    setTimeout(()=>{if(!$("message").className) message()},2200);
  }
  actions.append(button(saved?"Update answer":"Save answer",()=>update(field.value),"primary"));
  if(saved) {
    actions.append(button("Copy",async()=>{await navigator.clipboard.writeText(field.value);message("Copied.")}),
      button("Forget",()=>{if(confirm("Remove this saved answer for all matching applications?"))return update(null)}));
  } else actions.append(button("Skip for now",()=>{skipped.add(group.id);box.hidden=true}));
  box.append(field,actions);
  return box;
}
function renderQuestions(){
  const library=tab==="saved",list=library?$("library"):$("queue");
  list.replaceChildren();
  let total=0, unanswered=0;
  const ready=[];
  for(const group of state.groups){
    if(library&&group.answer===null || !library&&skipped.has(group.id))continue;
    const forms=group.forms.filter(f=>library||!scanned||scanned.has(f.job_id));
    if(!forms.length)continue;
    total+=forms.length;
    const item=card(group,forms);
    if(group.answer!==null) ready.push(item);
    else {list.append(item);unanswered++}
  }
  $("stats").textContent=total+" prompts  /  "+unanswered+" unanswered  /  "+ready.length+" saved";
  if(!library&&ready.length)list.append(el("h2","Ready to reuse"));
  list.append(...ready);
  if(!list.childElementCount) list.append(el("p",library?"Saved answers will appear here.":scanned?"No supported questions found. Check the employer forms for additional fields.":"Select jobs under Matches, then choose Read questions.","empty"));
}
api("state").then(data=>{
  state=data;
  for(const b of document.querySelectorAll("nav button")) b.disabled=false;
  loadProfile(data);
  for(const id of prefs) $(id).value=data.search[id];
  $("remote").checked=data.search.remote;
  $("count").textContent=data.jobs.length;
  go(data.resume?"jobs":"profile");
}).catch(e=>message(e.message,true));
