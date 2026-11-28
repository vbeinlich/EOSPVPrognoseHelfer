"""Private continuous metrics inside the existing dashboard, no remote assets."""

import base64
import hashlib


def render(report):
    """Extend the existing renderer without changing its pinned legacy zipapp."""
    from . import dashboard_view

    html = dashboard_view.render(report)
    original = '<script>'+dashboard_view.SCRIPT+'</script>'
    if original not in html:
        raise ValueError('unexpected_legacy_dashboard_script_contract')
    script = dashboard_view.SCRIPT+SCRIPT
    before = base64.b64encode(hashlib.sha256(dashboard_view.SCRIPT.encode()).digest()).decode()
    after = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return (html.replace('<div class="workspace">', PANEL+'<div class="workspace">')
            .replace(original, '<script>'+script+'</script>')
            .replace("'sha256-"+before+"'", "'sha256-"+after+"'"))

PANEL = '''<section class="panel" id="continuous-shadow" style="min-width:0;overflow-wrap:anywhere"><h2>Kontinuierliche Shadow-Simulation · vorläufig</h2>
<p id="cs-status"></p><p id="cs-errors"></p><p id="cs-go"></p>
<label>Zeitraum <select id="cs-range"><option value="today">Heute</option><option value="yesterday">Gestern</option>
<option value="7d">Letzte sieben Tage</option><option value="30d">Letzte 30 Tage</option><option value="all">Seit Beginn</option></select></label>
<div class="table-wrap"><table><thead><tr><th>Szenario</th><th>Bezugskosten € · belegte Intervalle</th><th>Netto-Energieteilkosten € · belegte Intervalle</th><th>Mit Fixkosten €</th><th>Energieersparnis gegenüber A · gemeinsame Intervalle</th></tr></thead><tbody id="cs-costs"></tbody></table></div>
<p id="cs-summary"></p><h3>Kumulierte Energiekosten</h3><p>A blau · B grün · C orange</p><svg id="cs-chart" width="100%" height="180" viewBox="0 0 900 180" role="img" aria-label="Kumulierte Kosten: A blau, B grün, C orange"></svg>
<h3>Realer / virtueller SoC</h3><svg id="cs-soc" width="100%" height="180" viewBox="0 0 900 180" role="img" aria-label="Batterie SoC real blau, virtuell orange"></svg>
<p id="cs-flow"></p><p>Gemessene Flüsse werden tariflich bewertet. C ist eine hypothetische Simulation; keine realisierte Ersparnis.
Fehlende Messgrenzen oder Modellnachweise bleiben NOT_COMPARABLE.</p></section>'''

