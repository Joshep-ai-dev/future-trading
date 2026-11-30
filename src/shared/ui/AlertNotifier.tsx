import {useEffect,useState} from 'react';
import '../../styles/price-alerts.css';
import {alertSymbol,CONDITION_LABELS,currentAlerts,DEFAULT_NOTIFY,playAlertSound,refreshAlerts,usePriceAlerts,type AlertEvent,type AlertNotify} from '../api/priceAlerts';

const POLL_MS=3000;

export function alertTitle(event:AlertEvent){return `${alertSymbol(event.instId)} ${CONDITION_LABELS[event.condition]} ${event.level.toFixed(3)}`;}

function desktop(event:AlertEvent){
  try{
    if('Notification' in window&&Notification.permission==='granted'){
      new Notification(`Alert: ${alertTitle(event)}`,{body:`${event.message?`${event.message}\n`:''}Price ${event.price.toFixed(3)}`,tag:`price-alert-${event.id}`});
    }
  }catch{/* Unsupported. */}
}

/** Polls the alert log for the whole app and announces triggers as each alert asks: popup, sound, desktop notification. */
export default function AlertNotifier(){
  const [popups,setPopups]=useState<AlertEvent[]>([]);
  const {alerts}=usePriceAlerts();
  useEffect(()=>{
    let timer:ReturnType<typeof setTimeout>|undefined,disposed=false;
    async function poll(){
      const fresh=await refreshAlerts();
      if(disposed)return;
      if(fresh.length){
        const current=currentAlerts();
        const settings=(event:AlertEvent):AlertNotify=>current.find(alert=>alert.id===event.alertId)?.notify??DEFAULT_NOTIFY;
        const sound=fresh.map(settings).map(item=>item.sound).find(item=>item!=='none');
        if(sound)playAlertSound(sound,5);
        fresh.filter(event=>settings(event).desktop).forEach(desktop);
        const shown=fresh.filter(event=>settings(event).popup);
        if(shown.length)setPopups(previous=>[...previous,...shown].slice(-5));
      }
      timer=setTimeout(poll,POLL_MS);
    }
    void poll();
    return()=>{disposed=true;if(timer)clearTimeout(timer);};
  },[]);
  if(!popups.length)return null;
  return <div className="alert-popups" role="region" aria-label="Triggered price alerts" aria-live="assertive">
    {popups.map(event=>{
      const alert=alerts.find(item=>item.id===event.alertId);
      return <div key={event.id} className="alert-popup" role="alert">
        <span className="alert-popup-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M6 17V11a6 6 0 1 1 12 0v6l1.5 2h-15zM10 21h4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"/></svg></span>
        <div className="alert-popup-body">
          <small>Alert triggered · {new Date(event.time*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'})}</small>
          <b>{alertTitle(event)}</b>
          {event.message&&<p>{event.message}</p>}
          <span className="alert-popup-price">Last price <strong>{event.price.toFixed(3)}</strong>{alert&&alert.trigger==='once'?' · alert stopped':alert?' · keeps running':''}</span>
        </div>
        <button type="button" aria-label="Dismiss alert" title="Dismiss" onClick={()=>setPopups(previous=>previous.filter(item=>item.id!==event.id))}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"/></svg></button>
      </div>;
    })}
    {popups.length>1&&<button type="button" className="alert-popups-clear" onClick={()=>setPopups([])}>Dismiss all</button>}
  </div>;
}
