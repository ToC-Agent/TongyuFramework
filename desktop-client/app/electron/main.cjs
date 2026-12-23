const {app,BrowserWindow,ipcMain,dialog,protocol,net,Menu,shell} = require('electron')
const {spawn,spawnSync} = require('node:child_process')
const {existsSync,readFileSync} = require('node:fs')
const path = require('node:path')
const readline = require('node:readline')
const {pathToFileURL}=require('node:url')
protocol.registerSchemesAsPrivileged([{scheme:'tongyu',privileges:{standard:true,secure:true,supportFetchAPI:true}}])
const {randomUUID} = require('node:crypto')
let studio, window, child, inflight=null
const root=path.resolve(__dirname,'../..'), desktop=path.join(root,'desktop')
const methods=new Set(['documents076','delete_document076','memory076','session_metrics','workspace_state','group_create','group_rename','group_bind','studio','lake','retry','memory','groups','remove','tick','context','context_save','expert','health','login','register','logout','sessions','history','new_session','stream','tasks','task','new_task','followup_task','cancel_task','pause_task','resume_task','agents','capabilities','schedules','new_schedule','cancel_schedule','notes','new_note','note','memories','delete_history'])
function pythonEnv(){const env={...process.env,PYTHONIOENCODING:'utf-8',PYTHONUTF8:'1'};for(const k of Object.keys(env))if(['PYTHONHOME','PYTHONPATH','PYTHONOPTIMIZE','ELECTRON_RUN_AS_NODE'].includes(k.toUpperCase()))delete env[k];return env}
function python(){
 const exe=path.join(root,'python_env',process.platform==='win32'?'Scripts/python.exe':'bin/python')
 if(!existsSync(exe))throw Error('独立无界面 Python 环境缺失，请重新执行 V0.7.4 升级。')
 const r=spawnSync(exe,['-c','import sys,httpx,importlib.util;assert sys.version_info[:2]==(3,11);assert importlib.util.find_spec("PySide6") is None'],{env:pythonEnv(),cwd:path.join(root,'desktop'),windowsHide:true,encoding:'utf8',timeout:10000})
 if(r.status!==0)throw Error('独立 Python 环境检查失败：'+(r.error?.code||r.stderr||r.status))
 return [exe,[]]
}
function stop(message){
 if(inflight){inflight.reject(new Error(message));inflight=null}
}
function startBridge(){
 if(child)return
 const [exe,args]=python()
 const proc=spawn(exe,[...args,'-u',path.join(__dirname,'..','bridge.py')],{cwd:desktop,windowsHide:true,stdio:['pipe','pipe','pipe'],env:pythonEnv()})
 child=proc
 let startupError=''; proc.stderr.on('data',b=>{if(!inflight||inflight.method==='health')startupError=(startupError+b.toString()).slice(-2000)})
 readline.createInterface({input:proc.stdout}).on('line',line=>{
   if(child!==proc||!inflight)return
   try{
     const val=JSON.parse(line)
     if(val.approval){
       dialog.showMessageBox(window,{type:'warning',title:'飞书操作审批',message:String(val.title),detail:String(val.detail),buttons:['拒绝','确认此操作'],defaultId:0,cancelId:0}).then(r=>{if(child===proc)proc.stdin.write(JSON.stringify({nonce:val.approval,approved:r.response===1})+'\n')})
       return
     }
     if(val.id!==inflight.id)return
     if(val.event){if(window&&!window.isDestroyed())window.webContents.send('brain:event',val);return}
     const p=inflight;inflight=null
     if(val.ok)p.resolve(val.result);else p.reject(new Error(val.error||'操作失败'))
   }catch{stop('本地桥接响应异常');proc.kill()}
 })
 proc.on('error',err=>{if(child===proc){child=null;stop('Python 启动失败: '+err.code+'; '+exe+'; cwd='+desktop)}})
 proc.on('exit',(code)=>{if(child===proc){child=null;stop('本地桥接退出 '+code+'; '+exe+'; '+startupError)}})
 proc.stdin.on('error',()=>{if(child===proc)stop('本地桥接中断')})
}
function call(method,params={}){
 if(inflight)return Promise.reject(new Error('当前操作尚未完成，请稍候。'))
 startBridge()
 return new Promise((resolve,reject)=>{
   const id=randomUUID();inflight={id,resolve,reject,method}
   child.stdin.write(JSON.stringify({id,method,params})+'\n')
 })
}
function verify(e){if(!window||(e.sender!==window.webContents&&e.sender!==studio?.webContents)||e.senderFrame!==e.sender.mainFrame)throw Error('请求来源无效')}
ipcMain.handle('brain:call',(e,m,p)=>{verify(e);if(!methods.has(m))throw Error('不支持的操作');return call(m,p)})
ipcMain.handle('brain:attach',async(e,device=false)=>{
 verify(e)
 if(inflight)throw Error('请等待当前操作结束')
 const selected=await dialog.showOpenDialog(window,{properties:['openFile'],filters:[{name:'UTF-8 文本（≤64 KiB）',extensions:['txt','md','csv','json','log','py','yaml','yml','xml','ini','toml']}]})
 if(selected.canceled)return null
 if(device){
   const confirm=await dialog.showMessageBox(window,{type:'question',buttons:['取消','确认发送'],defaultId:0,cancelId:0,message:'将此文件正文通过 Brain 临时设备上传？',detail:selected.filePaths[0]})
   if(confirm.response!==1)return null
 }
 return call(device?'device_read':'read_attachment',{path:selected.filePaths[0]})
})
ipcMain.handle('brain:tools',async(e,m,p={})=>{
 verify(e)
 if(m==='open'){
  if(studio){studio.focus();return}
  studio=new BrowserWindow({parent:window,modal:true,width:1170,height:840,backgroundColor:'#081321',title:'云梦泽 · 工作流中心',icon:path.join(__dirname,'../dist/assets/yunmengze.ico'),webPreferences:{preload:path.join(__dirname,'preload.cjs'),contextIsolation:true,nodeIntegration:false,sandbox:true}})
  studio.on('page-title-updated',e=>{e.preventDefault();studio?.setTitle('云梦泽 · 工作流中心')})
  studio.webContents.on('did-finish-load',()=>{if(studio&&!studio.isDestroyed())studio.webContents.insertCSS(readFileSync(path.join(__dirname,'../dist/assets/yunmengze-studio.css'),'utf8')).catch(()=>{})})
  studio.webContents.setWindowOpenHandler(()=>({action:'deny'}))
  studio.webContents.on('will-navigate',ev=>ev.preventDefault())
  studio.on('closed',()=>studio=null)
  await studio.loadURL('tongyu://local/studio.html');return
 }
 if(m==='open_documents076'){
  const data=await call('documents076');const error=await shell.openPath(data.directory);if(error)throw Error('无法打开本地资料目录');return true
 }
 if(m==='import_documents076'){
  if(inflight)throw Error('请等待当前操作结束')
  const r=await dialog.showOpenDialog(window,{properties:['openFile','multiSelections'],filters:[{name:'可分析文档',extensions:['pdf','docx','xlsx','pptx','txt','md','csv','json','log','py','yaml','yml','xml','ini','toml','tsv','html','css','js','ts','tex','sql','cpp','java','rs','go','ipynb']}]})
  return r.canceled?null:call(m,{paths:r.filePaths})
 }
 if(m==='folder'){
  const r=await dialog.showOpenDialog(window,{properties:['openDirectory']})
  return r.canceled?null:call(m,{path:r.filePaths[0]})
 }
 if(['export_data','export_trace'].includes(m)){
  const r=await dialog.showSaveDialog(window,{defaultPath:m==='export_data'?'Tongyu-data.jsonl':'Tongyu-trace.jsonl'})
  return r.canceled?null:call(m,{id:p.id,path:r.filePath})
 }
 if(['project','commit'].includes(m)){
  const r=await dialog.showMessageBox(window,{type:'question',message:m==='commit'?'确认应用所选修改？':'允许本次任务读取工作区并发送所需内容到 Brain？',detail:m==='commit'?String(p.key):String(p.root||'')+(p.feishu?' · 允许飞书读取，写入逐次确认':''),buttons:['取消','确认'],defaultId:0,cancelId:0})
  return r.response===1?call(m,p):null
 }
 throw Error('未知操作')
})
function create(){
 window=new BrowserWindow({width:1440,height:900,minWidth:900,minHeight:600,backgroundColor:'#081321',title:'云梦泽 · 数字员工工作台',icon:path.join(__dirname,'../dist/assets/yunmengze.ico'),webPreferences:{preload:path.join(__dirname,'preload.cjs'),contextIsolation:true,nodeIntegration:false,sandbox:true,webSecurity:true}})
 window.on('page-title-updated',e=>{e.preventDefault();window?.setTitle('云梦泽 · 数字员工工作台')})
 window.webContents.setWindowOpenHandler(()=>({action:'deny'}))
 window.webContents.on('will-navigate',event=>event.preventDefault())
 window.loadURL('tongyu://local/index.html')
}
if(!app.requestSingleInstanceLock()){app.quit()}else{
app.on('second-instance',()=>{if(window&&!window.isDestroyed()){if(window.isMinimized())window.restore();window.focus()}})
app.whenReady().then(()=>{
 protocol.handle('tongyu',request=>{
   const u=new URL(request.url)
   if(u.hostname!=='local'||u.search||request.method!=='GET'||!/^\/(index\.html|studio\.html|studio\.js|assets\/[a-zA-Z0-9_.-]+)$/.test(u.pathname))return new Response('Not found',{status:404})
   const file=path.join(__dirname,'..','dist',u.pathname.slice(1))
   if(!existsSync(file))return new Response('Not found',{status:404})
   return net.fetch(pathToFileURL(file).toString())
 })
 Menu.setApplicationMenu(null)
 create()
})
}
app.on('window-all-closed',()=>app.quit())
app.on('before-quit',()=>{if(child){child.kill();child=null}})
