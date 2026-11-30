import {useCallback,useEffect,useLayoutEffect,useRef,useState,type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import {alertSymbol,clearAlertLog,CONDITION_LABELS,createAlert,DEFAULT_NOTIFY,deleteAlert,notificationPermission,playAlertSound,requestAlertNotifications,updateAlert,usePriceAlerts,
  type AlertCondition,type AlertNotify,type AlertSound,type PriceAlert} from '../api/priceAlerts';
import '../../styles/price-alerts.css';

export type AlertRequest={price:number;key:number};
type Draft={nonce:number;id:number|null;condition:AlertCondition;price:string;trigger:'once'|'every';expiry:'open'|'date';expiresAt:string;message:string;notify:AlertNotify};

const TICK=0.001;
const PRESETS:[string,number][]=[['1H',3600],['1D',86400],['1W',7*86400],['1M',30*86400]];
const STATUS:Record<PriceAlert['status'],string>={active:'Active',paused:'Paused',triggered:'Triggered',expired:'Expired'};
const SOUNDS:[AlertSound,string][]=[['chime','Chime'],['bell','Bell'],['alarm','Alarm'],['none','No sound']];

const pad=(value:number)=>String(value).padStart(2,'0');
/** `<input type="datetime-local">` value in the browser's time zone. */
function localInput(seconds:number){const d=new Date(seconds*1000);return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;}
function dateTime(seconds:number){return new Date(seconds*1000).toLocaleString([], {month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit'});}
function fullTime(seconds:number){return new Date(seconds*1000).toLocaleString([], {month:'short',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'});}
function distance(level:number,current:number|null){
  if(!current||!Number.isFinite(level))return null;
  const percent=(level-current)/current*100;
  return {percent,text:`${Math.abs(percent).toFixed(2)}% ${percent>=0?'above':'below'}`};
}
function newDraft(price:number|null,instId:string):Draft{
  const level=price?price.toFixed(3):'';
  return {nonce:Date.now()+Math.random(),id:null,condition:'crossing',price:level,trigger:'once',expiry:'open',expiresAt:localInput(Date.now()/1000+86400),message:[alertSymbol(instId),'Crossing',level].filter(Boolean).join(' '),notify:{...DEFAULT_NOTIFY}};
}

function Icon({name}:{name:'bell'|'plus'|'pause'|'play'|'edit'|'trash'|'close'|'minus'|'speaker'}){
  const paths={
    bell:'M8.5 19v-6a5.5 5.5 0 1 1 11 0v6l1.5 2h-14zM12 24h4M14 5V3.5',
    plus:'M14 7v14M7 14h14',minus:'M8 14h12',
    pause:'M11 8v12M17 8v12',play:'M10 8l10 6-10 6z',
    edit:'M7 21l1-4L18 7l3 3-10 10zM16 9l3 3',
    trash:'M7 9h14M12 9V6h4v3M9 9l1 13h8l1-13',
    close:'M8 8l12 12M20 8L8 20',
    speaker:'M6 11h4l5-4v14l-5-4H6zM19 10a5 5 0 0 1 0 8',
  };
  return <svg viewBox="0 0 28 28" aria-hidden="true"><path d={paths[name]} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/></svg>;
}

function Segmented<T extends string>({value,options,onChange,label}:{value:T;options:[T,string][];onChange:(value:T)=>void;label:string}){
  return <div className="pa-segmented" role="radiogroup" aria-label={label}>{options.map(([option,text])=>
    <button key={option} type="button" role="radio" aria-checked={value===option} className={value===option?'is-on':''} onClick={()=>onChange(option)}>{text}</button>)}</div>;
}

function Toggle({checked,onChange,label,hint}:{checked:boolean;onChange:(value:boolean)=>void;label:string;hint?:ReactNode}){
  return <label className="pa-toggle"><span><b>{label}</b>{hint&&<small>{hint}</small>}</span><input type="checkbox" checked={checked} onChange={event=>onChange(event.target.checked)}/><i aria-hidden="true"/></label>;
}

/** TradingView-style create / edit dialog (modal). */
function AlertDialog({instId,currentPrice,draft,onClose}:{instId:string;currentPrice:number|null;draft:Draft;onClose:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null),priceInput=useRef<HTMLInputElement>(null);
  const [value,setValue]=useState(draft);
  const [tab,setTab]=useState<'settings'|'notifications'>('settings');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const [permission,setPermission]=useState(notificationPermission);
  const set=(patch:Partial<Draft>)=>setValue(previous=>({...previous,...patch}));
  const notify=(patch:Partial<AlertNotify>)=>setValue(previous=>({...previous,notify:{...previous.notify,...patch}}));
  useEffect(()=>{
    const element=dialog.current;
    if(!element)return;
    if(!element.open)element.showModal();
    requestAnimationFrame(()=>{priceInput.current?.focus();priceInput.current?.select();});
    return()=>{if(element.open)element.close();};
  },[]);
  const level=Number(value.price);
  const away=distance(level,currentPrice);
  const symbol=alertSymbol(instId);
  const defaultMessage=`${symbol} ${CONDITION_LABELS[value.condition]} ${Number.isFinite(level)&&level>0?level.toFixed(3):'—'}`;
  function step(direction:number,event:{shiftKey:boolean}){
    const base=Number.isFinite(level)&&level>0?level:currentPrice??0;
    set({price:Math.max(TICK,base+direction*TICK*(event.shiftKey?10:1)).toFixed(3)});
  }
  async function submit(event:React.FormEvent){
    event.preventDefault();
    if(!Number.isFinite(level)||level<=0){setTab('settings');setError('Enter a price above zero.');return;}
    let expires_at:number|null=null;
    if(value.expiry==='date'){
      const time=new Date(value.expiresAt).getTime()/1000;
      if(!Number.isFinite(time)||time<=Date.now()/1000+30){setTab('settings');setError('Choose an expiration in the future.');return;}
      expires_at=Math.floor(time);
    }
    if(value.notify.desktop)requestAlertNotifications();
    setBusy(true);setError('');
    try{
      const body={condition:value.condition,price:level,trigger:value.trigger,message:value.message.trim(),expires_at,notify:value.notify};
      try {
        if(value.id===null)await createAlert({inst_id:instId,...body});
        else await updateAlert(value.id,{...body,status:'active'});
      } catch(reason) {
        const message=String(reason).replace(/^Error:\s*/,'');
        if(!message.toLowerCase().includes('extra inputs are not permitted'))throw reason;
        const compatibleBody={condition:value.condition,price:level,trigger:value.trigger,message:value.message.trim(),expires_at};
        if(value.id===null)await createAlert({inst_id:instId,...compatibleBody});
        else await updateAlert(value.id,{...compatibleBody,status:'active'});
      }
      onClose();
    }catch(reason){setError(String(reason).replace(/^Error:\s*/,''));}
    finally{setBusy(false);}
  }
  return createPortal(<dialog ref={dialog} className="pa-dialog" aria-labelledby="pa-dialog-title" onCancel={event=>{event.preventDefault();onClose();}} onClick={event=>{if(event.target===dialog.current)onClose();}}>
    <form onSubmit={submit}>
      <header className="pa-dialog-head">
        <h2 id="pa-dialog-title">{value.id===null?'Create alert on':'Edit alert on'} <span>{symbol}</span></h2>
        <button type="button" className="pa-icon-button" aria-label="Close" onClick={onClose}><Icon name="close"/></button>
      </header>
      <nav className="pa-tabs" role="tablist" aria-label="Alert settings">
        {(['settings','notifications'] as const).map(name=><button key={name} type="button" role="tab" aria-selected={tab===name} onClick={()=>setTab(name)}>{name==='settings'?'Settings':'Notifications'}</button>)}
      </nav>
      <div className="pa-dialog-body">
        {tab==='settings'?<>
          <section className="pa-field">
            <span className="pa-label">Condition</span>
            <div className="pa-condition">
              <div className="pa-source"><b>{symbol}</b><small>Price · OKX perpetual</small></div>
              <select value={value.condition} onChange={event=>set({condition:event.target.value as AlertCondition})} aria-label="Condition">
                {Object.entries(CONDITION_LABELS).map(([key,label])=><option key={key} value={key}>{label}</option>)}
              </select>
              <div className="pa-price">
                <button type="button" aria-label="Decrease price" title="−0.001 (Shift: −0.010)" onClick={event=>step(-1,event)}><Icon name="minus"/></button>
                <input ref={priceInput} type="number" inputMode="decimal" step={TICK} min="0" value={value.price} onChange={event=>set({price:event.target.value})}
                  onKeyDown={event=>{if(event.key==='ArrowUp'||event.key==='ArrowDown'){event.preventDefault();step(event.key==='ArrowUp'?1:-1,event);}}} aria-label="Alert price" required/>
                <button type="button" aria-label="Increase price" title="+0.001 (Shift: +0.010)" onClick={event=>step(1,event)}><Icon name="plus"/></button>
              </div>
            </div>
            <p className="pa-hint">
              {currentPrice?<>Current price <b>{currentPrice.toFixed(3)}</b>{away&&<> · level is <b className={away.percent>=0?'positive':'negative'}>{away.text}</b></>}
                {' '}<button type="button" className="pa-link" onClick={()=>set({price:currentPrice.toFixed(3)})}>Use current</button></>:'Current price unavailable'}
            </p>
          </section>
          <section className="pa-field">
            <span className="pa-label">Trigger</span>
            <Segmented label="Trigger" value={value.trigger} onChange={trigger=>set({trigger})} options={[['once','Only once'],['every','Once per minute']]}/>
            <p className="pa-hint">{value.trigger==='once'?'Fires the first time the condition is met, then stops.':'Fires each time the condition is met, at most once per minute, until it expires.'}</p>
          </section>
          <section className="pa-field">
            <span className="pa-label">Expiration</span>
            <Segmented label="Expiration" value={value.expiry} onChange={expiry=>set({expiry})} options={[['open','Open-ended'],['date','Date & time']]}/>
            {value.expiry==='date'&&<div className="pa-expiry">
              <input type="datetime-local" value={value.expiresAt} min={localInput(Date.now()/1000)} onChange={event=>set({expiresAt:event.target.value})} aria-label="Expiration date and time"/>
              <div className="pa-chips">{PRESETS.map(([label,seconds])=><button key={label} type="button" onClick={()=>set({expiresAt:localInput(Date.now()/1000+seconds)})}>+{label}</button>)}</div>
            </div>}
          </section>
          <section className="pa-field">
            <span className="pa-label">Message <small>{value.message.length}/200</small></span>
            <textarea rows={3} maxLength={200} value={value.message} onChange={event=>set({message:event.target.value})} placeholder={defaultMessage} aria-label="Alert message"/>
          </section>
        </>:<>
          <Toggle label="Show popup" hint="A card in the corner of the app until you dismiss it" checked={value.notify.popup} onChange={popup=>notify({popup})}/>
          <div className="pa-sound">
            <span><b>Play sound</b><small>Plays while the app is open in a tab</small></span>
            <select value={value.notify.sound} onChange={event=>notify({sound:event.target.value as AlertSound})} aria-label="Alert sound">{SOUNDS.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select>
            <button type="button" className="pa-icon-button" aria-label="Preview sound" title="Preview" disabled={value.notify.sound==='none'} onClick={()=>playAlertSound(value.notify.sound)}><Icon name="speaker"/></button>
          </div>
          <Toggle label="Desktop notification" checked={value.notify.desktop} onChange={desktop=>{notify({desktop});if(desktop){requestAlertNotifications();setTimeout(()=>setPermission(notificationPermission()),1500);}}}
            hint={permission==='denied'?'Blocked in this browser — allow notifications in the site settings':permission==='unsupported'?'Not supported in this browser':permission==='granted'?'Shown by the operating system, even when the tab is in the background':'The browser will ask for permission'}/>
          <p className="pa-note">Alerts are checked on the server about once a second, also while this page is closed; triggers that happen meanwhile are shown when you come back.</p>
        </>}
        {error&&<p className="pa-error" role="alert">{error}</p>}
      </div>
      <footer className="pa-dialog-foot">
        <span className="pa-summary">{defaultMessage} · {value.trigger==='once'?'Only once':'Once per minute'}</span>
        <button type="button" className="pa-button" onClick={onClose}>Cancel</button>
        <button type="submit" className="pa-button is-primary" disabled={busy}>{busy?'Saving…':value.id===null?'Create':'Save'}</button>
      </footer>
    </form>
  </dialog>,document.body);
}

/** Bell button + alert manager (alerts list and log) for the chart toolbar. */
export default function AlertControl({instId,currentPrice,request}:{instId:string;currentPrice:number|null;request:AlertRequest|null}){
  const {alerts,events,error,watcherError}=usePriceAlerts();
  const [open,setOpen]=useState(false);
  const [tab,setTab]=useState<'alerts'|'log'>('alerts');
  const [filter,setFilter]=useState<'all'|'active'|'inactive'>('all');
  const [draft,setDraft]=useState<Draft|null>(null);
  const [busy,setBusy]=useState(false),[actionError,setActionError]=useState('');
  const trigger=useRef<HTMLButtonElement>(null),panel=useRef<HTMLDivElement>(null);
  const [position,setPosition]=useState<{left:number;top:number;maxHeight:number}|null>(null);
  const active=alerts.filter(alert=>alert.instId===instId&&alert.status==='active').length;
  const sorted=[...alerts].sort((a,b)=>Number(b.instId===instId)-Number(a.instId===instId)||Number(b.status==='active')-Number(a.status==='active')||b.createdAt-a.createdAt);
  const shown=sorted.filter(alert=>filter==='all'||(filter==='active')===(alert.status==='active'));
  const log=[...events].reverse();
  const place=useCallback(()=>{
    const button=trigger.current;
    if(!button)return;
    const rect=button.getBoundingClientRect(),width=Math.min(380,window.innerWidth-16);
    const left=Math.min(Math.max(8,rect.left),window.innerWidth-width-8);
    const top=rect.bottom+6;
    setPosition({left,top,maxHeight:Math.max(240,window.innerHeight-top-12)});
  },[]);
  useLayoutEffect(()=>{if(open)place();},[open,place]);
  useEffect(()=>{
    if(!open)return;
    const outside=(event:PointerEvent)=>{const target=event.target as Node;if(!panel.current?.contains(target)&&!trigger.current?.contains(target))setOpen(false);};
    const escape=(event:KeyboardEvent)=>{if(event.key==='Escape'&&!draft){setOpen(false);trigger.current?.focus();}};
    document.addEventListener('pointerdown',outside);document.addEventListener('keydown',escape);
    window.addEventListener('resize',place);window.addEventListener('scroll',place,true);
    return()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',escape);window.removeEventListener('resize',place);window.removeEventListener('scroll',place,true);};
  },[open,draft,place]);
  useEffect(()=>{if(request){setOpen(false);setDraft(newDraft(request.price,instId));}},[request?.key,instId]); // eslint-disable-line react-hooks/exhaustive-deps
  function edit(alert:PriceAlert){
    setOpen(false);
    setDraft({nonce:Date.now()+Math.random(),id:alert.id,condition:alert.condition,price:String(alert.price),trigger:alert.trigger,expiry:alert.expiresAt?'date':'open',
      expiresAt:localInput(alert.expiresAt??Date.now()/1000+86400),message:alert.message,notify:{...DEFAULT_NOTIFY,...alert.notify}});
  }
  async function run(action:()=>Promise<void>){
    setBusy(true);setActionError('');
    try{await action();}catch(reason){setActionError(String(reason).replace(/^Error:\s*/,''));}finally{setBusy(false);}
  }
  return <>
    <button ref={trigger} type="button" className={`tv-icon pa-trigger${active?' is-active':''}`} aria-haspopup="dialog" aria-expanded={open}
      title="Alerts (Alt+A on the chart: add alert at cursor)" aria-label={`Alerts${active?`, ${active} active`:''}`} onClick={()=>setOpen(value=>!value)}>
      <Icon name="bell"/>{active>0&&<span className="pa-badge">{active}</span>}
    </button>
    {open&&position&&createPortal(<div ref={panel} className="pa-panel" role="dialog" aria-label="Alert manager" style={{left:position.left,top:position.top,maxHeight:position.maxHeight}}>
      <header className="pa-panel-head">
        <h3>Alerts</h3>
        <button type="button" className="pa-button is-primary is-small" onClick={()=>{setOpen(false);setDraft(newDraft(currentPrice,instId));}}><Icon name="plus"/>Create</button>
        <button type="button" className="pa-icon-button" aria-label="Close alert manager" onClick={()=>setOpen(false)}><Icon name="close"/></button>
      </header>
      <nav className="pa-tabs" role="tablist" aria-label="Alert manager">
        <button type="button" role="tab" aria-selected={tab==='alerts'} onClick={()=>setTab('alerts')}>Alerts <small>{alerts.length}</small></button>
        <button type="button" role="tab" aria-selected={tab==='log'} onClick={()=>setTab('log')}>Log <small>{events.length}</small></button>
      </nav>
      {(watcherError||error||actionError)&&<p className="pa-error pa-panel-error" role="alert">{actionError||error||`Price watcher: ${watcherError}`}</p>}
      {tab==='alerts'?<>
        <div className="pa-toolbar"><Segmented label="Filter alerts" value={filter} onChange={setFilter} options={[['all','All'],['active','Active'],['inactive','Inactive']]}/></div>
        {shown.length?<ul className="pa-list">{shown.map(alert=>{
          const away=alert.instId===instId?distance(alert.price,currentPrice):null;
          return <li key={alert.id} data-status={alert.status}>
            <button type="button" className="pa-row" onClick={()=>edit(alert)} title="Edit alert">
              <i className="pa-dot" aria-hidden="true"/>
              <span className="pa-row-main">
                <b>{alertSymbol(alert.instId)} <em>{CONDITION_LABELS[alert.condition]}</em> {alert.price.toFixed(3)}</b>
                <small>{STATUS[alert.status]} · {alert.trigger==='once'?'Only once':'Once per minute'}{alert.expiresAt?` · until ${dateTime(alert.expiresAt)}`:''}{alert.triggerCount?` · fired ${alert.triggerCount}×`:''}{away?` · ${away.text}`:''}</small>
                {alert.message&&<small className="pa-row-message">{alert.message}</small>}
              </span>
            </button>
            <span className="pa-row-actions">
              {alert.status==='active'
                ?<button type="button" className="pa-icon-button" title="Pause" aria-label={`Pause alert ${alert.price}`} disabled={busy} onClick={()=>void run(()=>updateAlert(alert.id,{status:'paused'}))}><Icon name="pause"/></button>
                :<button type="button" className="pa-icon-button" title={alert.status==='paused'?'Resume':'Restart'} aria-label={`Restart alert ${alert.price}`} disabled={busy} onClick={()=>void run(()=>updateAlert(alert.id,{status:'active',...(alert.status==='expired'?{expires_at:null}:{})}))}><Icon name="play"/></button>}
              <button type="button" className="pa-icon-button" title="Edit" aria-label={`Edit alert ${alert.price}`} onClick={()=>edit(alert)}><Icon name="edit"/></button>
              <button type="button" className="pa-icon-button is-danger" title="Delete" aria-label={`Delete alert ${alert.price}`} disabled={busy} onClick={()=>void run(()=>deleteAlert(alert.id))}><Icon name="trash"/></button>
            </span>
          </li>;
        })}</ul>:<div className="pa-empty"><Icon name="bell"/><b>{alerts.length?'No alerts match this filter':'No alerts yet'}</b><p>Create one here, or press <kbd>Alt</kbd>+<kbd>A</kbd> over the chart to add one at the cursor price.</p></div>}
      </>:<>
        {log.length>0&&<div className="pa-toolbar"><span>Most recent first</span><button type="button" className="pa-link" disabled={busy} onClick={()=>void run(clearAlertLog)}>Clear log</button></div>}
        {log.length?<ul className="pa-log">{log.map(event=><li key={event.id}>
          <time>{fullTime(event.time)}</time>
          <b>{alertSymbol(event.instId)} {CONDITION_LABELS[event.condition]} {event.level.toFixed(3)}</b>
          <span>at {event.price.toFixed(3)}{event.message?` · ${event.message}`:''}</span>
        </li>)}</ul>:<div className="pa-empty"><b>No triggers yet</b><p>Every time an alert fires it is recorded here.</p></div>}
      </>}
    </div>,document.body)}
    {draft&&<AlertDialog key={draft.nonce} instId={instId} currentPrice={currentPrice} draft={draft} onClose={()=>{setDraft(null);trigger.current?.focus();}}/>}
  </>;
}
