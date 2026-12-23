// @ts-nocheck
import React from "react"
function Documents076({data,selected,setSelected,busy,canAttach,library,currentFiles,run,onData,onImport,onMemory,onDelete}){
 const [open,setOpen]=React.useState(false),[query,setQuery]=React.useState('')
 const h=React.createElement,items=data?.items||[],shown=items.filter(x=>x.name.toLowerCase().includes(query.toLowerCase()))
 const toggle=id=>setSelected(old=>old.includes(id)?old.filter(x=>x!==id):old.length>=8?old:[...old,id])
 const button=(label,action,disabled=false,cls='outline')=>h('button',{type:'button',className:cls,disabled:busy||disabled,onClick:action},label)
 return h('div',{className:'docs076 '+(library?'docs076-library':'')},
  h('div',{className:'docs076-toolbar'},
   button(library?'导入本地文件':'+ 附加文件',()=>onImport(canAttach),!library&&!canAttach,'primary'),
   !library&&button((open?'收起':'从资料库选择')+' · '+items.length,()=>setOpen(!open)),
   h('span',{className:'docs076-selected',title:items.filter(x=>selected.includes(x.id)).map(x=>x.name).join('、')},selected.length?'已选 '+selected.length+' 份：'+items.filter(x=>selected.includes(x.id)).map(x=>x.name).join('、'):'未选文件'),
   !!selected.length&&button('清除选择',()=>setSelected([])),
   h('label',{className:'docs076-memory',title:'从当前账号的相关历史对话、任务与显式记忆检索节选；不自动检索文档正文'},h('input',{type:'checkbox',checked:data?.memory!==false,disabled:busy||!data,onChange:e=>onMemory(e.target.checked)}),' 跨对话 / 任务记忆')),
  !!currentFiles?.length&&h('small',{className:'docs076-location muted'},'本轮已引用：'+currentFiles.join('、')),
  h('small',{className:'muted'},library?'原件仅保存在本机；导入不发送模型。': '选中的文字节选在发送时进入 Brain / 模型；任务联网仅检索公开主题或主体标识，不发送附件正文；普通对话附加资料时仍须关闭联网。'),
  (open||library)&&h('div',{className:'docs076-list'},
   h('div',{className:'docs076-toolbar'},h('input',{className:'field-text',placeholder:'搜索本地文件名',value:query,onChange:e=>setQuery(e.target.value)}),button('刷新',()=>run(async()=>onData(await window.tongyu.call('documents076')))),library&&button('打开保存位置',()=>run(async()=>{await window.tongyu.tools('open_documents076')}))),
   !shown.length&&h('p',{className:'muted'},'没有匹配资料，点击导入文件。'),
   shown.map(x=>h('div',{className:'docs076-row',key:x.id},
     !library&&h('input',{type:'checkbox',checked:selected.includes(x.id),disabled:busy||!canAttach||!x.readable||(!selected.includes(x.id)&&selected.length>=8),onChange:()=>toggle(x.id),'aria-label':'选择 '+x.name}),
     h('div',{className:'docs076-file'},h('strong',null,x.name),h('small',{className:'muted'},(x.bytes/1024).toFixed(1)+' KiB · '+x.status)),
     library&&button('删除本地副本',()=>{if(window.confirm('删除资料库中的原件副本和文字索引？源文件及已发送的历史记录不会删除。'))onDelete(x.id)}))),
   h('small',{className:'docs076-location muted'},'保存位置：'+(data?.directory||'登录后读取'))))
}
export default Documents076
