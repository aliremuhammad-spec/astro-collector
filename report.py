"""Daily report: one self-contained HTML file (reports/report-YYYY-MM-DD.html, plus
reports/latest.html) and progress.json for the monitoring agent.  Read-only on the DB."""
import datetime as dt
import json
import os

import config
import db
import score
import youtube

PLAT_AR = {"youtube": "يوتيوب", "telegram": "تيليجرام"}


def _notes(r):
    """Short Arabic observations generated from the row's own fields."""
    n = []
    subs = r["subs"]
    if r["emails"]:
        n.append("يوجد إيميل تواصل")
    elif r["links"]:
        n.append("لا إيميل لكن توجد روابط تواصل")
    else:
        n.append("لا توجد وسيلة تواصل ظاهرة")
    sz = score.size_class(subs)
    n.append({"unknown": "الحجم غير معروف", "nano": "قناة صغيرة جداً (<1K)", "small": "قناة صغيرة (1K–10K)",
              "mid": "قناة متوسطة (10K–100K)", "large": "قناة كبيرة (100K+)"}[sz])
    if r["platform"] == "youtube":
        if r["last_active"]:
            n.append("نشطة (آخر 90 يوم)" if score.is_active(r["last_active"]) else "غير نشطة منذ أكثر من 90 يوم")
    if (r["relevance"] or 0) >= 30:
        n.append("محتوى فلكي واضح")
    elif (r["relevance"] or 0) < 10:
        n.append("صلة ضعيفة بالفلك - راجعها يدوياً")
    if r["lang"]:
        n.append({"ar": "عربية", "en": "إنجليزية"}.get(r["lang"], r["lang"]))
    return n


def _row(r):
    d = dict(r)
    return {
        "id": d["id"], "p": d["platform"], "h": d["handle"] or "", "u": d["url"] or "",
        "t": (d["title"] or "").replace("\n", " ")[:120], "s": d["subs"], "c": d["country"] or "",
        "l": d["lang"] or "", "a": d["last_active"] or "", "e": [x for x in (d["emails"] or "").split(";") if x],
        "k": [x for x in (d["links"] or "").split(" | ") if x][:6], "rel": round(d["relevance"] or 0),
        "sc": round(d["score"] or 0), "fs": (d["first_seen"] or "")[:10], "v": d["uploads"] or 0,
        "src": d["sources"] or "", "sz": score.size_class(d["subs"]), "n": _notes(d),
    }


def _budgets(con):
    day, month = youtube.pt_day(), youtube.pt_day()[:7]
    spec = [
        ("yt_search", "بحث يوتيوب اليوم", f"yt_search:{day}", config.YT_SEARCH_PER_DAY),
        ("yt_units", "وحدات يوتيوب اليوم", f"yt_units:{day}", config.YT_UNITS_PER_DAY),
        ("bd_day", "Bright Data اليوم", f"bd:{day}", config.BD_PER_DAY),
        ("bd_month", "Bright Data هذا الشهر", f"bd:{month}", config.BD_PER_MONTH),
        ("sp_day", "Serper اليوم", f"serper:{day}", config.SERPER_PER_DAY),
        ("sp_total", "Serper الإجمالي", "serper:total", config.SERPER_TOTAL),
    ]
    return [{"id": i, "label": lbl, "used": db.used(con, k), "limit": lim} for i, lbl, k, lim in spec]


