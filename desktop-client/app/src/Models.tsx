import React,{useState,useEffect} from 'react'
import {ChevronDown,Plus,Settings2,RefreshCw,Server,CheckCircle2,X} from 'lucide-react'
type R=Record<string,any>
const api=window.tongyu
type Form={id:string,model:string,base_url:string,protocol:string,api_key:string,clear_key:boolean}
const initial:Form={id:'',model:'',base_url:'',protocol:'openai',api_key:'',clear_key:false}
export function ModelSettings({onChange,disabled=false}:{onChange:()=>Promise<void>|void,disabled?:boolean}){
 const [cfg,C]=useState<R|null>(null),[form,F]=useState<Form>(initial),[editing,E]=useState(false),[busy,B]=useState(false),[message,M]=useState(''),[err,Rr]=useState(''),[probe,P]=useState(''),[routeDefault,RD]=useState(''),[routeBindings,RB]=useState('{}'),[routeFallback,RF]=useState('{}')
 async function reload(){const d=await api.call('studio',{path:'/api/v060/model-config'});C(d);RD(d.config.default);RB(JSON.stringify(d.config.expert_bindings||{},null,2));RF(JSON.stringify(d.config.fallback||{},null,2))}
 async function act(fn:()=>Promise<void>){if(busy||disabled)return;B(true);Rr('');M('');try{await fn()}catch(e){Rr(String(e))}finally{B(false)}}
 useEffect(()=>{if(!disabled&&!cfg&&!busy)void act(reload)},[disabled])
 function clean(x:R){return Object.fromEntries(Object.entries(x.providers||{}).map(([id,v]:[string,any])=>[id,{protocol:v.protocol,base_url:v.base_url,model:v.model}]))}
 async function save(){
  if(!/^[a-zA-Z0-9_-]{1,64}$/.test(form.id)||form.id==='auto')throw Error('模型 ID 请使用字母、数字、下划线或连字符。')
  if(!form.model.trim())throw Error('请填写实际模型名称。')
  const raw=form.base_url.trim(),u=new URL(raw)
  const latest=await api.call('studio',{path:'/api/v060/model-config'});const existing=latest.config as R
  const allowed=form.protocol==='openai'&&Array.isArray(latest.trusted_model_endpoints)&&latest.trusted_model_endpoints.includes(raw.replace(/\/+$/,''))
  if(u.protocol==='http:'&&!Array.isArray(latest.trusted_model_endpoints))throw Error('Brain 尚未安装内网模型补丁，请先完成服务器升级并刷新。')
  if(u.username||u.password||u.search||u.hash||(!allowed&&(u.protocol!=='https:'||(u.port&&u.port!=='443'))))throw Error('公网模型须使用 HTTPS 443；内网 OpenAI 地址须由 Brain 管理员精确授权。')
  if(latest.shared_models.some((v:R)=>v.id===form.id))throw Error('不能覆盖公共模型。')
  if(!editing&&existing.providers[form.id])throw Error('该 ID 已存在，请使用编辑。')
  const providers=clean(existing) as R
  providers[form.id]={protocol:form.protocol,base_url:form.base_url.trim(),model:form.model.trim(),...(form.api_key?{api_key:form.api_key}:{}),...(form.clear_key?{clear_key:true}:{})}
  await api.call('studio',{path:'/api/v060/model-config',verb:'PUT',data:{default:existing.default,providers,expert_bindings:existing.expert_bindings||{},fallback:existing.fallback||{}}})
  F(initial);E(false);await reload();await onChange();M('个人模型已保存至 Brain。可在输入框旁选择；连接测试须单独执行。')
 }
 async function remove(id:string){
  if(!confirm('删除个人模型 '+id+'？不会删除会话历史。'))return
  const latest=await api.call('studio',{path:'/api/v060/model-config'});const d=latest.config;const providers=clean(d);delete providers[id]
  const bindings=Object.fromEntries(Object.entries(d.expert_bindings||{}).filter(([_,v])=>v!==id))
  const fallback=Object.fromEntries(Object.entries(d.fallback||{}).filter(([k,v])=>k!==id&&v!==id))
  const def=d.default===id?latest.shared_models[0]?.id:d.default
  if(!def)throw Error('无可用默认模型，请保留该配置。')
  await api.call('studio',{path:'/api/v060/model-config',verb:'PUT',data:{default:def,providers,expert_bindings:bindings,fallback}});F(initial);E(false);await reload();await onChange();M('个人模型已删除。')
 }
 async function saveRoutes(){
  const latest=await api.call('studio',{path:'/api/v060/model-config'});const c=latest.config
  const b=JSON.parse(routeBindings),f=JSON.parse(routeFallback)
  if(!b||!f||Array.isArray(b)||Array.isArray(f)||typeof b!=='object'||typeof f!=='object')throw Error('专家绑定和备用模型必须是 JSON 对象。')
  await api.call('studio',{path:'/api/v060/model-config',verb:'PUT',data:{default:routeDefault,providers:clean(c),expert_bindings:b,fallback:f}})
  await reload();await onChange();M('自动路由配置已保存。')
 }
 const field=(name:keyof Form,label:string,type='text',placeholder='')=><label>{label}<input autoComplete="off" spellCheck={false} type={type} value={String(form[name])} placeholder={placeholder} disabled={disabled||busy||(name==='id'&&editing)} onChange={e=>F({...form,[name]:e.target.value})}/></label>
 return <div className="model-settings"><div className="surface"><div className="model-head"><h3><Server size={19}/> Brain 公共及个人模型</h3><button className="outline" disabled={disabled||busy} onClick={()=>void act(reload)}><RefreshCw size={15}/>刷新</button></div>{!cfg?<p className="muted">正在读取账号配置…</p>:<><div className="model-rows">{(cfg.shared_models||[]).map((m:R)=><div className="model-row" key={m.id}><div><strong>{m.model}</strong><small>{m.id} · {m.protocol}</small></div><span className="pill">公共模型</span><button className="outline" disabled={disabled||busy} onClick={()=>void act(async()=>{if(confirm('发送模型测试请求，可能产生费用；内网模型将测试普通及流式接口。')){const r=await api.call('studio',{path:'/api/v060/models/'+m.id+'/probe',verb:'POST'});P(JSON.stringify(r,null,2))}})}>测试</button></div>)}{Object.entries(cfg.config?.providers||{}).map(([id,v]:[string,any])=><div key={id} className="model-row"><div><strong>{v.model}</strong><small>{id} · {v.protocol} · {v.has_key?'已配置密钥':'无密钥'}</small></div><button disabled={disabled||busy} onClick={()=>{F({id,model:v.model,base_url:v.base_url,protocol:v.protocol,api_key:'',clear_key:false});E(true);P('')}}>编辑</button><button className="outline" disabled={disabled||busy} onClick={()=>void act(async()=>{if(confirm('发送模型测试请求，可能产生费用；内网模型将测试普通及流式接口。')){const r=await api.call('studio',{path:'/api/v060/models/'+id+'/probe',verb:'POST'});P(JSON.stringify(r,null,2))}})}>测试</button><button disabled={disabled||busy} onClick={()=>void act(()=>remove(id))}>删除</button></div>)}</div>{probe&&<pre>{probe}</pre>}</>}</div><div className="surface"><div className="model-head"><h3>{editing?'编辑个人模型':'新增个人模型'}</h3>{editing&&<button onClick={()=>{E(false);F(initial)}}><X size={16}/>取消编辑</button>}</div><p className="muted small">配置保存到当前 Brain 账号，不保存在前端。公网模型须使用 HTTPS 443；内网 OpenAI 地址须由管理员精确授权。HTTP 仅限可信内网或 VPN。</p>{cfg&&!Array.isArray(cfg.trusted_model_endpoints)&&<div className="model-policy-warning">Brain 尚未部署内网模型补丁。请完成 Brain 升级后刷新。</div>}{cfg&&Array.isArray(cfg.trusted_model_endpoints)&&<p className="model-policy-info">{cfg.trusted_model_endpoints.length?'管理员已授权：'+cfg.trusted_model_endpoints.join("、"):'Brain 支持内网模型，但管理员尚未授权地址。'}</p>}<div className="model-fields">{field('id','模型别名 ID','text','例如 my-deepseek')}{field('model','供应商模型名称','text','例如 deepseek-chat')}<label>协议<select value={form.protocol} onChange={e=>F({...form,protocol:e.target.value})} disabled={busy||disabled}><option value="openai">OpenAI 兼容</option><option value="anthropic">Anthropic</option><option value="gemini">Gemini</option></select></label>{field('base_url','API Base URL','url','https://api.example.com/v1')}{field('api_key','API Key','password',editing?'保持为空以保留同地址原密钥':'供应商 API Key')}</div>{editing&&<label className="model-check"><input type="checkbox" checked={form.clear_key} onChange={e=>F({...form,clear_key:e.target.checked})}/>清除原密钥</label>}<button className="primary" disabled={disabled||busy||!form.id||!form.model||!form.base_url} onClick={()=>void act(save)}>{busy?'处理中…':'保存模型配置'}</button></div>{cfg&&<details className="surface"><summary>高级路由设置（自动选择模式）</summary><label>默认模型<select value={routeDefault} onChange={e=>RD(e.target.value)} disabled={busy||disabled}>{[...(cfg.shared_models||[]).map((m:R)=>m.id),...Object.keys(cfg.config.providers||{})].map(id=><option key={id} value={id}>{id}</option>)}</select></label><div className="model-fields"><label>专家绑定（专家 ID → 模型 ID）<textarea rows={5} value={routeBindings} onChange={e=>RB(e.target.value)}/></label><label>备用模型（模型 ID → 模型 ID）<textarea rows={5} value={routeFallback} onChange={e=>RF(e.target.value)}/></label></div><button className="outline" disabled={disabled||busy} onClick={()=>void act(saveRoutes)}>保存路由规则</button></details>}{err&&<div className="error">{err}</div>}{message&&<div className="surface"><CheckCircle2 size={17}/> {message}</div>}</div>
}
export function ModelChoice({models,onChange,onConfigure,busy}:{models:R|null,onChange:(v:string)=>void,onConfigure:()=>void,busy:boolean}){
 return <div className="model-choice"><Server size={15}/><select aria-label="选择模型" value={models?.selection||'auto'} disabled={busy||!models} onChange={e=>onChange(e.target.value)}><option value="auto">自动 · {models?.items?.find((m:R)=>m.id===models?.default)?.model||'Brain 默认'}</option>{(models?.items||[]).map((m:R)=><option key={m.id} value={m.id}>{m.model} · {m.id}</option>)}</select><button title="自定义模型配置" onClick={onConfigure} disabled={busy}><Settings2 size={16}/></button></div>
}
