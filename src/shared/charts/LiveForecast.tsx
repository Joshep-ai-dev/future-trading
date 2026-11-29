import {useEffect,useRef,useState} from 'react';
import {api} from '../api/api';

/** Display-only future path from `/api/forecast/live`, prices relative to the origin candle. */
export type LiveForecast={originTime:number;originClose:number;timeframe:string;stepSeconds:number;horizonMinutes:number;trainDays:number;
  path:{time:number;close:number;lower:number;upper:number}[];predictedClose:number;upProbability:number;issuedAt:number;trainedAt:number;
  trainStart:number;trainEnd:number;trainingRows:number;skillPct:number|null;bandCoverage:number|null;note:string};
export type ForecastSettings={enabled:boolean;horizonMinutes:number;trainDays:number};
export type ForecastLine={time:number;value:number}[];

const STORAGE_KEY='silver.chart.forecast';
const DEFAULTS:ForecastSettings={enabled:false,horizonMinutes:120,trainDays:3};
const HORIZONS=[30,60,120,180,240,360,480];
const POLL_MS=20000;

function loadSettings():ForecastSettings{
  try{const saved=JSON.parse(localStorage.getItem(STORAGE_KEY)??'null');if(saved&&typeof saved==='object')return {...DEFAULTS,...saved};}catch{/* Storage can be unavailable. */}
  return DEFAULTS;
}
function saveSettings(value:ForecastSettings){try{localStorage.setItem(STORAGE_KEY,JSON.stringify(value));}catch{/* Storage can be unavailable. */}}

export function horizonLabel(minutes:number){return minutes%60?`${minutes}m`:`${minutes/60}h`;}

/** Shared forecast settings and the polled forecast for one chart. */
export function useLiveForecast(available:boolean){
  const [settings,setSettingsState]=useState(loadSettings);
  const [forecast,setForecast]=useState<LiveForecast|null>(null);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false);
  const active=available&&settings.enabled;
  useEffect(()=>{
    setForecast(null);setError('');
    if(!active)return;
    const abort=new AbortController();
    let timer:ReturnType<typeof setTimeout>|undefined,disposed=false;
    async function poll(){
      setBusy(true);
      try{
        const value=await api<LiveForecast>(`/api/forecast/live?${new URLSearchParams({horizon_minutes:String(settings.horizonMinutes),train_days:String(settings.trainDays)})}`,{signal:abort.signal});
        if(!disposed){setForecast(value);setError('');}
      }catch(reason){if(!disposed){setForecast(null);setError(String(reason).replace(/^Error:\s*/,''));}}
      finally{if(!disposed){setBusy(false);timer=setTimeout(poll,POLL_MS);}}
    }
    void poll();
    return()=>{disposed=true;abort.abort();if(timer)clearTimeout(timer);};
  },[active,settings.horizonMinutes,settings.trainDays]);
  function setSettings(next:ForecastSettings){setSettingsState(next);saveSettings(next);}
  return {settings,setSettings,forecast:active?forecast:null,error:active?error:'',busy:active&&busy,active};
}

/** Sample the forecast on the chart's own bar times, anchored at the latest (live) candle close.
 *  Each future bar shows the predicted price at its close; the shape is shifted by the move since the origin. */
export function forecastLines(forecast:LiveForecast|null,last:{time:number;close:number}|undefined,duration:number){
  if(!forecast||!last||!forecast.path.length)return null;
  const known=[{time:forecast.originTime,close:forecast.originClose,lower:forecast.originClose,upper:forecast.originClose},...forecast.path];
  const end=known[known.length-1].time;
  if(end<=last.time+duration*0.5)return null;
  const shift=last.close-forecast.originClose;
  const at=(time:number,key:'close'|'lower'|'upper')=>{
    if(time<=known[0].time)return known[0][key];
    for(let i=1;i<known.length;i++){
      if(time<=known[i].time){const a=known[i-1],b=known[i],w=(time-a.time)/(b.time-a.time);return a[key]+(b[key]-a[key])*w;}
    }
    return known[known.length-1][key];
  };
  const mid:ForecastLine=[{time:last.time,value:last.close}],lower:ForecastLine=[...mid],upper:ForecastLine=[...mid];
  for(let time=last.time+duration;time<end+duration;time+=duration){
    const close=Math.min(time+duration,end);
    mid.push({time,value:at(close,'close')+shift});
    lower.push({time,value:at(close,'lower')+shift});
    upper.push({time,value:at(close,'upper')+shift});
  }
  return {mid,lower,upper,futureBars:mid.length-1};
}

