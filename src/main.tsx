import {useCallback,useEffect,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {api} from './shared/api/api';
import type {Page} from './app/Tabs';
import AppHeader from './app/layout/AppHeader';
import BacktestPanel,{START_FOCUS} from './app/BacktestPanel';
import {MarketSyncContext,useMarketSync} from './shared/api/useMarketSync';
import AuthScreen,{type SignedInUser} from './features/auth/AuthScreen';
import {useExchangeVenue} from './shared/api/exchangeVenue';
import {useAutoConnectExchanges} from './shared/api/useAutoConnectExchanges';
import AlertNotifier from './shared/ui/AlertNotifier';
import './style.css';

type Range={startDate:string;endDate:string};
function App({user,onSignedOut}:{user:SignedInUser;onSignedOut:()=>void}) {
  useAutoConnectExchanges(user.id);
  const [page,setPage]=useState<Page>('paper');
  // A tab opened with ?focus=<time> ("Open in trading chart") shows the paper chart; the saved mode is left unchanged.
  const [accountMode,setAccountMode]=useState<'live'|'paper'>(()=>{if(START_FOCUS)return 'paper';try{return localStorage.getItem('silver.account.mode')==='live'?'live':'paper';}catch{return 'paper';}});
  const exchangeVenue=useExchangeVenue();
  const [range,setRange]=useState<Range|null>(null),[error,setError]=useState('');
  const loadRange=useCallback(async()=>{
    try{setRange(await api<Range>('/api/data-range'));setError('');}
    catch(e){setError(String(e));}
  },[]);
  useEffect(()=>{void loadRange();},[loadRange]);
  const marketSync=useMarketSync(loadRange);
  function navigate(next:Page){setPage(next);window.scrollTo({top:0});}
  function changeAccountMode(mode:'live'|'paper'){setAccountMode(mode);try{localStorage.setItem('silver.account.mode',mode);}catch{/* Account mode remains available for this session. */}}
  async function signOut(){await api('/api/auth/sign-out',{method:'POST'});onSignedOut();}
  return <MarketSyncContext.Provider value={marketSync}><main className="app-shell" data-page={page} data-mode={accountMode}><AppHeader page={page} onNavigate={navigate} accountMode={accountMode} onModeChange={changeAccountMode} user={user} onSignOut={()=>void signOut()}/>
    <AlertNotifier/>
    {error&&<p className="error" role="alert">{error}</p>}
    {range?<BacktestPanel range={range} view={page} onViewChange={navigate} accountMode={accountMode} onAccountModeChange={changeAccountMode}/>:<p role="status">Loading market history...</p>}
    <footer className="app-footer"><span><i className="status-dot"/> LOCAL WORKSPACE</span><span>{accountMode==='live'?exchangeVenue.toUpperCase():'OKX'} · XAG / USDT perpetual</span><span>{accountMode==='live'?'Exchange market stream · Real account':'Virtual funds · Candle-based execution'}</span></footer>
  </main></MarketSyncContext.Provider>;
}
function Root(){
  const [auth,setAuth]=useState<{configured:boolean;available:boolean;error:string|null;user:SignedInUser|null}|null>(null);
  useEffect(()=>{void api<{configured:boolean;available:boolean;error:string|null;user:SignedInUser|null}>('/api/auth/me').then(setAuth).catch(error=>setAuth({configured:false,available:false,error:String(error),user:null}));},[]);
  if(!auth)return <main className="auth-page"><p role="status">Loading account…</p></main>;
  if(!auth.user)return <AuthScreen configured={auth.configured} databaseError={auth.error} onAuthenticated={user=>setAuth({configured:true,available:true,error:null,user})}/>;
  return <App user={auth.user} onSignedOut={()=>setAuth({configured:true,available:true,error:null,user:null})}/>;
}
createRoot(document.getElementById('root')!).render(<Root/>);
