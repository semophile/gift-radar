export type Candidate = {
 id:string; asset_address:string; collection_address:string; collection_name:string|null;
 gift_name:string|null; gift_number:number|null; image_url:string|null; observed_at:string;
 noticed_at:string; ask_ton:string|null; reference_ton:string|null; discount_pct:string|null;
 model:string|null; backdrop:string|null; liquidity_regime:string|null;
 sold_1h:number|null;sold_6h:number|null;sold_24h:number|null;best_offer_ton:string|null;
 evidence_tier:string|null;signal_type:'RESEARCH_CANDIDATE'|'WATCH'|'HOT_FLOW';signal_reason:string|null;
 policy_version:string;status:string;provider_sold_at:string|null;provider_sold_price_ton:string|null;
 time_to_provider_sale_seconds:number|null;repriced_at:string|null;repriced_to_ton:string|null;
 cancelled_at:string|null;getgems_url:string|null;research_only:boolean;paper_only:boolean;
 evidence_as_of:string;timeline:{type:string;at:string|null;price_ton:string|null}[];
};
export type Page={items:Candidate[];next_cursor:string|null;as_of:string};
export interface RadarAdapter {list(view:string,filter:string,cursor?:string|null):Promise<Page>;detail(id:string):Promise<Candidate>}
export const liveAdapter:RadarAdapter={
 async list(view,filter,cursor){let p=new URLSearchParams({limit:'20',filter});if(cursor)p.set('cursor',cursor);return request(`/ui/${view==='CURRENT'?'candidates':'history'}?${p}`)},
 detail(id){return request(`/ui/candidates/${encodeURIComponent(id)}`)}
};
async function request<T>(path:string):Promise<T>{
 const base=import.meta.env.VITE_RADAR_PRESENTATION_API_BASE_URL?.replace(/\/$/,'');
 const local=!base&&['127.0.0.1','localhost'].includes(location.hostname);
 if(!base&&!local)throw new Error('RADAR BACKEND TEMPORARILY UNAVAILABLE');
 const app=window.Telegram?.WebApp as {initData?:string}|undefined;
 if(!local&&!app?.initData)throw new Error('FORBIDDEN: Open this Mini App inside Telegram.');
 const headers:Record<string,string>={};
 if(base?.includes('.ngrok-free.'))headers['ngrok-skip-browser-warning']='1';
 if(app?.initData)headers['X-Telegram-Init-Data']=app.initData;
 let r:Response;
 try{r=await fetch((base||'')+path,{cache:'no-store',headers,credentials:'omit',signal:AbortSignal.timeout(12000)})}
 catch{throw new Error('RADAR BACKEND TEMPORARILY UNAVAILABLE')}
 if(r.status===401||r.status===403)throw new Error('FORBIDDEN: Reopen the Mini App in the owner Telegram account.');
 if(r.status===429)throw new Error('Too many requests. Please retry in one minute.');
 if(!r.ok)throw new Error('RADAR BACKEND TEMPORARILY UNAVAILABLE');
 return r.json()
}
export function candidateRoute(id:string){return `#candidate/${encodeURIComponent(id)}`}
export function parseCandidateRoute(hash:string,start?:string){const route=hash.replace(/^#\/?/,'');if(route.startsWith('candidate/'))return route.slice(10);return start?.startsWith('candidate_')?start.slice(10):null}

// Explicit opt-in adapter for isolated UI tests; never an automatic live-data fallback.
export function fixtureAdapter(seed:Candidate[]):RadarAdapter{return {
 async list(_view,filter){return {items:seed.filter(c=>filter==='ALL'||filter==='RESEARCH'&&c.research_only||filter==='SOLD'&&c.status==='PROVIDER_SOLD'),next_cursor:null,as_of:new Date().toISOString()}},
 async detail(id){const c=seed.find(c=>c.id===id);if(!c)throw new Error('Fixture candidate unavailable');return c}
}}