def collect(con):
    now = dt.datetime.now(dt.timezone.utc)
    today = now.strftime("%Y-%m-%d")
    rows = [_row(r) for r in con.execute(
        "SELECT * FROM channels WHERE kind!='bot' ORDER BY score DESC, subs DESC")]
    bots = con.execute("SELECT COUNT(*) FROM channels WHERE kind='bot'").fetchone()[0]
    daily = {}
    for r in rows:
        if r["fs"]:
            daily.setdefault(r["fs"], {"youtube": 0, "telegram": 0})[r["p"]] += 1
    days = sorted(daily)[-30:]
    series = [{"d": d, **daily[d]} for d in days]
    per = {}
    for plat in ("youtube", "telegram"):
        pr = [r for r in rows if r["p"] == plat]
        per[plat] = {
            "total": len(pr), "relevant": sum(r["rel"] >= 10 for r in pr),
            "with_email": sum(bool(r["e"]) for r in pr), "with_links": sum(bool(r["k"]) for r in pr),
            "new_today": sum(r["fs"] == today for r in pr),
            "active90": sum(bool(r["a"]) and score.is_active(r["a"]) for r in pr),
        }
    q = {}
    for src, st, c in con.execute("SELECT source,status,COUNT(*) FROM queries GROUP BY source,status"):
        q.setdefault(src, {})[st] = c
    # the run that is building this report is not finished yet: leave it out
    runs = [dict(x) for x in con.execute(
        "SELECT id,started,finished,mode,stats FROM runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 8")]
    run_view = []
    for x in runs:
        try:
            st = json.loads(x["stats"] or "{}")
        except ValueError:
            st = {}
        errs = [k for k, v in st.items() if isinstance(v, dict) and "error" in v]
        run_view.append({"id": x["id"], "started": x["started"], "finished": x["finished"], "mode": x["mode"],
                         "ok": bool(x["finished"]) and not errs, "errors": errs})
    return {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "today": today, "rows": rows, "bots": bots,
            "series": series, "per": per, "budgets": _budgets(con), "queue": q, "runs": run_view}


def progress(data):
    """Compact JSON for the monitoring agent (no emails, only counts and top-10 names)."""
    rows = data["rows"]
    new_today = [r for r in rows if r["fs"] == data["today"]]
    top_new = sorted(new_today, key=lambda r: -r["sc"])[:10]
    alerts = []
    if data["runs"] and not data["runs"][0]["ok"]:
        alerts.append("آخر تشغيل فشل أو لم ينتهِ: " + ",".join(data["runs"][0]["errors"] or ["unfinished"]))
    if not new_today:
        alerts.append("لا توجد قنوات جديدة اليوم")
    for b in data["budgets"]:
        if b["limit"] and b["used"] >= 0.9 * b["limit"] and b["id"].endswith(("month", "total")):
            alerts.append(f"ميزانية {b['label']} قاربت على النفاد ({b['used']}/{b['limit']})")
    return {
        "generated": data["generated"], "date": data["today"], "totals": data["per"],
        "total_channels": len(rows), "new_today": len(new_today), "bots_ignored": data["bots"],
        "last_7_days": data["series"][-7:], "budgets": data["budgets"], "queue": data["queue"],
        "last_runs": data["runs"][:3], "alerts": alerts,
        "top_new_today": [{"id": r["id"], "title": r["t"], "platform": r["p"], "subs": r["s"], "score": r["sc"],
                           "has_email": bool(r["e"]), "url": r["u"]} for r in top_new],
    }


