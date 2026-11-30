import {useEffect,useRef,useState} from 'react';
import {alertSymbol,clearAlertLog,CONDITION_LABELS,createAlert,deleteAlert,requestAlertNotifications,updateAlert,usePriceAlerts,type AlertCondition,type PriceAlert} from '../api/priceAlerts';

export type AlertRequest={price:number;key:number};
const EXPIRY:[string,number|null][]=[['Open-ended',null],['1 hour',3600],['1 day',86400],['1 week',7*86400],['1 month',30*86400]];
const STATUS_LABEL:Record<PriceAlert['status'],string>={active:'Active',paused:'Paused',triggered:'Triggered',expired:'Expired'};

function when(seconds:number){return new Date(seconds*1000).toLocaleString([], {month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit'});}
export function BellIcon(){return <svg viewBox="0 0 28 28" aria-hidden="true"><path d="M8.5 19v-6a5.5 5.5 0 1 1 11 0v6l1.5 2h-14zM12 24h4" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round"/><path d="M14 5V3.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round"/></svg>;}

/** TradingView-style alert dialog for one OKX instrument: create, edit, pause, delete and the trigger log. */
export default function AlertControl({instId,currentPrice,request}:{instId:string;currentPrice:number|null;request:AlertRequest|null}){
  const {alerts,events,error,watcherError}=usePriceAlerts();
  const mine=alerts.filter(alert=>alert.instId===instId);
  const log=events.filter(event=>event.instId===instId).slice(-10).reverse();
  const active=mine.filter(alert=>alert.status==='active').length;
  const menu=useRef<HTMLDetailsElement>(null),priceInput=useRef<HTMLInputElement>(null),requested=useRef(false);
  const [editing,setEditing]=useState<number|null>(null);
  const [condition,setCondition]=useState<AlertCondition>('crossing');
  const [price,setPrice]=useState('');
  const [trigger,setTrigger]=useState<'once'|'every'>('once');
  const [expiry,setExpiry]=useState(0);
  const [message,setMessage]=useState('');
  const [busy,setBusy]=useState(false),[formError,setFormError]=useState('');
  const [popoverPosition,setPopoverPosition]=useState<{top:number;left:number}|undefined>();
  function reset(value=currentPrice){setEditing(null);setCondition('crossing');setPrice(value?value.toFixed(3):'');setTrigger('once');setExpiry(0);setMessage('');setFormError('');}
  useEffect(()=>{
    if(!request||!menu.current)return;
    reset(request.price);requested.current=!menu.current.open;menu.current.open=true;
    requestAnimationFrame(()=>{priceInput.current?.focus();priceInput.current?.select();});
  },[request?.key]); // eslint-disable-line react-hooks/exhaustive-deps
  function edit(alert:PriceAlert){
    setEditing(alert.id);setCondition(alert.condition);setPrice(String(alert.price));setTrigger(alert.trigger);setMessage(alert.message);
    setExpiry(0);setFormError('');
  }
  async function run(action:()=>Promise<void>){
    setBusy(true);setFormError('');
    try{await action();}catch(reason){setFormError(String(reason).replace(/^Error:\s*/,''));}finally{setBusy(false);}
  }
  function submit(event:React.FormEvent){
    event.preventDefault();
    const level=Number(price);
    if(!Number.isFinite(level)||level<=0){setFormError('Enter a price above zero.');return;}
    const seconds=EXPIRY[expiry][1];
    const expires_at=seconds===null?null:Math.floor(Date.now()/1000)+seconds;
    requestAlertNotifications();
    void run(async()=>{
      if(editing!==null)await updateAlert(editing,{condition,price:level,trigger,message,...(seconds===null?{}:{expires_at}),status:'active'});
      else await createAlert({inst_id:instId,condition,price:level,trigger,message,expires_at});
      reset();
    });
  }
  return <details className="tv-menu chart-alerts" ref={menu} onToggle={event=>{const details=event.currentTarget as HTMLDetailsElement;if(details.open){if(editing===null&&!requested.current)reset();const rect=details.querySelector('summary')?.getBoundingClientRect();if(rect)setPopoverPosition({top:Math.min(rect.bottom+6,Math.max(12,window.innerHeight-260)),left:Math.max(12,Math.min(rect.left,window.innerWidth-300))});}requested.current=false;}}>
    <summary className={active?'is-active':''} title="Price alerts (Alt+A on the chart adds one at the cursor)" aria-label={`Price alerts${active?`, ${active} active`:''}`}>
      <BellIcon/>{active>0&&<span className="tv-count">{active}</span>}
    </summary>
    <div className="tv-menu-popover chart-alerts-popover" style={popoverPosition?{top:popoverPosition.top,left:popoverPosition.left}:undefined} role="group" aria-label={`Price alerts for ${alertSymbol(instId)}`}>
      <form onSubmit={submit} className="chart-alerts-form">
        <header><b>{editing!==null?'Edit alert':'Create alert'}</b><span>{alertSymbol(instId)} · OKX</span></header>
        <div className="chart-alerts-row">
          <select value={condition} onChange={event=>setCondition(event.target.value as AlertCondition)} aria-label="Condition">{Object.entries(CONDITION_LABELS).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select>
          <input ref={priceInput} type="number" inputMode="decimal" step="0.001" min="0" value={price} onChange={event=>setPrice(event.target.value)} aria-label="Alert price" required/>
        </div>
        <div className="chart-alerts-row">
          <select value={trigger} onChange={event=>setTrigger(event.target.value as 'once'|'every')} aria-label="Trigger">
            <option value="once">Only once</option><option value="every">Once per minute</option>
          </select>
          <select value={expiry} onChange={event=>setExpiry(Number(event.target.value))} aria-label="Expiration">{EXPIRY.map(([label],index)=><option key={label} value={index}>{editing!==null&&index===0?'Keep expiration':label}</option>)}</select>
        </div>
        <input type="text" maxLength={200} value={message} onChange={event=>setMessage(event.target.value)} placeholder="Message (optional)" aria-label="Alert message"/>
        {(formError||error)&&<p className="chart-alerts-error" role="alert">{formError||error}</p>}
        <div className="chart-alerts-actions">
          {editing!==null&&<button type="button" className="secondary" onClick={()=>reset()} disabled={busy}>Cancel</button>}
          <button type="submit" disabled={busy}>{busy?'Saving…':editing!==null?'Save':'Create'}</button>
        </div>
      </form>
      {watcherError&&<p className="chart-alerts-error" role="status">Price watcher: {watcherError}</p>}
      <section aria-label="Alerts">
        <h4>Alerts <small>{mine.length}</small></h4>
        {mine.length?<ul className="chart-alerts-list">{mine.map(alert=><li key={alert.id} data-status={alert.status}>
          <div><b>{CONDITION_LABELS[alert.condition]} {alert.price.toFixed(3)}</b><small>{STATUS_LABEL[alert.status]} · {alert.trigger==='once'?'Only once':'Once per minute'}{alert.expiresAt?` · until ${when(alert.expiresAt)}`:''}{alert.triggerCount?` · fired ${alert.triggerCount}×`:''}{alert.message?` · ${alert.message}`:''}</small></div>
          <span>
            {alert.status==='active'
              ?<button type="button" title="Pause" aria-label={`Pause alert ${alert.price}`} disabled={busy} onClick={()=>void run(()=>updateAlert(alert.id,{status:'paused'}))}>❚❚</button>
              :<button type="button" title={alert.status==='paused'?'Resume':'Restart'} aria-label={`Restart alert ${alert.price}`} disabled={busy} onClick={()=>{requestAlertNotifications();void run(()=>updateAlert(alert.id,{status:'active',...(alert.status==='expired'?{expires_at:null}:{})}));}}>▶</button>}
            <button type="button" title="Edit" aria-label={`Edit alert ${alert.price}`} disabled={busy} onClick={()=>edit(alert)}>✎</button>
            <button type="button" title="Delete" aria-label={`Delete alert ${alert.price}`} disabled={busy} onClick={()=>void run(async()=>{await deleteAlert(alert.id);if(editing===alert.id)reset();})}>×</button>
          </span>
        </li>)}</ul>:<p className="chart-alerts-empty">No alerts yet. Alerts keep running on the backend while this page is closed.</p>}
      </section>
      <section aria-label="Alert log">
        <h4>Log {log.length>0&&<button type="button" className="text-button" disabled={busy} onClick={()=>void run(clearAlertLog)}>Clear</button>}</h4>
        {log.length?<ul className="chart-alerts-log">{log.map(event=><li key={event.id}><span>{when(event.time)}</span><b>{CONDITION_LABELS[event.condition]} {event.level.toFixed(3)}</b><span>@ {event.price.toFixed(3)}</span></li>)}</ul>:<p className="chart-alerts-empty">Triggered alerts appear here.</p>}
      </section>
    </div>
  </details>;
}
