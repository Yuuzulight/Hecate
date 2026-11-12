"use strict";
(function(){
  const root=document.getElementById("operations"), status=document.getElementById("status"), refresh=document.getElementById("refresh");
  const el=(tag,text)=>{const n=document.createElement(tag);if(text!=null)n.textContent=String(text);return n;};
  const value=x=>x==null?"Unavailable":typeof x==="number"?x.toLocaleString(undefined,{maximumFractionDigits:4}):String(x);
  function panel(title,note){const s=el("section");s.append(el("h2",title),el("p",note));root.append(s);return s;}
  function table(s,rows,cols){
    if(!rows.length){s.append(el("p","No recorded observations yet. Missing history is not zero."));return;}
    const wrap=el("div");wrap.className="scroll";wrap.tabIndex=0;wrap.setAttribute("role","region");wrap.setAttribute("aria-label","Scrollable operational data");
    const t=el("table"),thead=el("thead"),hr=el("tr"),body=el("tbody");
    for(const [,name]of cols){const th=el("th",name);th.scope="col";hr.append(th);}thead.append(hr);
    for(const row of rows){const tr=el("tr");for(const[key]of cols)tr.append(el("td",value(row[key])));body.append(tr);}
    t.append(thead,body);wrap.append(t);s.append(wrap);
  }
  function spark(s,rows,fields,label){
    const all=rows.flatMap(r=>fields.map(f=>Number(r[f.key]))).filter(Number.isFinite);
    if(!all.length)return;
    const max=Math.max(1,...all),svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
    svg.setAttribute("viewBox","0 0 800 190");svg.setAttribute("role","img");svg.setAttribute("aria-label",label);
    const first=rows.length?Date.parse(rows[0].day):0,last=rows.length?Date.parse(rows[rows.length-1].day):first;
    for(const field of fields){let path="",previous=null;
      for(const r of rows){const v=r[field.key],day=Date.parse(r.day);if(v==null||!Number.isFinite(Number(v))){previous=null;continue;}
        const x=30+(day-first)/Math.max(86400000,last-first)*730,y=160-Number(v)/max*140;
        path+=`${previous!==null&&day-previous===86400000?"L":"M"}${x},${y} `;previous=day;
        const c=document.createElementNS(svg.namespaceURI,"circle");for(const[k,v]of Object.entries({cx:x,cy:y,r:3,fill:field.color}))c.setAttribute(k,v);svg.append(c);
      }
      const p=document.createElementNS(svg.namespaceURI,"path");for(const[k,v]of Object.entries({d:path,fill:"none",stroke:field.color,"stroke-width":2}))p.setAttribute(k,v);svg.append(p);
    }
    s.append(el("p",label+" · "+fields.map(f=>f.label).join(" · ")+". Exact dates and values are in the table."),svg);
  }
  async function load(){
    const token=sessionStorage.getItem("hecate-access-token"),expiry=Number(sessionStorage.getItem("hecate-token-expiry"));
    if(!token||expiry<=Date.now()){root.replaceChildren();status.textContent="Sign in through the Hecate link above, then return here. Operational data has not been requested.";return;}
    refresh.disabled=true;status.textContent="Loading authenticated aggregates…";
    try{
      const response=await fetch("/operations/data",{headers:{Authorization:`Bearer ${token}`},cache:"no-store"});
      if(response.status===401||response.status===403){root.replaceChildren();throw new Error("Sign-in expired or access was denied. Sign in through Hecate again.");}
      if(!response.ok)throw new Error("Operations could not be loaded. The warehouse may be waking up; try again shortly.");
      const data=await response.json();root.replaceChildren();status.textContent=`Read at ${data.collected_at} (UTC). This view refreshes on request.`;
      const health=panel("Runtime health","Warehouse connectivity is checked on this read. Missing batch instrumentation and unreachable history stores are shown separately.");
      table(health,[{...data.warehouse,usage_store:data.usage.status,batch_store:data.batches.status}],[["status","Warehouse"],["repositories","Projects"],["last_extraction","Last extraction"],["usage_store","Usage history"],["batch_store","Batch history"]]);
      const batches=panel("Batch outcomes and phase timings","Up to 60 recorded runs, retained for 32 days. A failed or degraded run shows the phase and exception type, never raw error text.");
      const runs=data.batches.runs||[];
      table(batches,runs,[["started_at","Started UTC"],["finished_at","Finished UTC"],["mode","Mode"],["status","Outcome"]]);
      for(const run of runs.slice(0,5)){const d=el("details");d.append(el("summary",`${run.started_at} · ${run.status}`));table(d,run.phases||[],[["name","Phase"],["status","Outcome"],["seconds","Seconds"],["error_type","Error type"]]);batches.append(d);}
      const usage=panel("Questions, tokens and estimated spend","Instrumented /ask requests only. Estimates use application token pricing and exclude embedding, forecast, judge, infrastructure and provider adjustments. This is not an invoice.");
      const days=(data.usage.days||[]).map(r=>({...r,estimated_usd:Number(r.estimated_cost_microusd||0)/1e6})).sort((a,b)=>a.day.localeCompare(b.day));
      spark(usage,days,[{key:"input_tokens",color:"#b2a2ff",label:"Input tokens (purple)"},{key:"output_tokens",color:"#88e8c2",label:"Output tokens (green)"}],"Daily tokens (UTC)");
      spark(usage,days,[{key:"estimated_usd",color:"#ffd48c",label:"Estimated USD (amber)"}],"Daily estimated model spend (UTC)");
      table(usage,[...days].reverse(),[["day","UTC day"],["questions","Questions admitted"],["failed_requests","Failed requests"],["input_tokens","Input tokens"],["output_tokens","Output tokens"],["estimated_usd","Estimated USD"],["cache_hits","Context cache hits"],["last_recorded_at","Last recorded UTC"]]);
      const quality=panel("Answer quality over time","Scores from recorded evaluations only. Each metric has its own denominator; unknown scores and hallucination labels are excluded from that metric. Evaluation counts do not measure all user answers.");
      const scores=(data.evaluations.days||[]).map(r=>({...r,hallucination_pct:r.hallucination_scored?100*r.hallucinations/r.hallucination_scored:null})).sort((a,b)=>a.day.localeCompare(b.day));
      spark(quality,scores,[{key:"faithfulness",color:"#b2a2ff",label:"Faithfulness (purple)"},{key:"relevance",color:"#88e8c2",label:"Relevance (green)"}],"Daily mean evaluation scores");
      spark(quality,scores,[{key:"hallucination_pct",color:"#fa9fb7",label:"Hallucination rate % (pink)"}],"Daily hallucination rate among labelled evaluations");
      table(quality,[...scores].reverse(),[["day","UTC day"],["evaluations","Evaluations"],["faithfulness","Mean faithfulness"],["faithfulness_scored","Faithfulness N"],["relevance","Mean relevance"],["relevance_scored","Relevance N"],["hallucination_pct","Hallucination %"],["hallucination_scored","Labels N"],["mean_latency_ms","Mean latency ms"]]);
      const notes=panel("Coverage and limitations","");for(const note of data.notes||[])notes.append(el("p",note));
    }catch(error){status.textContent=error.message;}finally{refresh.disabled=false;}
  }
  refresh.addEventListener("click",load);load();
})();