def build(con, data_dir):
    data = collect(con)
    out = os.path.join(data_dir, "reports")
    os.makedirs(out, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", " ").replace("\u2029", " ")
    html = TEMPLATE.replace("/*__DATA__*/null", payload)
    for name in (f"report-{data['today']}.html", "latest.html"):
        with open(os.path.join(out, name), "w", encoding="utf-8") as f:
            f.write(html)
    prog = progress(data)
    with open(os.path.join(data_dir, "progress.json"), "w", encoding="utf-8") as f:
        json.dump(prog, f, ensure_ascii=False, indent=1)
    return {"report": f"reports/report-{data['today']}.html", "rows": len(data["rows"]),
            "new_today": prog["new_today"]}


TEMPLATE = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>تقرير قنوات الفلك اليومي</title>
<style>
:root{--bg:#f6f5fb;--card:#fff;--ink:#1d1b32;--ink2:#5b5878;--line:#e6e4f2;--acc:#4f46e5;--yt:#4f46e5;--tg:#0d9488;
--good:#15803d;--warn:#b45309;--bad:#b91c1c;--track:#ecebf6;--shadow:0 1px 2px rgba(29,27,50,.06),0 4px 14px rgba(29,27,50,.05)}
@media(prefers-color-scheme:dark){:root{--bg:#14131f;--card:#1d1c2b;--ink:#ecebf7;--ink2:#a5a2c4;--line:#2d2b42;--acc:#818cf8;
--yt:#818cf8;--tg:#10a596;--good:#4ade80;--warn:#fbbf24;--bad:#f87171;--track:#2a2840;--shadow:none}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 system-ui,"Segoe UI",Tahoma,sans-serif}
.wrap{max-width:1200px;margin:0 auto;padding:24px 16px 60px}
h1{font-size:24px;margin:0}h2{font-size:17px;margin:0 0 12px}.sub{color:var(--ink2);font-size:13px;margin-top:4px}
.grid{display:grid;gap:14px}.kpis{grid-template-columns:repeat(auto-fit,minmax(170px,1fr));margin:20px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;box-shadow:var(--shadow)}
.kpi .v{font-size:30px;font-weight:700;font-variant-numeric:tabular-nums}.kpi .l{color:var(--ink2);font-size:13px}.kpi .d{font-size:12px;color:var(--ink2);margin-top:2px}
.two{grid-template-columns:repeat(auto-fit,minmax(340px,1fr));margin-bottom:14px}
.bar{height:8px;background:var(--track);border-radius:4px;overflow:hidden;margin:4px 0 12px}.bar>i{display:block;height:100%;background:var(--acc);border-radius:4px}
.bar.hot>i{background:var(--warn)}.brow{display:flex;justify-content:space-between;font-size:13px}
.legend{display:flex;gap:14px;font-size:13px;color:var(--ink2);margin-bottom:6px}.legend b{display:inline-block;width:10px;height:10px;border-radius:3px;margin-inline-end:5px}
#chart{width:100%;height:190px;display:block}
.tip{position:fixed;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:12px;box-shadow:0 4px 14px rgba(0,0,0,.18);display:none;z-index:9}
.runs{display:flex;flex-direction:column;gap:6px;font-size:13px}.runs span.ok{color:var(--good)}.runs span.no{color:var(--bad)}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin:6px 0 12px}
input,select,button{font:inherit;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:8px;padding:7px 10px}
button{cursor:pointer}button:hover{border-color:var(--acc)}
.tw{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:13px}
th{position:sticky;top:0;background:var(--card);text-align:start;color:var(--ink2);font-weight:600;padding:8px;border-bottom:1px solid var(--line);cursor:pointer;white-space:nowrap}
td:nth-last-child(-n+2){white-space:nowrap}td{padding:8px;border-bottom:1px solid var(--line);vertical-align:top}tr:hover td{background:var(--track)}
.pill{display:inline-block;padding:1px 8px;border-radius:99px;font-size:11px;border:1px solid var(--line);margin:1px;color:var(--ink2)}
.pf{display:inline-flex;align-items:center;gap:5px}.dot{width:9px;height:9px;border-radius:50%;display:inline-block}
.sc{display:inline-block;width:46px;height:6px;background:var(--track);border-radius:3px;vertical-align:middle;margin-inline-end:6px}.sc i{display:block;height:100%;background:var(--acc);border-radius:3px}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}.mono{direction:ltr;unicode-bidi:plaintext;font-family:ui-monospace,Menlo,monospace;font-size:12px}
.alert{border-inline-start:4px solid var(--warn);padding:8px 12px;margin:8px 0;background:var(--card);border-radius:8px;font-size:13px}
.pager{display:flex;gap:8px;align-items:center;justify-content:center;margin-top:12px;color:var(--ink2)}
.note{font-size:12px;color:var(--ink2)}
</style></head><body><div class="wrap">
<h1>تقرير قنوات الفلك اليومي</h1>
<div class="sub" id="gen"></div>
<div id="alerts"></div>
<div class="grid kpis" id="kpis"></div>
<div class="grid two">
 <div class="card"><h2>قنوات جديدة يومياً (آخر 30 يوماً)</h2>
  <div class="legend"><span><b style="background:var(--yt)"></b>يوتيوب</span><span><b style="background:var(--tg)"></b>تيليجرام</span></div>
  <svg id="chart" role="img" aria-label="قنوات جديدة يومياً"></svg></div>
 <div class="card"><h2>استهلاك الميزانيات</h2><div id="budgets"></div></div>
</div>
<div class="grid two">
 <div class="card"><h2>آخر عمليات التشغيل</h2><div class="runs" id="runs"></div></div>
 <div class="card"><h2>طابور الاستعلامات</h2><div id="queue" class="runs"></div></div>
</div>
<div class="card"><h2>القنوات</h2>
 <div class="filters">
  <input id="q" placeholder="بحث بالاسم أو المعرّف…" aria-label="بحث">
  <select id="fp"><option value="">كل المنصات</option><option value="youtube">يوتيوب</option><option value="telegram">تيليجرام</option></select>
  <select id="fl"><option value="">كل اللغات</option><option value="ar">عربي</option><option value="en">إنجليزي</option></select>
  <select id="fs"><option value="">كل الأحجام</option><option value="nano">صغيرة جداً</option><option value="small">صغيرة</option><option value="mid">متوسطة</option><option value="large">كبيرة</option><option value="unknown">غير معروف</option></select>
  <select id="fe"><option value="">كل القنوات</option><option value="1">لها إيميل فقط</option><option value="2">لها وسيلة تواصل</option><option value="3">جديدة اليوم</option></select>
  <button id="csv">تنزيل المعروض CSV</button>
 </div>
 <div class="tw"><table><thead><tr id="thead"></tr></thead><tbody id="tb"></tbody></table></div>
 <div class="pager"><button id="pp">السابق</button><span id="pi"></span><button id="pn">التالي</button></div>
 <p class="note">الإيميلات بيانات شخصية: أبقِ هذا الملف خاصاً، وتذكّر قاعدة حذف بيانات يوتيوب بعد 30 يوماً من آخر تحديث.</p>
</div>
<div class="tip" id="tip"></div>
</div>
<script>
const D=/*__DATA__*/null;
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=n=>n==null?"—":Number(n).toLocaleString("en-US");
const safeUrl=u=>/^https?:\/\//i.test(u)?u:"#";
$("#gen").innerHTML="آخر تحديث: <span class='mono'>"+esc(D.generated.replace("T"," ").replace("Z"," UTC"))+"</span> — إجمالي "+fmt(D.rows.length)+" قناة (تم تجاهل "+fmt(D.bots)+" بوت)";
// alerts
(function(){const a=[];if(D.runs[0]&&!D.runs[0].ok)a.push("آخر تشغيل لم ينجح: "+(D.runs[0].errors.join(", ")||"لم ينتهِ"));
if(!D.rows.some(r=>r.fs===D.today))a.push("لا توجد قنوات جديدة اليوم بعد.");
$("#alerts").innerHTML=a.map(t=>'<div class="alert">⚠ '+esc(t)+'</div>').join("")})();
// kpis
(function(){const y=D.per.youtube,t=D.per.telegram,all=D.rows;
const k=[["إجمالي القنوات",all.length,"جديد اليوم: "+fmt(y.new_today+t.new_today)],
["يوتيوب",y.total,"ذات صلة: "+fmt(y.relevant)],["تيليجرام",t.total,"ذات صلة: "+fmt(t.relevant)],
["لها إيميل",y.with_email+t.with_email,"يوتيوب "+fmt(y.with_email)+" · تيليجرام "+fmt(t.with_email)],
["لها وسيلة تواصل",all.filter(r=>r.e.length||r.k.length).length,"إيميل أو روابط"],
["نشطة (90 يوماً)",y.active90,"يوتيوب فقط"]];
$("#kpis").innerHTML=k.map(x=>'<div class="card kpi"><div class="l">'+x[0]+'</div><div class="v">'+fmt(x[1])+'</div><div class="d">'+x[2]+'</div></div>').join("")})();
// budgets
$("#budgets").innerHTML=D.budgets.map(b=>{const p=b.limit?Math.min(100,Math.round(100*b.used/b.limit)):0;
return '<div class="brow"><span>'+esc(b.label)+'</span><span>'+fmt(b.used)+' / '+fmt(b.limit)+' ('+p+'%)</span></div><div class="bar'+(p>=90?' hot':'')+'"><i style="width:'+p+'%"></i></div>'}).join("");
$("#runs").innerHTML=D.runs.length?D.runs.map(r=>'<div><span class="'+(r.ok?'ok':'no')+'">'+(r.ok?"✓ نجح":"✕ فشل/لم ينتهِ")+'</span> · #'+r.id+' · '+esc(r.mode)+' · <span class="mono">'+esc((r.started||"").replace("T"," ").replace("Z",""))+'</span>'+(r.errors.length?' · '+esc(r.errors.join(",")):"")+'</div>').join(""):"لا توجد عمليات";
const names={yt:"يوتيوب",dork:"Serper (site:)",dork_bd:"Bright Data"};
$("#queue").innerHTML=Object.keys(D.queue).map(s=>'<div><b>'+esc(names[s]||s)+'</b>: '+Object.entries(D.queue[s]).map(([k,v])=>esc(k)+' '+fmt(v)).join(" · ")+'</div>').join("")||"—";
// chart: stacked bars, per-day
(function(){const svg=$("#chart"),S=D.series,W=600,H=190,pl=30,pb=22,pt=8;svg.setAttribute("viewBox","0 0 "+W+" "+H);
if(!S.length){svg.innerHTML='<text x="300" y="95" text-anchor="middle" fill="currentColor" font-size="13">لا توجد بيانات بعد</text>';return}
const mx=Math.max(1,...S.map(s=>s.youtube+s.telegram)),bw=Math.min(28,(W-pl)/S.length-4),step=(W-pl)/S.length,ph=H-pb-pt;
let h='';[0,.5,1].forEach(f=>{const y=pt+ph*(1-f);h+='<line x1="'+pl+'" x2="'+W+'" y1="'+y+'" y2="'+y+'" stroke="var(--line)"/><text x="'+(pl-4)+'" y="'+(y+4)+'" text-anchor="end" font-size="10" fill="var(--ink2)">'+Math.round(mx*f)+'</text>'});
S.forEach((s,i)=>{const x=pl+i*step+(step-bw)/2,hy=ph*s.youtube/mx,ht=ph*s.telegram/mx;
h+='<g class="b" data-i="'+i+'"><rect x="'+(x-2)+'" y="'+pt+'" width="'+(bw+4)+'" height="'+ph+'" fill="transparent"/>';
if(s.youtube)h+='<rect x="'+x+'" y="'+(pt+ph-hy)+'" width="'+bw+'" height="'+Math.max(1,hy-(s.telegram?1:0))+'" rx="3" fill="var(--yt)"/>';
if(s.telegram)h+='<rect x="'+x+'" y="'+(pt+ph-hy-ht)+'" width="'+bw+'" height="'+Math.max(1,ht)+'" rx="3" fill="var(--tg)"/>';
h+='</g>';if(i%Math.ceil(S.length/6)===0)h+='<text x="'+(x+bw/2)+'" y="'+(H-6)+'" text-anchor="middle" font-size="10" fill="var(--ink2)">'+s.d.slice(5)+'</text>'});
svg.innerHTML=h;const tip=$("#tip");
svg.querySelectorAll(".b").forEach(g=>{g.addEventListener("mousemove",e=>{const s=S[+g.dataset.i];tip.style.display="block";tip.style.left=(e.clientX+12)+"px";tip.style.top=(e.clientY+12)+"px";
tip.innerHTML="<b>"+esc(s.d)+"</b><br>يوتيوب: "+s.youtube+"<br>تيليجرام: "+s.telegram});g.addEventListener("mouseleave",()=>tip.style.display="none")})})();
// table
const cols=[["t","القناة"],["p","المنصة"],["s","المشتركون"],["sc","التقييم"],["rel","الصلة"],["e","التواصل"],["n","ملاحظات"],["a","آخر نشاط"],["fs","أضيفت"]];
$("#thead").innerHTML=cols.map(c=>'<th data-k="'+c[0]+'">'+c[1]+'</th>').join("");
let sortK="sc",sortD=-1,page=0;const PS=50;
const val=(r,k)=>k==="e"?r.e.length*10+r.k.length:k==="n"?r.n.length:r[k];
function filtered(){const q=$("#q").value.trim().toLowerCase(),fp=$("#fp").value,fl=$("#fl").value,fs=$("#fs").value,fe=$("#fe").value;
return D.rows.filter(r=>(!q||(r.t+" "+r.h+" "+r.id).toLowerCase().includes(q))&&(!fp||r.p===fp)&&(!fl||r.l===fl)&&(!fs||r.sz===fs)&&
(!fe||(fe==="1"&&r.e.length)||(fe==="2"&&(r.e.length||r.k.length))||(fe==="3"&&r.fs===D.today)))
.sort((a,b)=>{const x=val(a,sortK),y=val(b,sortK);return (x==null?-1:y==null?1:x>y?1:x<y?-1:0)*sortD})}
function render(){const L=filtered(),pages=Math.max(1,Math.ceil(L.length/PS));page=Math.min(page,pages-1);
$("#tb").innerHTML=L.slice(page*PS,(page+1)*PS).map(r=>{
const em=r.e.map(e=>'<div class="mono"><a href="mailto:'+esc(e)+'">'+esc(e)+'</a> <button data-c="'+esc(e)+'" title="نسخ">⧉</button></div>').join("");
const lk=r.k.map(u=>'<div class="mono"><a href="'+esc(safeUrl(u))+'" rel="noopener noreferrer" target="_blank">'+esc(u.replace(/^https?:\/\/(www\.)?/,"").slice(0,34))+'</a></div>').join("");
return '<tr><td><a href="'+esc(safeUrl(r.u))+'" rel="noopener noreferrer" target="_blank"><b>'+esc(r.t||r.h||r.id)+'</b></a><div class="mono">@'+esc(r.h.replace(/^@/,""))+'</div></td>'+
'<td><span class="pf"><span class="dot" style="background:var(--'+(r.p==="youtube"?"yt":"tg")+')"></span>'+(r.p==="youtube"?"يوتيوب":"تيليجرام")+'</span></td>'+
'<td>'+fmt(r.s)+'</td><td><span class="sc"><i style="width:'+Math.min(100,r.sc)+'%"></i></span>'+r.sc+'</td><td>'+r.rel+'</td><td>'+(em+lk||"—")+'</td>'+
'<td>'+r.n.map(n=>'<span class="pill">'+esc(n)+'</span>').join("")+'</td><td>'+esc((r.a||"").slice(0,10)||"—")+'</td><td>'+esc(r.fs)+'</td></tr>'}).join("")||'<tr><td colspan="9">لا توجد نتائج</td></tr>';
$("#pi").textContent=(page+1)+" / "+pages+" · "+fmt(L.length)+" قناة";return L}
$("#thead").addEventListener("click",e=>{const k=e.target.dataset.k;if(!k)return;sortD=sortK===k?-sortD:-1;sortK=k;render()});
["q","fp","fl","fs","fe"].forEach(i=>$("#"+i).addEventListener("input",()=>{page=0;render()}));
$("#pp").onclick=()=>{page=Math.max(0,page-1);render()};$("#pn").onclick=()=>{page++;render()};
$("#tb").addEventListener("click",e=>{const c=e.target.dataset.c;if(c&&navigator.clipboard)navigator.clipboard.writeText(c)});
$("#csv").onclick=()=>{const L=filtered();const q=v=>'"'+String(v==null?"":v).replace(/"/g,'""').replace(/^([=+\-@])/,"'$1")+'"';
const out=["platform,title,handle,url,subs,score,relevance,emails,links,notes,last_active,first_seen"].concat(L.map(r=>[r.p,r.t,r.h,r.u,r.s,r.sc,r.rel,r.e.join(";"),r.k.join(" | "),r.n.join("، "),r.a,r.fs].map(q).join(",")));
const a=document.createElement("a");a.href=URL.createObjectURL(new Blob(["\ufeff"+out.join("\n")],{type:"text/csv"}));a.download="channels-filtered.csv";a.click()};
render();
</script></body></html>
"""
