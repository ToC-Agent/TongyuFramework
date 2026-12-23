// Run with Playwright and Chromium installed; all data is synthetic.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright')
const http=require('node:http');const fs=require('node:fs')
const path=require('node:path')
const assert=require('node:assert/strict')
;(async()=>{
 const server=http.createServer((req,res)=>{
 const rel=req.url==='/'?'index.html':req.url.slice(1)
 if(!/^(index\.html|assets\/[a-zA-Z0-9_.-]+)$/.test(rel)){res.writeHead(404).end();return}
 const file=path.join(__dirname,'..','dist',rel)
 const mime={'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2','.woff':'font/woff','.png':'image/png','.svg':'image/svg+xml'}
 try{const data=fs.readFileSync(file);res.writeHead(200,{'Content-Type':mime[path.extname(file)]||'application/octet-stream'});res.end(data)}catch{res.writeHead(404).end()}
 })
 await new Promise(r=>server.listen(0,'127.0.0.1',r))
 const b=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||undefined,headless:true,args:['--no-sandbox']})
 try{
 const p=await b.newPage({viewport:{width:1440,height:900}})
 const errors=[];p.on('pageerror',e=>errors.push(String(e)))
 await p.addInitScript(()=>{
 let listener=()=>{},msgs=[],sessions=[],tasks=[],notes=[],schedules=[],groups=[],history=[],selection="auto"
 const id='1'.repeat(32)
 window.tongyu={tools:async()=>null,onEvent:f=>{listener=f;return()=>{}},legacy:async()=>true,attach:async()=>({name:'test.txt',text:'Synthetic'}),call:async(method,p={})=>{
 switch(method){
 case 'health':return {model:'mock',platform_version:'RC6.9.0'}
 case 'login':return {username:'tester',account_id:'3'.repeat(32)}
 case 'workspace_state':return {groups,history}
 case 'group_create':let g={id:'4'.repeat(32),name:p.name,root:''};groups.push(g);return g
 case 'group_bind':history=history.filter(h=>h.id!==p.id||h.kind!==p.kind);if(p.group_id)history.push({group_id:p.group_id,id:p.id,kind:p.kind});return {groups,history}
 case 'agents':return []
 case 'session_metrics':return {rounds:1,recorded_steps:2,total_tokens:7,usage_covered:1,cache_covered:1,cache_hit_rate:25,cached_tokens:1,cache_input_tokens:4,avg_output_tps:4,trace_complete:true,models:['mock']}
 case 'studio':if(p.path==='/api/v060/models'){if(p.verb==='PUT')selection=p.data.mode;return {selection,default:'qwen',items:[{id:'qwen',model:'mock',thinking_levels:['none','low']}]}}if(p.path==='/api/v060/model-config')return {config:{default:'qwen',providers:{},expert_bindings:{},fallback:{}},shared_models:[{id:'qwen',model:'mock',protocol:'openai'}]};throw Error(p.path)
 case 'logout':return true
 case 'sessions':return sessions
 case 'tasks':return tasks
 case 'capabilities':return {experts:[{id:'general',name:'通用专家',prompt:'通用工作'},{id:'chemical',name:'化工行业专家',prompt:'产业研究'},{id:'developer',name:'代码开发专家',prompt:'代码协作'}],teams:[{id:'team',name:'协作专家团',members:['general','chemical']}],skills:[{id:'xlsx',name:'Excel 表格',category:'办公工具',description:'表格处理'}],connectors:[{id:'mcp',name:'外部 MCP',status:'not_implemented'},{id:'feishu.cli',name:'飞书',status:'available'},{id:'dingtalk',name:'钉钉',status:'not_implemented'},{id:'wecom',name:'企业微信',status:'not_implemented'}]}
 case 'new_session':sessions=[{id,title:p.title}];return id
 case 'history':return {title:sessions[0].title,messages:msgs}
 case 'stream':listener({event:'progress',text:'Brain 已接收请求，准备会话上下文。'});listener({event:'progress',text:'模型已开始推理（供应商事件已确认）。'});await new Promise(r=>setTimeout(r,350));listener({event:'delta',text:'## 合成回答\n'});listener({event:'delta',text:'**已完成**。'});msgs=[{role:'user',content:p.message},{role:'assistant',content:'## 合成回答\n**已完成**。'}];return {complete:true,answer:msgs[1].content,usage:{total_tokens:7},turn_metrics:{prompt_tokens:4,completion_tokens:3,cached_tokens:1,cache_hit_rate:25}}
 case 'new_task':tasks=[{id,title:p.instruction,status:'succeeded'}];return id
 case 'task':return {task_id:id,instruction:tasks[0].title,status:'succeeded',result:'模拟任务成功',steps:[],activity608:{items:[]}}
 case 'schedules':return schedules
 case 'new_schedule':schedules=[{id,instruction:p.instruction,status:'scheduled',due_at:Date.now()/1000}];return {id}
 case 'cancel_schedule':schedules[0].status='cancelled';return {}
 case 'notes':return notes
 case 'new_note':notes=[{id,title:p.title,content:p.content}];return {id}
 case 'note':return notes[0]
 default:throw Error(method)
 } }}
 })
 await p.goto('http://127.0.0.1:'+server.address().port+'/')
 await p.getByLabel('账号').fill('tester');await p.getByLabel('密码').fill('test-password')
 await p.getByRole('button',{name:'登录',exact:true}).click()
 await p.getByText('今天想完成什么？').waitFor()
 await p.getByRole('button',{name:'选择分组',exact:true}).click()
 await p.getByRole('button',{name:'新建分组',exact:true}).click()
 await p.getByPlaceholder('分组名称').fill('研究项目')
 await p.getByRole('button',{name:'保存',exact:true}).click()
 await p.getByLabel('选择模型').selectOption('qwen')
 await p.locator('.group-select').getByText('研究项目').waitFor()
 if(process.env.SCREENSHOT)await p.screenshot({path:process.env.SCREENSHOT})
 await p.getByPlaceholder('输入消息，或附加文本资料…').fill('测试对话')
 await p.getByTitle('发送消息').click();await p.locator('.live-progress[open]').getByText('模型已开始推理（供应商事件已确认）。',{exact:true}).waitFor();if(process.env.PROGRESS_SCREENSHOT)await p.screenshot({path:process.env.PROGRESS_SCREENSHOT});await p.getByText('合成回答',{exact:true}).waitFor();await p.getByText('缓存命中 25%',{exact:false}).waitFor();await p.locator('.turn-metrics').getByText('缓存 25% · 1/4').waitFor();await p.locator('.live-progress summary').click();await p.locator('.live-progress').getByText('Brain 已接收请求，准备会话上下文。',{exact:true}).waitFor()
 await p.getByRole('button',{name:/执行轨迹/}).click();await p.getByText('Brain 确认回答完整并已保存').waitFor();await p.locator('.chat-tabs').getByRole('button',{name:'对话',exact:true}).click()
 await p.getByRole('button',{name:'协作任务',exact:true}).click()
 await p.getByPlaceholder('描述你需要完成的任务…').fill('测试协作');await p.getByRole('button',{name:'创建任务',exact:true}).click();await p.getByText('模拟任务成功').waitFor()
 await p.getByRole('button',{name:'能力中心',exact:true}).click();await p.getByText('通用专家',{exact:true}).waitFor();await p.getByLabel('搜索能力').fill('化工');await p.getByRole('button',{name:'化工行业专家',exact:true}).click();await p.getByRole('dialog').getByText('产业研究').first().waitFor();await p.getByTitle('关闭详情').click();await p.getByRole('button',{name:/专家团队/}).click();await p.getByRole('button',{name:'协作专家团'}).click();await p.getByRole('dialog').getByText('化工行业专家').waitFor();await p.getByTitle('关闭详情').click();await p.getByRole('button',{name:/连接器/}).click();await p.getByText('尚未实现',{exact:true}).first().waitFor();for(const name of ['飞书','钉钉','企业微信']){const img=p.getByAltText(name+' 品牌标识',{exact:true});await img.waitFor();assert.equal(await img.evaluate(e=>e.complete&&e.naturalWidth>0),true);}await p.getByRole('button',{name:'外部 MCP'}).click();assert.equal(await p.getByRole('dialog').getByRole('button',{name:'用于任务'}).count(),0);await p.getByTitle('关闭详情').click();await p.locator('.ability-tabs button').first().click();if(process.env.CATALOG_SCREENSHOT)await p.screenshot({path:process.env.CATALOG_SCREENSHOT})
 await p.getByRole('button',{name:'模型配置',exact:true}).click();await p.getByText('新增个人模型').waitFor();await p.getByRole('button',{name:'自动化',exact:true}).click();await p.getByPlaceholder('任务指令').fill('测试调度');await p.getByRole('button',{name:'创建定时任务'}).click();await p.getByText('测试调度',{exact:true}).waitFor()
 await p.getByRole('button',{name:'资料库',exact:true}).click();await p.getByPlaceholder('标题',{exact:true}).fill('测试知识');await p.getByPlaceholder('正文',{exact:true}).fill('合成正文');await p.getByRole('button',{name:'保存资料'}).click();await p.getByRole('button',{name:'测试知识'}).click();await p.getByText('合成正文').waitFor()
 await p.getByTitle('退出账号').click();await p.getByText('登录你的空间').waitFor()
 assert.deepEqual(errors,[])
 console.log('UI smoke: login, stream, live trace, task, catalog search/detail/team/status, schedule, library, logout PASS')
 }finally{await b.close();server.close()}
})().catch(e=>{console.error(e);process.exit(1)})