function ago(seconds:number){const value=Math.max(0,Math.round(Date.now()/1000-seconds));return value<90?`${value}s ago`:`${Math.round(value/60)}m ago`;}

export default function ForecastControl({state}:{state:ReturnType<typeof useLiveForecast>}){
  const {settings,setSettings,forecast,error,busy}=state;
  const menu=useRef<HTMLDetailsElement>(null);
  const label=`Forecast${settings.enabled?` ${horizonLabel(settings.horizonMinutes)}`:''}`;
  const change=(patch:Partial<ForecastSettings>)=>setSettings({...settings,...patch});
  const move=forecast?forecast.predictedClose-forecast.originClose:null;
  return <details className="tv-menu chart-forecast" ref={menu}>
    <summary className={settings.enabled?'is-active':''} title="Show the model's future price path" aria-label={`${label} settings`}>
      <svg viewBox="0 0 28 28" aria-hidden="true"><path d="M4 19l5-5 4 3 4-6" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/><path d="M17 11l7-4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeDasharray="2 2.5"/><path d="M17 11l7 2" fill="none" stroke="currentColor" strokeWidth="1" strokeLinecap="round" strokeDasharray="1.5 2.5" opacity=".6"/></svg>
      <span>{label}</span>{busy&&settings.enabled&&<span className="chart-forecast-dot" aria-hidden="true"/>}
    </summary>
    <div className="tv-menu-popover chart-forecast-popover" role="group" aria-label="Forecast settings">
      <label><input type="checkbox" checked={settings.enabled} onChange={event=>change({enabled:event.target.checked})}/><span>Show forecast<small>Future price path with an 80% range, updated as candles close</small></span></label>
      <div className="chart-forecast-field"><span>Forecast ahead</span><select value={settings.horizonMinutes} onChange={event=>change({horizonMinutes:Number(event.target.value)})} aria-label="Forecast horizon">{HORIZONS.map(minutes=><option key={minutes} value={minutes}>{horizonLabel(minutes)}</option>)}</select></div>
      <div className="chart-forecast-field"><span>Study data</span><select value={settings.trainDays} onChange={event=>change({trainDays:Number(event.target.value)})} aria-label="Training days">{[1,2,3,4,5,6,7].map(days=><option key={days} value={days}>{days} {days===1?'day':'days'}</option>)}</select></div>
      {settings.enabled&&<div className="chart-forecast-status" role="status" aria-live="polite">
        {error?<p className="negative">{error}</p>:!forecast?<p>Training on the last {settings.trainDays} {settings.trainDays===1?'day':'days'}…</p>:<>
          <p><b>{forecast.predictedClose.toFixed(3)}</b> in {horizonLabel(forecast.horizonMinutes)} <span className={move!>=0?'positive':'negative'}>({move!>=0?'+':''}{move!.toFixed(3)})</span></p>
          <p>Range {forecast.path.at(-1)!.lower.toFixed(3)} – {forecast.path.at(-1)!.upper.toFixed(3)} · Up chance {(forecast.upProbability*100).toFixed(0)}%</p>
          <p>{forecast.timeframe} model · {forecast.trainingRows.toLocaleString()} samples{forecast.skillPct!=null?` · ${forecast.skillPct>=0?'+':''}${forecast.skillPct.toFixed(1)}% vs no-change`:''}</p>
          <p>Retrained {ago(forecast.trainedAt)} · updated {ago(forecast.issuedAt)}</p>
          <small>{forecast.note}</small>
        </>}
      </div>}
    </div>
  </details>;
}
