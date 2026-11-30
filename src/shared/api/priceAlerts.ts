import {useSyncExternalStore} from 'react';
import {api} from './api';

/** Backend price alerts (`/api/alerts`). The backend watches OKX prices; the browser only shows triggers. */
export type AlertSound='none'|'chime'|'bell'|'alarm';
export type AlertNotify={popup:boolean;sound:AlertSound;desktop:boolean};
export const DEFAULT_NOTIFY:AlertNotify={popup:true,sound:'chime',desktop:true};
export type AlertCondition='crossing'|'crossing_up'|'crossing_down'|'greater_than'|'less_than';
export type PriceAlert={id:number;instId:string;condition:AlertCondition;price:number;trigger:'once'|'every';message:string;
  status:'active'|'paused'|'triggered'|'expired';expiresAt:number|null;createdAt:number;triggeredAt:number|null;triggerCount:number;notify?:AlertNotify};
export type AlertEvent={id:number;alertId:number;instId:string;condition:AlertCondition;level:number;price:number;message:string;time:number};
export type AlertInput={inst_id:string;condition:AlertCondition;price:number;trigger:'once'|'every';message:string;expires_at:number|null;notify?:AlertNotify};

export const CONDITION_LABELS:Record<AlertCondition,string>={crossing:'Crossing',crossing_up:'Crossing Up',crossing_down:'Crossing Down',greater_than:'Greater Than',less_than:'Less Than'};
export const alertSymbol=(instId:string)=>instId.replace(/-SWAP$/,'').replace('-','/');
/** OKX swap instrument id from a ccxt symbol such as `XAG/USDT:USDT`. */
export function okxInstId(symbol:string){const [pair]=symbol.split(':');const [base,quote]=pair.split('/');return base&&quote?`${base}-${quote}-SWAP`.toUpperCase():null;}

type State={alerts:PriceAlert[];events:AlertEvent[];error:string;watcherError:string|null;loaded:boolean};
let state:State={alerts:[],events:[],error:'',watcherError:null,loaded:false};
const listeners=new Set<()=>void>();
function set(patch:Partial<State>){state={...state,...patch};listeners.forEach(listener=>listener());}
function subscribe(listener:()=>void){listeners.add(listener);return()=>{listeners.delete(listener);};}
export function usePriceAlerts(){return useSyncExternalStore(subscribe,()=>state);}
export function currentAlerts(){return state.alerts;}

const SEEN_KEY='silver.alerts.lastSeenEvent';
function lastSeen(){try{return Number(localStorage.getItem(SEEN_KEY))||0;}catch{return 0;}}
function markSeen(id:number){try{localStorage.setItem(SEEN_KEY,String(id));}catch{/* Storage can be unavailable. */}}

let newestEvent=0;
type Response={alerts:PriceAlert[];events:AlertEvent[];watcherError:string|null};
/** Reload alerts and new log entries; returns triggers the user has not been shown yet. */
export async function refreshAlerts():Promise<AlertEvent[]>{
  try{
    const value=await api<Response>(`/api/alerts?after=${newestEvent}`);
    const events=[...new Map([...state.events,...value.events].map(event=>[event.id,event])).values()].sort((a,b)=>a.id-b.id).slice(-100);
    const seen=lastSeen();
    // A browser that has never shown alerts starts from the current log instead of replaying it.
    const fresh=!seen&&!state.loaded?[]:value.events.filter(event=>event.id>seen).slice(-5);
    if(!seen&&!state.loaded&&value.events.length)markSeen(Math.max(...value.events.map(event=>event.id)));
    if(value.events.length){newestEvent=Math.max(newestEvent,...value.events.map(event=>event.id));}
    if(fresh.length)markSeen(Math.max(...fresh.map(event=>event.id)));
    set({alerts:value.alerts,events,watcherError:value.watcherError,error:'',loaded:true});
    return fresh;
  }catch(error){set({error:String(error).replace(/^Error:\s*/,'')});return [];}
}

const json=(method:string,body?:unknown):RequestInit=>({method,headers:{'Content-Type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});
export async function createAlert(input:AlertInput){await api('/api/alerts',json('POST',input));await refreshAlerts();}
export async function updateAlert(id:number,patch:Partial<Omit<AlertInput,'inst_id'>&{status:'active'|'paused'}>){await api(`/api/alerts/${id}`,json('PATCH',patch));await refreshAlerts();}
export async function deleteAlert(id:number){await api(`/api/alerts/${id}`,json('DELETE'));await refreshAlerts();}
export async function clearAlertLog(){await api('/api/alerts/events',json('DELETE'));newestEvent=0;set({events:[]});await refreshAlerts();}

/** Ask for desktop notifications from a click, as browsers require. */
export function requestAlertNotifications(){
  try{if('Notification' in window&&Notification.permission==='default')void Notification.requestPermission();}catch{/* Unsupported. */}
}

export function notificationPermission():NotificationPermission|'unsupported'{
  try{return 'Notification' in window?Notification.permission:'unsupported';}catch{return 'unsupported';}
}

let alertAudio:AudioContext|null=null;
function alertAudioContext(){
  if(alertAudio)return alertAudio;
  const Constructor=window.AudioContext??(window as unknown as {webkitAudioContext?:typeof window.AudioContext}).webkitAudioContext;
  if(!Constructor)return null;
  alertAudio=new Constructor();
  return alertAudio;
}
function unlockAlertAudio(){
  try{const context=alertAudioContext();if(context?.state==='suspended')void context.resume();}catch{/* Audio can be blocked by browser settings. */}
}
if(typeof document!=='undefined'){
  document.addEventListener('pointerdown',unlockAlertAudio,{capture:true,passive:true});
  document.addEventListener('keydown',unlockAlertAudio,{capture:true});
}

/** Short synthesized alert sounds (no audio files). */
export function playAlertSound(sound:AlertSound,repeats=1){
  if(sound==='none')return;
  try{
    const context=alertAudioContext();
    if(!context)return;
    const play=()=>{
      if(context.state!=='running')return;
      const burst=(offset:number)=>{
      const tone=(frequency:number,start:number,length:number,type:OscillatorType='sine',volume=0.2)=>{
        const oscillator=context.createOscillator(),gain=context.createGain();
        const at=context.currentTime+offset+start;
        oscillator.type=type;oscillator.frequency.value=frequency;
        gain.gain.setValueAtTime(0.0001,at);
        gain.gain.exponentialRampToValueAtTime(volume,at+0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001,at+length);
        oscillator.connect(gain).connect(context.destination);
        oscillator.start(at);oscillator.stop(at+length+0.05);
      };
      if(sound==='chime'){tone(880,0,0.35);tone(1320,0.18,0.45);}
      else if(sound==='bell'){tone(1046,0,1.4,'sine',0.22);tone(2092,0,0.8,'sine',0.06);tone(3138,0,0.4,'sine',0.03);}
      else for(let i=0;i<6;i++)tone(i%2?740:988,i*0.16,0.12,'square',0.08);
      };
      for(let i=0;i<Math.max(1,Math.min(5,Math.floor(repeats)));i++)burst(i*3000);
    };
    if(context.state==='running')play();
    else void context.resume().then(play).catch(()=>{});
  }catch{/* Audio can be blocked until the page has been clicked. */}
}
