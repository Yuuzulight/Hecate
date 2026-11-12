/* Public snapshot interactions. No requests, dependencies or HTML injection. */
(function () {
  "use strict";
  const numeric = x => typeof x === "number" && Number.isFinite(x);
  const text = x => x == null ? "Unavailable" : numeric(x) ? x.toLocaleString(undefined, {maximumFractionDigits: 2}) : String(x);
  const sortBy = (rows, key) => [...rows].sort((a,b) => (numeric(b[key]) ? b[key] : -Infinity) - (numeric(a[key]) ? a[key] : -Infinity) || String(a.id || a.name).localeCompare(String(b.id || b.name)));
  function filterProjects(rows, filters) {
    const term = filters.search.trim().toLowerCase();
    return rows.filter(p => (!term || `${p.name} ${p.id}`.toLowerCase().includes(term)) &&
      (!filters.source || p.source === filters.source) && (!filters.language || (p.language || "Unknown") === filters.language) &&
      (!filters.history || numeric(p.days_observed) && p.days_observed >= filters.history));
  }
  function aggregate(rows, field) {
    const result = new Map();
    for (const row of rows) {
      const name = row[field] || "Unknown";
      result.set(name, (result.get(name) || 0) + 1);
    }
    return [...result].map(([name,count]) => ({name,count})).sort((a,b) => b.count-a.count || a.name.localeCompare(b.name));
  }
  // Pure exports make filtering and ranking testable without browser automation.
  if (typeof module !== "undefined") module.exports = {filterProjects, aggregate, sortBy, text};
  if (typeof document === "undefined") return;
  const payload = JSON.parse(document.getElementById("dashboard-payload").textContent);
  const data = payload.sections, projects = data.projects || [], panels = payload.panels;
  const byId = new Map(projects.map(p => [p.id,p]));
  const node = (tag, content, cls) => {
    const el = document.createElement(tag);
    if (content != null) el.textContent = String(content);
    if (cls) el.className = cls;
    return el;
  };
  const add = (parent, ...children) => {parent.append(...children); return parent;};
  const section = (id, title, note) => {
    let el = document.getElementById(id);
    if (!el) {el = node("section"); el.id=id; document.querySelector("footer").before(el);}
    el.replaceChildren(node("h2",title),node("p",note,"muted"));
    return el;
  };
  const controls = document.getElementById("dashboard-controls");
  const search = node("input"); search.type="search"; search.placeholder="Search project name or ID";
  const source = node("select"), language = node("select"), history = node("select"), windowSelect = node("select");
  function option(select,value,label) {const opt=node("option",label); opt.value=value; select.append(opt);}
  option(source,"","All sources"); for (const s of [...new Set(projects.map(p=>p.source))].sort()) option(source,s,s);
  option(language,"","All languages"); for (const l of [...new Set(projects.map(p=>p.language || "Unknown"))].sort()) option(language,l,l);
  for (const n of [0,7,30,60,90]) option(history,String(n),n ? `${n}+ days observed` : "Any history");
  for (const n of [1,7,30]) option(windowSelect,String(n),`${n}-day growth`); windowSelect.value="7";
  for (const [label,input] of [["Search",search],["Source",source],["Language",language],["Minimum history",history],["Growth window",windowSelect]]) {
    const wrap=node("label",label); wrap.append(input); controls.append(wrap);
  }
  const urlState=new URLSearchParams(window.location.search);
  const setKnownValue=(control,key)=>{const value=urlState.get(key);if(value!==null&&[...control.options].some(o=>o.value===value)) control.value=value;};
  search.value=urlState.get("q")||"";
  setKnownValue(source,"source"); setKnownValue(language,"language"); setKnownValue(history,"history"); setKnownValue(windowSelect,"window");
  let requestedProject=byId.has(urlState.get("project")) ? urlState.get("project") : null;
  const comparisonIds=new Set((urlState.get("compare")||"").split(",").filter(id=>byId.has(id)).slice(0,3));
  const reset=node("button","Reset filters"); reset.type="button"; controls.append(reset);
  const scope=node("p",null,"notice"); scope.setAttribute("role","status"); scope.setAttribute("aria-live","polite"); controls.after(scope);
  const brief=section("brief","Today’s brief","A compact read of the projects in the current filter.");
  const spotlight=section("discovery-spotlight","Hecate found this","Recent discoveries surfaced from the project catalogue and public discussion signals.");
  const provenance=section("how-it-works","How this snapshot is built","Public provenance and data boundaries.");
  const overview=section("changes","What changed?","Comparisons use stored observations. Momentum comparisons require two successful exports on different observation dates.");
  controls.before(overview);
  const freshness=section("freshness","Freshness and collection gaps","Source freshness is recent within 36 hours. Ages update in your browser; this export does not refresh itself.");
  controls.before(freshness);
  const generated=Date.parse(payload.generated_at), age=(Date.now()-generated)/3600000;
  freshness.append(node("p",`Export age: ${Math.max(0,age).toFixed(1)} hours${age>36 ? " — STALE EXPORT" : age < -1 ? " — FUTURE TIMESTAMP" : ""}. Latest successful export: ${payload.generated_at}.`,age>36 ? "warning" : ""));
  const fresh=data.freshness || {};
  for (const s of fresh.sources || []) {
    const hours=s.last_extracted_at ? (Date.now()-Date.parse(s.last_extracted_at))/3600000 : null;
    freshness.append(node("p",`${s.source}: ${hours==null ? "Unavailable" : hours < -1 ? "Future timestamp" : `${Math.max(0,hours).toFixed(1)} hours old${hours>36 ? " — STALE" : ""}`} · ${s.last_extracted_at || "No extraction timestamp"}`));
  }
  freshness.append(node("p",`Missing snapshot dates inside the observed range: ${(fresh.missing_snapshot_dates || []).join(", ") || "None"}. Latest forecast: ${fresh.forecast_date || "Unavailable"}. Individual project gaps remain visible in drilldowns.`));
  if (fresh.forecast_date) {
    const forecastAge=(Date.now()-Date.parse(fresh.forecast_date+"T00:00:00Z"))/86400000;
    freshness.append(node("p",`Forecast age: ${Math.max(0,forecastAge).toFixed(1)} days${forecastAge>2 ? " — STALE FORECAST" : ""}.`,forecastAge>2 ? "warning" : ""));
  }
  const comparison=section("compare","Compare projects","Pin up to three projects to compare their current signals, observations and seven-day forecast direction.");
  const drill=section("project-detail","Project details","Choose a project or click a project name in a ranking. Histories cover up to 60 growth leaders; other projects retain their current profile and forecasts.");
  const navigation = document.querySelector('nav[aria-label="Dashboard sections"]');
  scope.after(navigation);
  for(const [id,label] of [["brief","Today’s brief"],["discovery-spotlight","Discoveries"],["how-it-works","How it works"],["compare","Compare"]]) {const link=node("a",label);link.href=`#${id}`;navigation.append(link);}
  navigation.after(provenance,brief,spotlight,freshness,overview,comparison,drill);
  const picker=node("select"); picker.setAttribute("aria-label","Project to inspect");
  const drillBody=node("div"); drill.append(picker,drillBody);
  function syncUrl(selectedId) {
    const next=new URLSearchParams();
    if(search.value.trim()) next.set("q",search.value.trim());
    if(source.value) next.set("source",source.value); if(language.value) next.set("language",language.value);
    if(history.value!=="0") next.set("history",history.value); if(windowSelect.value!=="7") next.set("window",windowSelect.value);
    if(selectedId) next.set("project",selectedId); if(comparisonIds.size) next.set("compare",[...comparisonIds].join(","));
    const query=next.toString(); window.history.replaceState(null,"",`${window.location.pathname}${query ? `?${query}` : ""}`);
  }
  function inspectProject(id) {
    if(!byId.has(id)) return;
    if([...picker.options].some(o=>o.value===id)) picker.value=id;
    showProject(id); syncUrl(id); drill.scrollIntoView({behavior:"smooth"});
  }
  function table(target, rows, columns, clickable=true) {
    if (!rows.length) {target.append(node("p","No matching observations. Missing data is not zero.","empty")); return;}
    const wrap=node("div",null,"scroll"); wrap.tabIndex=0; wrap.setAttribute("role","region"); wrap.setAttribute("aria-label","Scrollable data table");
    const el=node("table"), head=node("thead"), hr=node("tr"), body=node("tbody");
    for (const [,label] of columns) {const th=node("th",label); th.scope="col"; hr.append(th);} head.append(hr);
    for (const row of rows) {
      const tr=node("tr");
      for (const [key] of columns) {
        const td=node("td");
        if (key==="name" && clickable && row.id && byId.has(row.id)) {
          const link=node("button",row.name,"project-link"); link.type="button";
          link.addEventListener("click",()=>inspectProject(row.id)); td.append(link);
        } else td.textContent=text(row[key]);
        tr.append(td);
      }
      body.append(tr);
    }
    el.append(head,body); wrap.append(el); target.append(wrap);
  }
  const svgNode = (tag, attrs) => {const el=document.createElementNS("http://www.w3.org/2000/svg",tag); for(const [k,v] of Object.entries(attrs)) el.setAttribute(k,String(v)); return el;};
  function plot(target, series, label, bands=[]) {
    const points=series.flatMap(s=>s.points).concat(bands.flatMap(b=>[{day:b.day,value:b.low},{day:b.day,value:b.high}])).filter(p=>numeric(p.value) && Number.isFinite(Date.parse(p.day)));
    if(!points.length) {target.append(node("p","No chart observations available.")); return;}
    const times=points.map(p=>Date.parse(p.day)), values=points.map(p=>p.value);
    const lo=Math.min(...values), hi=Math.max(...values), start=Math.min(...times), end=Math.max(...times);
    const x=day=>55+(Date.parse(day)-start)/Math.max(86400000,end-start)*700, y=value=>190-(value-lo)/Math.max(1,hi-lo)*150;
    const fig=node("figure"); fig.append(node("figcaption",label));
    const svg=svgNode("svg",{viewBox:"0 0 810 235",role:"img","aria-label":label});
    const title=svgNode("title",{}); title.textContent=label; svg.append(title);
    for(const v of [lo,hi]) {const txt=svgNode("text",{x:0,y:y(v),fill:"#b4bfd4","font-size":11}); txt.textContent=text(v); svg.append(txt);}
    for(const t of [start,end]) {const txt=svgNode("text",{x:x(new Date(t).toISOString()),y:225,fill:"#b4bfd4","font-size":11,"text-anchor":t===start?"start":"end"}); txt.textContent=new Date(t).toISOString().slice(0,10); svg.append(txt);}
    for (const b of bands.filter(b=>numeric(b.low)&&numeric(b.high)&&b.low<=b.high)) {
      const range=svgNode("line",{x1:x(b.day),x2:x(b.day),y1:y(b.low),y2:y(b.high),stroke:"#ffd48c","stroke-width":10,opacity:.5});
      const title=svgNode("title",{}); title.textContent=b.tooltip || `Forecast range\nDate: ${b.day}\nP10: ${text(b.low)}\nP90: ${text(b.high)}`;
      range.append(title); svg.append(range);
    }
    for(const s of series) {
      let path="", previous=null;
      for(const p of s.points) {
        if(!numeric(p.value)){previous=null;continue;}
        const stamp=Date.parse(p.day), adjacent=previous!==null && (stamp-previous<=86400000 || s.connectGaps);
        path+=`${adjacent?"L":"M"}${x(p.day).toFixed(1)},${y(p.value).toFixed(1)} `;
        const point=svgNode("circle",{cx:x(p.day),cy:y(p.value),r:3,fill:s.color,tabindex:0});
        const title=svgNode("title",{}); title.textContent=p.tooltip || `${s.name}\nDate: ${p.day}\nValue: ${text(p.value)}`;
        point.append(title); svg.append(point); previous=stamp;
      }
      svg.append(svgNode("path",{d:path,fill:"none",stroke:s.color,"stroke-width":2}));
    }
    fig.append(svg,node("p",series.map(s=>s.name).join(" · ")+ (bands.length?" · Amber: P10–P90 range at forecast target":""),"muted")); target.append(fig);
  }
  function showProject(id) {
    drillBody.replaceChildren(); const p=byId.get(id); if(!p) return;
    drillBody.append(node("h3",`${p.name} · ${p.source}`));
    try {const url=new URL(p.url); if(["https:","http:"].includes(url.protocol)) {const link=node("a","Open project");link.href=url.href;link.rel="noopener noreferrer";drillBody.append(link);}} catch (_) {}
    const compareButton=node("button",comparisonIds.has(id) ? "Remove from comparison" : "Add to comparison"); compareButton.type="button";
    if(!comparisonIds.has(id) && comparisonIds.size>=3) {compareButton.disabled=true; compareButton.title="Remove a pinned project before adding another.";}
    compareButton.addEventListener("click",()=>toggleComparison(id)); drillBody.append(compareButton);
    table(drillBody,[p],[["language","Language"],["stars","Stars"],["downloads","Downloads"],["as_of","Observed"],["days_observed","Days observed"],["stars_gained_1d","1d gain"],["stars_gained_7d","7d gain"],["stars_gained_30d","30d gain"],["momentum","Momentum"],["momentum_change","Momentum change"],["previous_momentum_date","Compared with"],["growth_component","Growth component"],["usage_component","Usage component"],["attention_component","Attention component"],["posts","Discussion posts"],["linked_posts","Directly linked posts"]],false);
    const hist=(data.project_history||[]).filter(r=>r.id===id), forecasts=(data.project_forecasts||[]).filter(r=>r.id===id);
    const actual={name:"Observed stars (purple)",color:"#b2a2ff",points:hist.map(r=>({
      day:r.day, value:r.stars,
      tooltip:`Observed stars\nDate: ${r.day}\nStars: ${text(r.stars)}\nCumulative mentions: ${text(r.mention_count)}`
    }))};
    const forecastPoints=[], bands=[];
    for(const f of forecasts) if(!f.suppressed_reason && numeric(f.predicted_stars_p50)) {
      const day=new Date(Date.parse(f.forecast_date+"T00:00:00Z")+f.horizon_days*86400000).toISOString().slice(0,10);
      forecastPoints.push(
        {day:f.forecast_date,value:f.baseline_stars,tooltip:`Forecast baseline\nRun date: ${f.forecast_date}\nStars: ${text(f.baseline_stars)}\nHorizon: ${f.horizon_days} days`},
        {day,value:f.predicted_stars_p50,tooltip:`Forecast median\nRun date: ${f.forecast_date}\nTarget date: ${day}\nHorizon: ${f.horizon_days} days\nP10: ${text(f.predicted_stars_p10)}\nP50: ${text(f.predicted_stars_p50)}\nP90: ${text(f.predicted_stars_p90)}`}
      );
      bands.push({day,low:f.predicted_stars_p10,high:f.predicted_stars_p90,tooltip:`Forecast range\nRun date: ${f.forecast_date}\nTarget date: ${day}\nP10: ${text(f.predicted_stars_p10)}\nP90: ${text(f.predicted_stars_p90)}`});
    }
    plot(drillBody,[actual,{name:"Forecast median endpoints (amber)",color:"#ffd48c",points:forecastPoints}],"Observed stars and forecast ranges",bands);
    if(!hist.length) drillBody.append(node("p","Daily history is not exported for this project; it is outside the bounded 60-project history selection.","notice"));
    else {
      const gapCount=hist.slice(1).filter((r,i)=>Date.parse(r.day)-Date.parse(hist[i].day)>86400000).length;
      drillBody.append(node("p",`${hist.length} snapshots · ${gapCount} calendar gaps; gaps are not interpolated. Charts use actual observations, not generated daily predictions.`));
    }
    table(drillBody,forecasts,[["forecast_date","Run date"],["horizon_days","Days ahead"],["baseline_stars","Baseline stars"],["predicted_stars_p10","P10 stars"],["predicted_stars_p50","P50 stars"],["predicted_stars_p90","P90 stars"],["suppressed_reason","Suppression reason"],["model_version","Model"]],false);
    table(drillBody,hist,[["day","Day"],["stars","Observed stars"],["mention_count","Cumulative mentions"]],false);
  }
  function latestForecast(id) {
    return (data.project_forecasts||[]).filter(r=>r.id===id&&r.horizon_days===7&&!r.suppressed_reason&&numeric(r.predicted_stars_p50)).sort((a,b)=>String(b.forecast_date).localeCompare(String(a.forecast_date)))[0];
  }
  function renderComparison() {
    comparison.replaceChildren(node("h2","Compare projects"),node("p","Pin up to three projects to compare their current signals, observations and seven-day forecast direction.","muted"));
    const chosen=[...comparisonIds].map(id=>byId.get(id)).filter(Boolean);
    if(!chosen.length) {comparison.append(node("p","No projects pinned yet. Add a project from its detail view.")); return;}
    const pins=node("div",null,"pins");
    for(const p of chosen) {const remove=node("button",`Remove ${p.name}`);remove.type="button";remove.addEventListener("click",()=>{comparisonIds.delete(p.id);renderComparison();showProject(picker.value);syncUrl(picker.value);});pins.append(remove);}
    comparison.append(pins);
    const rows=chosen.map(p=>{const forecast=latestForecast(p.id);return {...p,forecast_gain:forecast ? forecast.predicted_stars_p50-forecast.baseline_stars : null,forecast_range:forecast ? `${text(forecast.predicted_stars_p10)}–${text(forecast.predicted_stars_p90)}` : "Unavailable"};});
    table(comparison,rows,[["name","Project"],["stars","Stars"],["stars_gained_7d","7d gain"],["momentum","Momentum"],["attention","Attention"],["forecast_gain","Forecast P50 gain"],["forecast_range","P10–P90 stars"]]);
    if(chosen.length<2) comparison.append(node("p","Pin one more project for a side-by-side history chart.","notice"));
    const colors=["#b2a2ff","#88e8c2","#ffd48c"];
    plot(comparison,chosen.map((p,index)=>({name:p.name,color:colors[index],points:(data.project_history||[]).filter(r=>r.id===p.id).map(r=>({day:r.day,value:r.stars,tooltip:`Observed stars\n${p.name}\nDate: ${r.day}\nStars: ${text(r.stars)}`}))})),"Observed stars for pinned projects; gaps remain unconnected");
    if(chosen.some(p=>!(data.project_history||[]).some(r=>r.id===p.id))) comparison.append(node("p","Some pinned projects have no exported daily history because the public history is bounded to growth leaders.","notice"));
  }
  function toggleComparison(id) {
    if(comparisonIds.has(id)) comparisonIds.delete(id); else if(comparisonIds.size<3) comparisonIds.add(id); else return;
    renderComparison(); showProject(id); syncUrl(id);
  }
  picker.addEventListener("change",()=>{showProject(picker.value);syncUrl(picker.value);});
  function renderPanel(key, records, columnsOverride) {
    const def=panels.find(p=>p[0]===key); if(!def) return;
    const note=key==="growth" ? `Ranked by ${windowSelect.value}-day star gains. Windows use the nearest observation on or before the boundary.` : def[2];
    const target=section(key,def[1],note+" Project filters apply before ranking. Up to 20 rows shown.");
    table(target,records.slice(0,20),columnsOverride||def[3]);
  }
  function bars(target,rows,label,units="projects") {
    target.append(node("h3",label)); const max=Math.max(1,...rows.map(r=>r.count));
    for(const row of rows.slice(0,20)) {
      const line=node("div",null,"barrow"), meter=node("meter"); meter.min=0;meter.max=max;meter.value=row.count;
      meter.setAttribute("aria-label",`${row.name}: ${text(row.count)} ${units}`); line.append(node("span",row.name),meter,node("b",text(row.count)));target.append(line);
    }
  }
  function briefItem(target,title,headline,detail,id) {
    const item=node("div",null,"brief-item"); item.append(node("h3",title),node("strong",headline),node("p",detail,"muted"));
    if(id) {const action=node("button","Inspect project");action.type="button";action.addEventListener("click",()=>inspectProject(id));item.append(action);}
    target.append(item);
  }
  function renderBrief(filtered,forecasts,gain,days) {
    brief.replaceChildren(node("h2","Today’s brief"),node("p","A compact read of the projects in the current filter.","muted"));
    const grid=node("div",null,"brief-grid"), mover=sortBy(filtered.filter(p=>numeric(p[gain])),gain)[0], attention=sortBy(filtered.filter(p=>numeric(p.attention)),"attention")[0], found=[...filtered].filter(p=>p.origin==="discovered").sort((a,b)=>String(b.discovered_on).localeCompare(String(a.discovered_on)))[0], forecast=sortBy(forecasts,"predicted_gain")[0];
    if(mover) briefItem(grid,`Biggest mover · ${days} days`,mover.name,`${text(mover[gain])} stars gained · ${mover.source}`,mover.id);
    else briefItem(grid,`Biggest mover · ${days} days`,"No comparable observation","The active filter has no measured growth window.");
    if(attention) briefItem(grid,"Attention signal",attention.name,`${text(attention.posts)} public discussion posts · attention ${text(attention.attention)}`,attention.id);
    else briefItem(grid,"Attention signal","No public discussion signal","No matched discussion posts in the active filter.");
    if(forecast) briefItem(grid,"Forecast worth watching",forecast.name,`P50: ${text(forecast.predicted_gain)} stars in 7 days · range ${text(forecast.predicted_stars_p10)}–${text(forecast.predicted_stars_p90)}`,forecast.id);
    else briefItem(grid,"Forecast worth watching","No usable seven-day forecast","The active filter has no eligible forecast.");
    brief.append(grid);
    spotlight.replaceChildren(node("h2","Hecate found this"),node("p","Recent discoveries surfaced from the project catalogue and public discussion signals.","muted"));
    if(found) {spotlight.append(node("h3",found.name),node("p",`Found on ${found.discovered_on || "an unavailable date"} through ${found.source}. Current snapshot: ${text(found.stars)} stars, ${text(found.posts)} public discussion posts.`));const action=node("button","Inspect discovery");action.type="button";action.addEventListener("click",()=>inspectProject(found.id));spotlight.append(action);}
    else spotlight.append(node("p","No discovered project matches the active filter."));
  }
  function renderProvenance() {
    provenance.replaceChildren(node("h2","How this snapshot is built"),node("p","Public provenance and data boundaries.","muted"));
    const details=node("details"), summary=node("summary","Daily AWS data lineage"); details.append(summary);
    const list=node("ul");
    for(const line of ["A scheduled AWS batch collects public repository, package and discussion signals, then stores the analytical snapshot in Aurora PostgreSQL.","dbt models prepare the analytics layer; embeddings support retrieval, and forecast runs write probabilistic star projections.","The public dashboard is a static S3 snapshot generated after the daily run. The operational dashboard remains authenticated.","Public sources include repository/package catalogues and public discussion signals. No private questions, tokens, spend, or operational metrics are exported here."]) list.append(node("li",line));
    details.append(list); provenance.append(details);
  }
  function renderForecastCredibility(forecasts) {
    const target=document.getElementById("forecasts"); if(!target) return;
    const score=(data.forecast_scores||[]).filter(r=>r.horizon_days===7&&numeric(r.improvement_pct)).sort((a,b)=>(b.scored||0)-(a.scored||0))[0];
    const credibility=node("p",null,"notice");
    if(score) credibility.textContent=`Forecast context: in the latest scored 7-day cohort, the model’s MAE was ${text(score.improvement_pct)}% lower than a no-change baseline across ${text(score.scored)} outcomes; the P10–P90 interval covered ${text(score.interval_coverage_pct)}% of scored outcomes. This is monitoring, not a controlled backtest.`;
    else credibility.textContent=`Forecast context: ${text(forecasts.length)} filtered seven-day forecasts are shown. Scored historical accuracy is not available in this export.`;
    target.append(credibility);
  }
  function update() {
    const filters={search:search.value,source:source.value,language:language.value,history:Number(history.value)}, days=Number(windowSelect.value), gain=`stars_gained_${days}d`;
    const filtered=filterProjects(projects,filters), ids=new Set(filtered.map(p=>p.id));
    const total=projects[0]?.catalogue_total ?? projects.length;
    scope.textContent=`${text(filtered.length)} matching ${filtered.length===1?"project":"projects"} from ${text(projects.length)} exported${total>projects.length?` of ${text(total)} tracked (5,000-project limit)`:""}. Filters apply to project rankings, drilldowns, forecast scores and filtered charts.`;
    const forecasts=(data.project_forecasts||[]).filter(r=>ids.has(r.id)&&r.horizon_days===7).map(r=>({...r,name:byId.get(r.id)?.name,predicted_gain:numeric(r.predicted_stars_p50)?r.predicted_stars_p50-r.baseline_stars:null}));
    renderBrief(filtered,forecasts,gain,days); renderProvenance();
    overview.replaceChildren(node("h2","What changed?"));
    const movers=sortBy(filtered.filter(p=>numeric(p[gain])),gain).slice(0,5);
    overview.append(node("h3",`Biggest movers · ${days} days`)); table(overview,movers,[["name","Project"],["source","Source"],[gain,"Star gain"],["as_of","As of"]]);
    const momentum=sortBy(filtered.filter(p=>numeric(p.momentum_change)),"momentum_change").slice(0,5);
    overview.append(node("h3","Momentum changes"));
    if(momentum.length) table(overview,momentum,[["name","Project"],["momentum","Current"],["previous_momentum","Previous"],["momentum_change","Change"],["previous_momentum_date","Compared with"]]);
    else overview.append(node("p","No previous dated export is available yet. Momentum comparisons begin after two successful exports on different observation dates."));
    const priorDate=data.comparison_date || (data.snapshot_calendar||[]).at(-2)?.day;
    overview.append(node("h3",priorDate?`Discovered after ${priorDate}`:"Latest discoveries"));
    const newRows=[...filtered].filter(p=>p.origin==="discovered"&&(!priorDate||p.discovered_on>priorDate)).sort((a,b)=>String(b.discovered_on).localeCompare(String(a.discovered_on))).slice(0,5);
    table(overview,newRows,[["name","Project"],["source","Source"],["discovered_on","Found on"]]);
    overview.append(node("p",`Collection gaps: ${(fresh.missing_snapshot_dates||[]).length} missing dates within the observed range. Growth windows use the warehouse's nearest observation on or before each boundary; daily charts require adjacent calendar dates.`,"notice"));
    renderPanel("popular",sortBy(filtered.filter(p=>["github","gitlab"].includes(p.source)),"stars"));
    renderPanel("downloads",sortBy(filtered.filter(p=>numeric(p.downloads)),"downloads"));
    renderPanel("growth",sortBy(filtered.filter(p=>numeric(p[gain])),gain));
    renderPanel("momentum_detail",sortBy(filtered.filter(p=>p.signals_measured>=2),"momentum"));
    renderPanel("stale",sortBy(filtered.filter(p=>p.stars>5000 && p.days_since_update>180 && !p.archived),"days_since_update"));
    renderPanel("discussion",sortBy(filtered.filter(p=>p.posts>0),"attention"));
    renderPanel("discovered",[...filtered].filter(p=>p.origin==="discovered").sort((a,b)=>String(b.discovered_on).localeCompare(String(a.discovered_on))));
    renderPanel("forecasts",sortBy(forecasts,"predicted_gain"));
    renderForecastCredibility(forecasts);
    const coverage=section("filtered-coverage","Filtered source and language coverage","Counts and percentages within the filtered exported catalogue. Warehouse field-completeness counts remain in the Sources and field coverage table.");
    bars(coverage,aggregate(filtered,"source"),"Source mix"); bars(coverage,aggregate(filtered,"language"),"Language mix");
    const coverageRows=aggregate(filtered,"source").map(r=>{
      const matching=filtered.filter(p=>p.source===r.name);
      const pct=predicate=>100*matching.filter(predicate).length/r.count;
      return {...r,percent:100*r.count/filtered.length,stars:pct(p=>p.stars>0),downloads:pct(p=>numeric(p.downloads)),language:pct(p=>Boolean(p.language)),created:pct(p=>p.has_created_at)};
    });
    table(coverage,coverageRows,[["name","Source"],["count","Projects"],["percent","Share %"],["stars","Positive stars %"],["downloads","Downloads %"],["language","Language %"],["created","Creation date %"]],false);
    const scoped=Boolean(filters.search.trim()||filters.source||filters.language||filters.history);
    const historyNote=scoped ? "Filtered history covers up to 60 growth leaders across 90 days." : "Warehouse-wide history covers the eight most represented languages across 90 days.";
    const histSection=section("history","Daily star gains by language",historyNote+" Daily gains compare the same project on adjacent calendar dates.");
    const groups=new Map(), previous=new Map();
    for(const r of data.project_history||[]) {
      if(!ids.has(r.id)) continue; const prev=previous.get(r.id); previous.set(r.id,r);
      if(!prev || Date.parse(r.day)-Date.parse(prev.day)!==86400000 || !numeric(r.stars) || !numeric(prev.stars)) continue;
      const lang=byId.get(r.id)?.language||"Unknown", key=`${r.day}|${lang}`, value=groups.get(key)||{day:r.day,language:lang,stars_gained:0,compared_repositories:0};
      value.stars_gained+=r.stars-prev.stars;value.compared_repositories++;groups.set(key,value);
    }
    const daily=scoped ? [...groups.values()].sort((a,b)=>a.day.localeCompare(b.day)||a.language.localeCompare(b.language)) : (data.history||[]);
    const colors=["#b2a2ff","#88e8c2","#ffd48c","#fa9fb7","#8abaff","#e6b1ff","#b8de80","#f9b58c"];
    const langs=aggregate(daily,"language").slice(0,8).map(r=>r.name);
    plot(histSection,langs.map((lang,i)=>({name:lang,color:colors[i],points:daily.filter(r=>r.language===lang).map(r=>({day:r.day,value:r.stars_gained}))})),"Daily star gains by language; gaps remain unconnected");
    table(histSection,daily,panels.find(p=>p[0]==="history")[3],false);
    renderScores(ids);
    const selected=picker.value; picker.replaceChildren();
    for(const p of sortBy(filtered,gain)) option(picker,p.id,`${p.name} · ${p.source}`);
    if(ids.has(selected)) picker.value=selected;
    else if(requestedProject&&ids.has(requestedProject)) picker.value=requestedProject;
    requestedProject=null;
    renderComparison();
    if(filtered.length) {showProject(picker.value);syncUrl(picker.value);} else drillBody.replaceChildren(node("p","No project matches the current filters."));
  }
  function renderScores(ids) {
    const target=section("forecast-performance","Forecast performance","Stored predictions vs exact target-day observations, last 90 forecast days, up to 12,000 rows. Matched cohort only; overlapping forecasts are not independent samples. This is historical monitoring, not a controlled backtest. Baseline predicts no change; lower MAE is better. P10–P90 nominal coverage is 80%.");
    const groups=new Map();
    for(const r of data.forecast_outcomes||[]) {
      if(!ids.has(r.id)) continue;
      const key=`${r.horizon_days}|${r.model_version}`, g=groups.get(key)||{horizon_days:r.horizon_days,model:r.model_version,n:0,pending:0,missing:0,suppressed:0,invalid:0,err:0,base:0,bands:0,inside:0}; groups.set(key,g);
      if(r.suppressed_reason) g.suppressed++;
      else if(!r.observed_through||r.target_date>r.observed_through) g.pending++;
      else if(!numeric(r.actual_stars)) g.missing++;
      else if(!numeric(r.predicted_stars_p50)||!numeric(r.baseline_stars)) g.invalid++;
      else {g.n++;g.err+=Math.abs(r.actual_stars-r.predicted_stars_p50);g.base+=Math.abs(r.actual_stars-r.baseline_stars);
        if(numeric(r.predicted_stars_p10)&&numeric(r.predicted_stars_p90)&&r.predicted_stars_p10<=r.predicted_stars_p90) {g.bands++;if(r.actual_stars>=r.predicted_stars_p10&&r.actual_stars<=r.predicted_stars_p90) g.inside++;}}
    }
    const rows=[...groups.values()].map(g=>({...g,mae:g.n?g.err/g.n:null,baseline_mae:g.n?g.base/g.n:null,improvement:g.base?100*(1-g.err/g.base):null,coverage:g.bands?100*g.inside/g.bands:null}));
    table(target,rows,[["horizon_days","Horizon"],["model","Model"],["n","Scored"],["mae","MAE stars"],["baseline_mae","No-change MAE"],["improvement","Improvement %"],["coverage","Interval coverage %"],["bands","Intervals scored"],["pending","Pending"],["missing","Missing outcomes"],["suppressed","Suppressed"],["invalid","Invalid predictions"]],false);
    bars(target,rows.filter(r=>r.n).flatMap(r=>[{name:`${r.horizon_days}d model MAE · ${r.model}`,count:r.mae},{name:`${r.horizon_days}d no-change MAE · ${r.model}`,count:r.baseline_mae}]),"Model error vs baseline (lower is better)","stars");
  }
  let timer;
  search.addEventListener("input",()=>{clearTimeout(timer);timer=setTimeout(update,150);});
  for(const control of [source,language,history,windowSelect]) control.addEventListener("change",update);
  reset.addEventListener("click",()=>{search.value="";source.value="";language.value="";history.value="0";windowSelect.value="7";update();});
  document.getElementById("dashboard-noscript").hidden=true;
  update();
})();
