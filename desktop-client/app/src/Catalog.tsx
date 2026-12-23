import React,{useState} from 'react'
import {Portrait} from './Portrait'
import {ArrowRight,AudioLines,BookOpen,BrainCircuit,BriefcaseBusiness,Calculator,ChartNoAxesCombined,Code2,Database,FileSpreadsheet,FileText,FlaskConical,FolderOpen,Globe,GraduationCap,Handshake,Image,Languages,Layers3,Mail,MessageCircle,Network,Plug,RefreshCw,Search,ShieldCheck,Sparkles,UsersRound,Wrench,X,Zap} from 'lucide-react'

type R=Record<string,any>
const types=[['experts','专家',BrainCircuit],['teams','专家团队',UsersRound],['skills','技能',Zap],['connectors','连接器',Plug]] as const
type Kind=typeof types[number][0]
const rules=[
 [/化工|石油|chemical|petro|材料|稀土/,FlaskConical,'amber','产业研究'],
 [/客户|customer|商业|销售|商务|business|commercial|marketing|采购/,Handshake,'orange','商业分析'],
 [/代码|编程|开发|code|program|github|gitlab|software/,Code2,'violet','开发工具'],
 [/数据|数据库|data|sql|lake|mysql|postgres/,Database,'cyan','数据分析'],
 [/财务|金融|finance|定价|预算|cost|会计/,Calculator,'emerald','财务分析'],
 [/市场|分析|运营|analytics|operations|chart|report/,ChartNoAxesCombined,'blue','分析研判'],
 [/安全|审核|风险|audit|risk|security|review/,ShieldCheck,'rose','审核风控'],
 [/科研|论文|研究|academic|research|paper|arxiv/,GraduationCap,'indigo','科研学术'],
 [/翻译|语言|translate|language/,Languages,'cyan','语言处理'],
 [/表格|excel|spreadsheet|xlsx/,FileSpreadsheet,'emerald','表格处理'],
 [/文档|报告|word|document|docx|notion|markdown/,FileText,'blue','文档处理'],
 [/图像|图片|视觉|image|vision|画图/,Image,'violet','视觉处理'],
 [/音频|语音|audio|voice/,AudioLines,'rose','音频处理'],
 [/邮件|email|mail/,Mail,'orange','通信办公'],
 [/飞书|feishu|lark|slack|钉钉|微信|message/,MessageCircle,'cyan','通信办公'],
 [/搜索|浏览|联网|search|web|browser|crawl/,Globe,'blue','网络检索'],
 [/文件|目录|file|folder|storage|drive/,FolderOpen,'amber','文件与存储'],
 [/工作流|workflow|编排|调度|automation/,Network,'indigo','自动化'],
 [/知识|记忆|资料|knowledge|memory/,BookOpen,'violet','知识管理'],
 [/办公|office|行政|管理|admin/,BriefcaseBusiness,'orange','办公管理'],
] as const
const fallback={experts:[BrainCircuit,'indigo','通用专家'],teams:[UsersRound,'violet','协作团队'],skills:[Wrench,'amber','通用技能'],connectors:[Plug,'cyan','其他连接器']} as const
function visual(x:R,k:Kind){return rules.find(([re])=>re.test([x.name,x.id,x.category,x.domain].filter(Boolean).join(' ').toLowerCase()))?.slice(1) as unknown as typeof fallback[Kind] || fallback[k]}
const zh:Record<string,string>={
 general:'分析任务并给出清晰、实用的解答；区分已有证据、假设与待核实信息。',
 planner:'拆解复杂目标，制定可执行的阶段计划、任务依赖与验收条件。',
 research:'分析已提供的研究证据，识别信息缺口与待验证问题，不虚构检索结果。',
 coder:'实现或审查代码，梳理架构与接口，明确未执行的测试及未修改的文件。',
 office:'撰写结构化报告、表格和办公材料；无工具执行证据时不声称已生成文件。',
 reviewer:'独立核查已有成果、定位错误并交付修正后的结果。'
}
const brands=new Set(["notion", "gmail", "google-calendar", "slack", "google-drive", "zotero", "github", "gitlab", "jira", "arxiv", "semantic-scholar", "huggingface", "mysql", "postgresql", "sqlite"])
const brandAliases:Record<string,string>={'feishu.cli':'feishu','feishu':'feishu','lark':'feishu','dingtalk':'dingtalk','ding-talk':'dingtalk','wecom':'wecom','wechat-work':'wecom','wechat_work':'wecom','work.weixin.qq.com':'wecom'}
const brandFile=(x:R)=>{const id=String(x.id||'').toLowerCase();const k=Object.hasOwn(brandAliases,id)?brandAliases[id]:null;return k?'./assets/brand-'+k+'.png':brands.has(id)?'./assets/brand-'+id+'.svg':null}
function desc(x:R,k:Kind='experts'){const d=String(x.description||x.summary||x.prompt||'').trim();if(k==='experts')return zh[x.id]||(/[\u3400-\u9fff]/.test(d)?d:'该专家尚未配置中文简介；执行指令保持原样。');if(k==='teams')return /[\u3400-\u9fff]/.test(d)?d:'由规划、专业分析与成果审核等成员协作完成任务，点击详情查看实际成员。';return d}

