import {useEffect,useState} from 'react';
import {alertSymbol,CONDITION_LABELS,refreshAlerts,type AlertEvent} from '../api/priceAlerts';

const POLL_MS=3000;

function chime(){
  try{
    const AudioContext=window.AudioContext??(window as unknown as {webkitAudioContext?:typeof window.AudioContext}).webkitAudioContext;
    if(!AudioContext)return;
    const context=new AudioContext();
    [880,1320].forEach((frequency,index)=>{
      const oscillator=context.createOscillator(),gain=context.createGain();
      const start=context.currentTime+index*0.18;
      oscillator.frequency.value=frequency;
      gain.gain.setValueAtTime(0.0001,start);
      gain.gain.exponentialRampToValueAtTime(0.2,start+0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001,start+0.35);
      oscillator.connect(gain).connect(context.destination);
      oscillator.start(start);oscillator.stop(start+0.4);
    });
    setTimeout(()=>void context.close(),1200);
  }catch{/* Audio can be blocked until the page has been clicked. */}
}

export function alertTitle(event:AlertEvent){return `${alertSymbol(event.instId)} ${CONDITION_LABELS[event.condition]} ${event.level.toFixed(3)}`;}

function notify(event:AlertEvent){
  try{
    if('Notification' in window&&Notification.permission==='granted'){
      new Notification(`Alert: ${alertTitle(event)}`,{body:`${event.message?`${event.message}\n`:''}Price ${event.price.toFixed(3)}`,tag:`price-alert-${event.id}`});
    }
  }catch{/* Unsupported. */}
}

/** Polls the alert log for the whole app and shows triggers as popups, a sound and a desktop notification. */
export default function AlertNotifier(){
  const [popups,setPopups]=useState<AlertEvent[]>([]);
  useEffect(()=>{
    let timer:ReturnType<typeof setTimeout>|undefined,disposed=false;
    async function poll(){
      const fresh=await refreshAlerts();
      if(disposed)return;
      if(fresh.length){
        chime();
        fresh.forEach(notify);
        setPopups(previous=>[...previous,...fresh].slice(-5));
      }
      timer=setTimeout(poll,POLL_MS);
    }
    void poll();
    return()=>{disposed=true;if(timer)clearTimeout(timer);};
  },[]);
  if(!popups.length)return null;
  return <div className="alert-popups" role="region" aria-label="Triggered price alerts" aria-live="assertive">
    {popups.map(event=><div key={event.id} className="alert-popup" role="alert">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 17V11a6 6 0 1 1 12 0v6l1.5 2h-15zM10 21h4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"/></svg>
      <div>
        <b>Alert on {alertTitle(event)}</b>
        {event.message&&<p>{event.message}</p>}
        <small>Price {event.price.toFixed(3)} · {new Date(event.time*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'})}</small>
      </div>
      <button type="button" aria-label="Dismiss alert" title="Dismiss" onClick={()=>setPopups(previous=>previous.filter(item=>item.id!==event.id))}>×</button>
    </div>)}
    {popups.length>1&&<button type="button" className="alert-popups-clear" onClick={()=>setPopups([])}>Dismiss all</button>}
  </div>;
}