SCRIPT = r'''
if(data.continuous_shadow){
 const c=data.continuous_shadow, fmt=v=>typeof v==='number'&&Number.isFinite(v)?v.toLocaleString('de-DE',{maximumFractionDigits:3}):'—';
 const put=(id,t)=>document.getElementById(id).textContent=t;
 function freshness(){const age=Date.now()-Date.parse(c.heartbeat),stale=!Number.isFinite(age)||age>90000||age<0;
 put('cs-status',(stale?'STALE · Aufzeichnung veraltet':c.status)+' · Laufzeit '+fmt(c.uptime_seconds/3600)+' h · letzte Optimierung '+(c.last_successful_optimization||'keine'));
 put('cs-go',(stale?'NO_GO · Kein frischer Heartbeat':c.decision.value)+' · '+c.decision.reasons.join(', '))}
 freshness();setInterval(freshness,15000);
 put('cs-errors','Fehler: '+(c.errors.join(', ')||'keine aktuellen Verarbeitungsfehler')+' · Quellen: '+(c.source_failures.map(r=>r.service+' '+r.path+' '+(r.http_status||r.reason)).join(', ')||'erreichbar')+' · Jobs '+JSON.stringify(c.jobs));
 function plot(id,lines){const svg=document.getElementById(id);svg.replaceChildren();let lo=Infinity,hi=-Infinity;
  for(const l of lines)for(const v of l.values)if(v!==null){lo=Math.min(lo,v);hi=Math.max(hi,v)}
  if(!Number.isFinite(lo))return;const width=Math.max(1,Math.max(...lines.map(l=>l.values.length))-1),stride=Math.max(1,Math.ceil(width/1000));
  for(const l of lines){let segment=[];const flush=()=>{if(!segment.length)return;const p=document.createElementNS('http://www.w3.org/2000/svg','polyline');p.setAttribute('points',segment.join(' '));p.setAttribute('fill','none');p.setAttribute('stroke',l.color);p.setAttribute('stroke-width','2');svg.append(p);segment=[]};
   l.values.forEach((v,i)=>{if(v===null){flush();return}if(i%stride===0||i===l.values.length-1)segment.push((i/width*880+10)+','+(170-(v-lo)/Math.max(.001,hi-lo)*160))});flush()}}
 function draw(){const name=document.getElementById('cs-range').value,w=c.windows[name],body=document.getElementById('cs-costs');body.replaceChildren();
  for(const k of ['A','B','C']){const tr=document.createElement('tr'),p=w.comparisons['A-'+k],saving=p?fmt(p.energy_eur)+' € / '+fmt(p.energy_percent)+' % · '+p.paired_intervals:'—';for(const v of [k,fmt(w.import_cost_eur[k])+' · '+w.import_cost_covered_intervals[k]+'/'+w.expected_intervals,fmt(w.energy_cost_eur[k])+' · '+w.cost_covered_intervals[k]+'/'+w.expected_intervals,fmt(w.cost_with_fixed_fees_eur[k]),saving]){const td=document.createElement('td');td.textContent=v;tr.append(td)}body.append(tr)}
  put('cs-summary',w.status+' · Ist-Intervalle '+w.actual_intervals+' · vergleichbare C-Intervalle '+w.paired_intervals+' · B−C (nur gemeinsame Intervalle) '+fmt(w.B_minus_C_energy_eur)+' € / '+fmt(w.saving_percent)+' % · mit Endwert '+fmt(w.B_minus_C_with_terminal_eur)+' € · Referenz-SoC MAE '+fmt(w.reference_soc_MAE_pp)+' pp · Fallbacks '+w.fallback_intervals+' · Verschleißsensitivität '+JSON.stringify(w.wear_sensitivity_eur));
  document.getElementById('cs-summary').append(' · Referenz-Netzbezug Δ '+fmt(w.reference_grid_delta_kwh)+' kWh / '+fmt(w.reference_grid_delta_percent)+' % · '+w.reference_grid_compared_intervals+' Intervalle');
  document.getElementById('cs-summary').append(' · Messdaten unvollständig/fehlerhaft '+w.measurement_incomplete_or_failed_intervals+' · Bilanzverletzungen '+w.site_balance_failed_intervals+' · '+w.measurement_issue_codes.join(', '));
  const rows=c.series.filter(r=>r.start_utc>=w.start_utc&&r.end_utc<=w.end_utc),colors=['#2684ff','#36a269','#ed8b23'];
  plot('cs-chart',['A','B','C'].map((k,j)=>{let sum=0;return{color:colors[j],values:rows.map(r=>{const v=r.energy_cost_eur[k];if(v===null)return null;sum+=v;return sum})}}));
  plot('cs-soc',[{color:colors[0],values:rows.map(r=>r.real_soc)},{color:colors[2],values:rows.map(r=>r.virtual_soc)}]);
  const sum=k=>rows.some(r=>r[k]===null)?null:rows.reduce((a,r)=>a+r[k],0)/1000;
  put('cs-flow','Bezug real / virtuell '+fmt(sum('real_import_wh'))+' / '+fmt(sum('virtual_import_wh'))+' kWh · Einspeisung '+fmt(sum('real_export_wh'))+' / '+fmt(sum('virtual_export_wh'))+' kWh · C-Verluste '+fmt(sum('losses_C_wh'))+' kWh · Prognose-MAE PV/Last '+fmt(w.forecast_MAE_Wh.pv_wh)+' / '+fmt(w.forecast_MAE_Wh.load_wh)+' Wh');
 }document.getElementById('cs-range').addEventListener('change',draw);draw();
}
'''