function state(x:R){const s=String(x.status??'');if(x.enabled===false)return ['已停用','off'];if(s==='not_implemented')return ['尚未实现','off'];if(['available','ready','implemented','enabled','active','connected'].includes(s))return ['可用','ok'];if(s==='approval_required')return ['需操作确认','off'];if(s==='requires_config'||s==='configuration_required')return ['待配置','off'];return [s,'neutral']}
export function Catalog({caps,busy,onRefresh,onUse,onManage}:{caps:R,busy:boolean,onRefresh:()=>void,onUse:(k:Kind,x:R)=>void,onManage:()=>void}){
 const [kind,K]=useState<Kind>('experts'),[query,Q]=useState(''),[category,C]=useState(''),[selected,S]=useState<R|null>(null)
 const all:R[]=Array.isArray(caps[kind])?caps[kind]:[]
 const group=(x:R)=>String(x.category||x.domain||visual(x,kind)[2])
 const groups=[...new Set(all.map(group))].sort()
 const items=all.filter(x=>(!category||group(x)===category)&&[x.name,x.id,desc(x,kind),group(x)].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
 const usable=(x:R)=>kind!=='connectors'&&x.enabled!==false&&x.status!=='not_implemented'
 function IconTile({x}:{x:R}){if(kind==='experts'||kind==='teams')return <Portrait id={String(x.id)} name={x.name} team={kind==='teams'}/>;if(kind==='connectors'&&brandFile(x))return <img className="brand-logo" src={brandFile(x)!} alt={x.name+' 品牌标识'}/>;const [Icon,palette]=visual(x,kind);return kind==='connectors'?<div className="brand-fallback" title="暂未提供品牌图标"><Icon size={23}/><span>{String(x.name||x.id).slice(0,8)}</span></div>:<div className={'ability-icon '+palette}><Icon size={23} strokeWidth={1.75}/></div>}
 return <section className="page catalog"><div className="page-title"><div><h1>能力中心</h1><p>将 Brain 的专业能力组合到你的任务中。</p></div><button className="outline" disabled={busy} onClick={()=>{S(null);onRefresh()}}><RefreshCw size={15}/> 同步能力</button></div>
 <div className="ability-tabs">{types.map(([id,name,Icon])=><button key={id} className={kind===id?'on':''} onClick={()=>{K(id);Q('');C('');S(null)}}><Icon size={19}/><span>{name}</span><small>{Array.isArray(caps[id])?caps[id].length:0}</small></button>)}</div>
 <div className="catalog-filters"><label className="ability-search"><Search size={17}/><input aria-label="搜索能力" placeholder="搜索名称、领域或能力…" value={query} onChange={e=>Q(e.target.value)}/>{query&&<button title="清空搜索" onClick={()=>Q('')}><X size={15}/></button>}</label><select aria-label="能力分类" value={category} onChange={e=>C(e.target.value)}><option value="">全部分类</option>{groups.map(g=><option key={g}>{g}</option>)}</select><span className="muted small">{items.length} 项</span></div>
 <div className="ability-grid">{items.map(x=>{const [status,tone]=state(x);return <article className="ability-card" key={x.id}><div className="avatar-card-header"><IconTile x={x}/><div><button className="ability-name" onClick={()=>S(x)}>{x.name||x.id}</button><p>{desc(x,kind)||group(x)}</p></div></div><div className="tag-row"><span>{group(x)}</span>{kind==='teams'&&Array.isArray(x.members)&&<span>{x.members.length} 位成员</span>}{x.scope==='private'&&<span>私人专家</span>}{status&&<span className={'ability-state '+tone}>{status}</span>}</div><div className="ability-bottom"><span>{kind==='connectors'?(brandFile(x)?'品牌标识':'功能图标'):kind==='teams'?'查看成员':kind==='experts'?(x.scope==='private'?'私人':''):'文本技能'}</span><button className="text-button" onClick={()=>S(x)}>详情 <ArrowRight size={14}/></button></div></article>})}</div>
 {!items.length&&<div className="empty-catalog"><Search size={30}/><h3>{all.length?'没有匹配项':'未取得能力列表'}</h3><p>{all.length?'尝试其他关键词或分类。':'请同步 Brain，确认账号可用能力。'}</p></div>}
 {selected&&<div className="detail-shade" onClick={()=>S(null)}><section className="ability-detail" role="dialog" aria-label="能力详情" onClick={e=>e.stopPropagation()}><div className="detail-top"><IconTile x={selected}/><button title="关闭详情" onClick={()=>S(null)}><X size={20}/></button></div><h2>{selected.name||selected.id}</h2><p className="muted">{group(selected)} {state(selected)[0]&&' · '+state(selected)[0]}</p><div className="ability-description">{desc(selected,kind)||'服务端未提供详细说明。'}</div>{Array.isArray(selected.members)&&<><h3>团队成员</h3><ul>{selected.members.map((m:any,i:number)=><li className="member-row" key={i}><Portrait id={typeof m==='string'?m:String(m.id||i)} name={typeof m==='string'?(caps.experts||[]).find((x:R)=>x.id===m)?.name||m:String(m.name||m.id||'')}/>{typeof m==='string'?(caps.experts||[]).find((x:R)=>x.id===m)?.name||m:String(m.name||m.id||'')}</li>)}</ul></>}<p className="small muted">ID: {selected.id}</p>{usable(selected)?<button className="primary" disabled={busy} onClick={()=>onUse(kind,selected)}>用于任务 <ArrowRight size={16}/></button>:kind==='connectors'?<button className="outline" disabled={busy} onClick={onManage}>查看连接器配置</button>:<p className="muted">当前能力不可用于新任务。</p>}</section></div>}
 </section>
}
