"use strict";
const $ = id => document.getElementById(id);
const contacts = ["first_name","last_name","email","phone","city","country"];
const prefs = ["roles","skills","regions","exclude"];
const tabs = new Set(["profile","jobs","questions","applications","saved"]);
const stageNames = {saved:"Saved",drafted:"Drafted",applied:"Applied",interview:"Interview",offer:"Offer",rejected:"Rejected",withdrawn:"Withdrawn",skipped:"Skipped"};
const completedStages = ["applied","interview","offer","rejected","withdrawn"];
const stageBuckets = {all:null,active:new Set(["applied","interview","offer"]),interviewing:new Set(["interview","offer"]),applied:new Set(["applied"]),closed:new Set(["rejected","withdrawn"])};
const manualFields = ["manual_company","manual_title","manual_location","manual_url","manual_pay","manual_note","manual_description"];
const selected = new Set(), skipped = new Set(), pending = new Map(), suggestedMatches = new Map();
let uploadedFacts, pendingUpload;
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
  return /^(greenhouse|ashby)\/[a-zA-Z0-9_-]+\/[a-zA-Z0-9-]+$/.test(j.id) &&
    ["job-boards.greenhouse.io","boards.greenhouse.io","jobs.ashbyhq.com"].includes(new URL(j.url).hostname);
}
function renderCurrent(){
  updateCounts();
  renderFill();
  if(tab==="profile") renderChromeSetup();
  if(tab==="jobs") renderJobs();
  if(tab==="applications") renderApplications();
  if(tab==="questions"||tab==="saved") renderQuestions();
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
    if(!v.issues.length){
      panel.append(el("p","Looks ready to submit · "+stats.join(" · ")+(v.model_note?" ("+v.model_note+")":""),"source"));
    }else{
      panel.append(el("p",stats.join(" · ")+(v.model_note?" · "+v.model_note:"")));
      const vlist=el("div",null,"verify-list");
      const applyResolved=res=>{
        state.fill=res.fill;
        if(res.profile){state.profile=res.profile;for(const id of contacts) $(id).value=res.profile[id]||""}
        if(res.groups) state.groups=res.groups;
        updateCounts();
        renderFill();
        const rem=res.verification.issues.length;
        const savedNote=res.saved==="profile"?"Saved to Profile & filled ":res.saved==="answers"?"Saved answer & filled ":"Filled ";
        message(savedNote+res.resolved+(rem?" · "+rem+(rem===1?" issue":" issues")+" left.":" · All verified and ready to submit!"));
      };
      for(const issue of v.issues){
        const row=el("div",null,"verify-item "+(issue.severity==="error"?"err":"wrn"));
        const title=el("strong",issue.field);
        title.append(el("small"," · "+(issue.severity==="error"?"Fix before submitting":"Review")+" · "+(issue.source==="qwen"?"Qwen":"Form check")));
        row.append(title,el("p",issue.message));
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
        }else if(issue.kind==="checkbox"){
          const act=el("div",null,"actions");
          act.append(button("Check box in Chrome",async()=>{
            const res=await api("fill_resolve",{field:issue.field,kind:"checkbox",value:"Checked",save:false});
            applyResolved(res);
          },"primary"));
          fix.append(act);
        }else if(issue.kind){
          let input, counter=null;
          if(issue.options&&issue.options.length){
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
            input.placeholder=issue.contact_key==="city"?"e.g. Austin, TX":issue.contact_key==="country"?"e.g. United States":"Enter your answer…";
          }
          if(issue.max_length&&input.tagName!=="SELECT"){
            input.maxLength=issue.max_length;
            counter=el("small",null,"char-count");
            const syncCount=()=>{
              const n=input.value.length;
              counter.textContent=n+" / "+issue.max_length+" chars";
              counter.classList.toggle("at-limit",n>=issue.max_length);
            };
            syncCount();
            input.oninput=syncCount;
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
          const btn=button(issue.saveable?"Save & fill in Chrome":"Fill in Chrome",async()=>{
            const val=input.value.trim();
            if(!val) throw new Error("Enter or choose an answer first.");
            const res=await api("fill_resolve",{
              field:issue.field, kind:issue.kind, value:val,
              save:saveCb?saveCb.checked:false,
              contact_key:issue.contact_key||null,
              options:issue.options||[],
              description:issue.description||"",
              required:!!issue.required,
            });
            applyResolved(res);
          },"primary");
          if(saveCb) saveCb.onchange=()=>{btn.textContent=saveCb.checked?"Save & fill in Chrome":"Fill in Chrome"};
          act.prepend(btn);
          fix.append(input);
          if(counter) fix.append(counter);
          fix.append(act);
        }
        if(fix.childElementCount) row.append(fix);
        vlist.append(row);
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
    renderFill();
    const count=res.verification.issues.length;
    message(count?"Verification found "+count+(count===1?" item":" items")+" to answer or review below.":"All verified — ready to submit in Chrome.",count>0);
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
    actions.append(applyBtn,button("Refresh preview",runPreview),button("Verify form",()=>runVerify()));
  }else{
    actions.append(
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
      row.append(button(openNow?"Chrome open":"Fill in Chrome",()=>openFill(j)));
    }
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
    row.onclick=e=>{if(!e.target.closest("button,a,input,textarea,select,.apply-box"))check.click()};
    row.prepend(check,info);
    row.append(applied,skip,link,applyBox);
    list.append(row);
  }
  if(!list.childElementCount) list.append(el("p","No matches. Try different titles or locations, or refresh the boards.","empty"));
  selection();
}
$("filter").oninput=renderJobs;
$("scan").onclick=()=>busy($("scan"),async()=>{
  message("Reading blank application forms. No applicant information is sent.");
  const result=await api("scan",{ids:[...selected]});
  skipped.clear(); suggestedMatches.clear(); scanned=new Set(result.scanned);state.groups=result.groups;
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
function card(group,forms){
  const saved=group.answer!==null, q=forms[0], box=el("article",null,"card");
  const line=el("div",null,"line");
  line.append(el("small", [...new Set(forms.map(f=>f.company))].join(", ")),
     el("span",group.evidence?"From résumé":saved?"Saved":forms.length>1?"Asked "+forms.length+" times":q.required?"Required":"Unanswered","badge"));
  box.append(line,el("h3",q.label));
  if(q.description) box.append(el("p",q.description));
  if(group.evidence) box.append(el("p",group.evidence,"source"));
  if(group.hint) box.append(el("p",group.hint,"source"));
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
  async function update(answer){
    if(answer!==null&&(multi?!answer.length:!answer.trim()||answer.trim()===group.prefix?.trim())) throw new Error("Enter an answer or skip this question.");
    const result=await api("answer",{id:group.id,answer});
    state.groups=result.groups;if(result.applications) state.applications=result.applications;
    pending.delete(group.id);suggestedMatches.delete(group.id);renderQuestions();
    message(answer===null?"Answer removed.":"Answer saved on this Mac.");
    setTimeout(()=>{if(!$("message").className) message()},2200);
  }
  const match=!saved&&!multi&&!q.options.length?suggestedMatches.get(group.id):null;
  if(match){
    const matchBox=el("div",null,"match-box");
    matchBox.append(
      el("strong","Matches “"+match.known_label+"” · "+match.reason),
      el("p",match.answer,"match-answer")
    );
    const matchActions=el("div",null,"actions");
    matchActions.append(
      button("Merge & reuse",async()=>{
        const result=await api("merge_question",{source:group.id,target:match.known_id});
        state.groups=result.groups;if(result.applications) state.applications=result.applications;
        pending.delete(group.id);suggestedMatches.delete(group.id);renderQuestions();
        message("Merged with “"+match.known_label+"”.");
      },"primary"),
      button("Fill answer",()=>{
        field.value=match.answer;field.oninput();field.focus();
      }),
      button("Dismiss",()=>{
        suggestedMatches.delete(group.id);matchBox.remove();
      })
    );
    matchBox.append(matchActions);
    box.append(matchBox);
  }
  actions.append(button(saved?"Update answer":"Save answer",()=>update(read()),"primary"));
  if(!saved&&group.suggestion) actions.append(button("Use résumé summary",()=>{
    field.value=group.suggestion;field.oninput();field.focus();
  }));
  if(saved) {
    actions.append(button("Copy",async()=>{await navigator.clipboard.writeText(multi?read().join(", "):read());message("Copied.")},"ghost"),
      button("Forget",()=>{if(confirm("Remove this saved answer for all matching applications?"))return update(null)},"danger"));
  } else actions.append(button("Skip for now",()=>{skipped.add(group.id);renderQuestions()},"ghost"));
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
    actions.append(applied,remove,link);
    row.append(info,actions,applyBox);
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
  if(library)list.append(...ready);
  else{
    if(ready.length){
      const known=el("details",null,"known");
      known.append(el("summary","Review "+ready.length+" answers already available"),...ready);
      list.prepend(known);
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
$("matchQuestions").onclick=()=>busy($("matchQuestions"),async()=>{
  message("Checking unanswered labels against saved questions with local Qwen…");
  const result=await api("match_questions",{ids:scanned?[...scanned]:null});
  suggestedMatches.clear();
  for(const m of result.matches) suggestedMatches.set(m.unanswered_id,m);
  renderQuestions();
  message(result.matches.length
    ?"Found "+result.matches.length+" similar "+(result.matches.length===1?"question":"questions")+". Review and merge below."
    :"No safe duplicate questions found.");
});
api("state").then(data=>{
  state=data;
  for(const b of document.querySelectorAll("nav button")) b.disabled=false;
  loadProfile(data);
  for(const id of prefs) $(id).value=data.search[id];
  $("remote").checked=data.search.remote;
  updateCounts();
  const initial=location.hash.slice(1);
  go(tabs.has(initial)?initial:data.resume?"jobs":"profile");
}).catch(e=>message(e.message,true));
