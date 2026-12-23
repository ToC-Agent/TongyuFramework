const {contextBridge,ipcRenderer}=require('electron')
contextBridge.exposeInMainWorld('tongyu',{
 call:(method,params={})=>ipcRenderer.invoke('brain:call',method,params),
 attach:(device=false)=>ipcRenderer.invoke('brain:attach',device),
 tools:(m,p)=>ipcRenderer.invoke('brain:tools',m,p),
 onEvent:(callback)=>{const fn=(_,message)=>callback(message);ipcRenderer.on('brain:event',fn);return()=>ipcRenderer.removeListener('brain:event',fn)}
})
