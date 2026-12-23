"""Bounded project executor. Models can inspect and stage changes, never write
or run a shell without a separate local review. All paths are task scoped.
"""
import hashlib
import json
import os
import stat
import tempfile
from collections import Counter
import re
from pathlib import Path
from dataclasses import dataclass
from .api import BrainError, _id
from .feishu_cli import FeishuDiagnostic
from .workspace import (safe_root,relative_path,target_path,read_bytes,extract_document,
    FolderScan,auto_excluded,CODE_SUFFIXES,READ_SUFFIXES,TEXT_SUFFIXES,MAX_FILE_BYTES,MAX_TEXT_BYTES,
    MAX_WRITE_BYTES,MAX_SCAN_ENTRIES,MAX_SCAN_DEPTH,FileSnapshot,RunContext,Edit,apply_edit,sha)
from .executor import _plain_path
from . import fileops609 as fs609
from . import docx610

MAX_READ=512*1024
MAX_CHUNK=6500
MAX_STAGED=24
# Best effort, not a comprehensive DLP scanner. Never disclose known secrets.
SECRET=re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----|(?im:^[ \t]*(?:[A-Z_]*(?:API_KEY|TOKEN|SECRET|PASSWORD)|api_key|access_token|client_secret|password)[ \t]*[:=][ \t]*[\"\']?[A-Za-z0-9_./+@=-]{12,})')


def require(condition,message):
    if not condition:raise BrainError(message)


def clean_text(s):
    require(isinstance(s,str) and '\x00' not in s and not SECRET.search(s),'拒绝二进制或疑似凭据内容。')
    return s


def offset(n):
    require(type(n) is int and 0<=n<=2_000_000,'无效偏移。');return n


def excluded(name):
    # Dataset loader source belongs to the project, unlike data payloads.
    return auto_excluded(name) and name.casefold() not in {'dataset','datasets'}

def relpath(p):
    p=relative_path(p)
    require(not any(excluded(x) for x in p.parts),'排除目录或凭据路径。')
    if any(x.casefold() in {'dataset','datasets'} for x in p.parts[:-1]):
        require(p.suffix.lower() in CODE_SUFFIXES- {'.ipynb'},'数据集目录仅允许源码，不读取样本数据。')
    require(p.suffix.lower() in READ_SUFFIXES and p.suffix.lower()!='.log','不支持的文件类型。')
    return p.as_posix()

def discover(root):
    root=safe_root(root);pending=[(root,0)];files=[];counts=Counter();seen=0;limited=False
    while pending and seen<MAX_SCAN_ENTRIES:
        folder,depth=pending.pop()
        try:
            _plain_path(folder)
            with os.scandir(folder) as entries:
                for e in entries:
                    if seen>=MAX_SCAN_ENTRIES:limited=True;break
                    seen+=1
                    if excluded(e.name):counts['excluded']+=1;continue
                    try:
                        st=e.stat(follow_symlinks=False);attributes=getattr(st,'st_file_attributes',0)
                        if stat.S_ISLNK(st.st_mode) or attributes&0x402:counts['link_or_hidden']+=1;continue
                        rel=Path(e.path).relative_to(root).as_posix();relative_path(rel)
                        if stat.S_ISDIR(st.st_mode):
                            if depth<MAX_SCAN_DEPTH:pending.append((Path(e.path),depth+1))
                            else:limited=True;counts['depth_limit']+=1
                        elif stat.S_ISREG(st.st_mode) and st.st_nlink==1:
                            try:files.append(relpath(rel))
                            except BrainError:counts['excluded_or_unsupported']+=1
                        else:counts['unsupported']+=1
                    except (OSError,BrainError,ValueError):counts['unavailable']+=1
        except (OSError,BrainError):counts['unavailable']+=1
    return FolderScan(tuple(sorted(files)),dict(counts),limited or bool(pending) or seen>=MAX_SCAN_ENTRIES)

@dataclass
class Stage:
    path:str
    original:FileSnapshot|None
    text:str


class ProjectTools:
    def __init__(self,group,selected,edit,feishu=None):
        self.group=dict(group) if group else None
        self.root=safe_root(group['root']) if group else None
        self.selected={relpath(x) for x in selected}
        self.edit=bool(edit and group);self.feishu=feishu
        self.stages={};self.reads={};self.results={};self.calls=0;self.last='';self.scan=None
        self.successful_reads=set();self.operations={}
        if self.root and self.selected:
            for rel in self.selected:target_path(self.root,rel)

    def names(self):
        require(self.root is not None,'未授权本地目录。')
        if self.scan is None:self.scan=FolderScan(tuple(self.selected),{},False) if self.selected else discover(self.root)
        return sorted((set(self.scan.candidates) if not self.selected else self.selected)|set(self.stages))

    def scoped(self,rel,creating=False):
        require(self.root is not None,'未授权本地目录。')
        rel=relpath(rel)
        require(not self.selected or rel in self.selected or rel in self.stages,'超出手动文件授权范围。')
        if creating:require(not self.selected,'手动文件范围不允许创建新文件。')
        p=target_path(self.root,rel,existing=not creating and not (rel in self.stages and self.stages[rel].original is None))
        for item in (p,*p.parents):
            if item==self.root:break
            if os.path.lexists(item):
                st=item.lstat();require(not getattr(st,'st_file_attributes',0)&0x2,'拒绝隐藏文件或目录。')
                if item==p:require(st.st_nlink==1,'拒绝硬链接文件。')
        return rel

    def content(self,rel):
        rel=self.scoped(rel)
        if rel in self.stages:return self.stages[rel].text,None
        ext=Path(rel).suffix.lower(); data=read_bytes(self.root,rel,MAX_READ if ext in TEXT_SUFFIXES else MAX_FILE_BYTES)
        text=clean_text(extract_document(rel,data));require(len(text)<=1_000_000,'提取内容超限。')
        return text,data

    def list_files(self,path,start):
        start=offset(start); names=self.names()
        if path!='.':
            p=relative_path(path);require(not any(excluded(x) for x in p.parts),'排除目录。');prefix=p.as_posix()+'/';names=[n for n in names if n.startswith(prefix)]
        page=names[start:start+60]
        # Unicode long paths can overflow the response cap; cap actual JSON.
        while len(json.dumps(page,ensure_ascii=False))>10000:page.pop()
        return {'files':page,'total':len(names),'next_offset':start+len(page) if start+len(page)<len(names) else None,'scan_limited':self.scan.limited,'excluded_counts':self.scan.skipped,'scope':'selected' if self.selected else 'folder'}

    def search(self,query,path,start):
        require(isinstance(query,str) and 1<=len(query)<=160,'搜索词长度无效。')
        start=offset(start);names=self.names()
        if path!='.':
            p=relative_path(path);require(not any(excluded(x) for x in p.parts),'排除目录。');prefix=p.as_posix()+'/';names=[n for n in names if n.startswith(prefix)]
        found=[];errors=0;end=start;skipped=0;diagnostics=[]
        # One page searches at most 40 files, 512 KiB each. No regex execution.
        for rel in names[start:start+40]:
            if Path(rel).suffix.lower() in TEXT_SUFFIXES:
                try:
                    text,_=self.content(rel)
                    for lineno,line in enumerate(text.splitlines(),1):
                        if query.casefold() in line.casefold():
                            found.append({'path':rel,'line':lineno,'excerpt':line[:260]});break
                except (BrainError,OSError,UnicodeError):errors+=1
            elif Path(rel).suffix.lower()=='.docx':
                try:
                    rel=self.scoped(rel)
                    result=docx610.scan(target_path(self.root,rel),query=query)
                    for match in result['matches']:
                        found.append({'path':rel,'line':match['paragraph'],'offset':match['offset'],'excerpt':match['excerpt'],'format':'docx_body'})
                except docx610.DocumentReadError as exc:
                    errors+=1
                    if len(diagnostics)<5:diagnostics.append({'path':rel,'code':exc.code})
                except (BrainError,OSError,UnicodeError):errors+=1
            else:skipped+=1
            end+=1
            if len(json.dumps(found,ensure_ascii=False))>8500:break
        return {'matches':found,'next_offset':end if end<len(names) else None,'scanned':end-start,'unreadable':errors,'eligible':sum(Path(n).suffix.lower() in TEXT_SUFFIXES or Path(n).suffix.lower()=='.docx' for n in names),'skipped_unsupported':skipped,'read_errors':diagnostics,'scan_limited':self.scan.limited}

    def read_docx(self,rel,start):
        # Same authorized-path rules as the ordinary reader. No raw ZIP/media load.
        rel=self.scoped(rel)
        result=docx610.scan(target_path(self.root,rel),start)
        result.pop('matches',None)
        if start and rel in self.reads and self.reads[rel]!=result['digest']:
            raise docx610.DocumentReadError('docx_changed','文档正文已发生变化，请从 offset=0 重新读取。')
        if result['text'].strip():self.successful_reads.add(rel)
        self.reads[rel]=result['digest']
        return {'path':rel,**result,'staged':False,'editable':False}

    def read(self,path,start):
        rel=self.scoped(path)
        if Path(rel).suffix.lower()=='.docx':return self.read_docx(rel,start)
        start=offset(start);text,data=self.content(rel)
        require(start<=len(text),'读取偏移超出文件。')
        digest=sha(text.encode('utf-8'));end=min(len(text),start+MAX_CHUNK)
        while len(json.dumps(text[start:end],ensure_ascii=False))>11000:end=start+(end-start)//2
        self.successful_reads.add(rel);self.reads[rel]=digest
        return {'path':rel,'text':text[start:end],'offset':start,'next_offset':end if end<len(text) else None,'total_chars':len(text),'digest':digest,'staged':rel in self.stages,'editable':self.edit and Path(rel).suffix.lower() in TEXT_SUFFIXES and (rel in self.stages or data is not None and len(data)<=MAX_TEXT_BYTES)}

    def no_operation_conflict(self,rel):
        require(not any(rel==p or rel.startswith(p+"/") or p.startswith(rel+"/") for op in self.operations.values() for p in (op.source,op.dest) if p),"存在冲突的待审核操作。")

    def replace(self,path,digest,old,new):
        require(self.edit,'当前任务仅分析。');rel=self.scoped(path);self.no_operation_conflict(rel)
        require(Path(rel).suffix.lower() in TEXT_SUFFIXES,'Office/PDF 原格式修改未接入。')
        require(isinstance(old,str) and old and isinstance(new,str),'无效替换文本。')
        current,raw=self.content(rel);current_digest=sha(current.encode('utf-8'))
        require(self.reads.get(rel)==digest==current_digest,'必须先读取当前版本；文件或暂存内容已变化。')
        require(current.count(old)==1,'旧文本必须精确且唯一匹配。')
        updated=clean_text(current.replace(old,new,1));require(updated.strip() and len(updated.encode())<=MAX_WRITE_BYTES,'修改结果为空或超限。')
        if rel not in self.stages:
            require(len(self.stages)<MAX_STAGED and raw is not None and len(raw)<=MAX_TEXT_BYTES,'暂存数量或原文件超过安全上限。')
            original=FileSnapshot(rel,sha(raw),current,True,True)
        else:original=self.stages[rel].original
        if Path(rel).suffix.lower()=='.json':json.loads(updated)
        self.stages[rel]=Stage(rel,original,updated);self.reads.pop(rel,None)
        return {'path':rel,'status':'staged_not_written','digest':sha(updated.encode()),'next':'read again before another edit'}

    def create(self,path,content):
        require(self.edit,'当前任务仅分析。');rel=self.scoped(path,creating=True);self.no_operation_conflict(rel)
        require(Path(rel).suffix.lower() in TEXT_SUFFIXES,'只允许暂存新文本文件。')
        p=target_path(self.root,rel,existing=False)
        require(not os.path.lexists(p) and rel not in self.stages and len(self.stages)<MAX_STAGED,'目标已存在或暂存数量超限。')
        content=clean_text(content);require(content.strip() and len(content.encode())<=MAX_WRITE_BYTES,'新内容为空或超限。')
        if p.suffix.lower()=='.json':json.loads(content)
        self.stages[rel]=Stage(rel,None,content)
        return {'path':rel,'status':'staged_not_written','digest':sha(content.encode())}

    def transfer_feishu(self,tool,args):
        # Transfer only ordinary supported files inside an explicitly authorized group.
        # Copy to a fresh private CLI cwd; never allow model-controlled CLI paths.
        from .feishu_cli import tool_args
        tool_args(tool,args)
        upload=tool=='feishu.drive_upload'
        rel=self.scoped(args['path'],creating=not upload)
        if not upload:require(self.edit,'下载到本地需开启工作区修改权限。')
        with tempfile.TemporaryDirectory(prefix='tongyu-transfer-') as td:
            tmp=Path(td)
            if upload:
                require(rel not in self.stages,'先应用暂存修改，再上传实际文件。')
                data=read_bytes(self.root,rel,MAX_FILE_BYTES)
                # Reject known secrets in supported text and extractable documents.
                clean_text(extract_document(rel,data));(tmp/'upload.bin').write_bytes(data)
            else:
                p=target_path(self.root,rel,existing=False);require(not os.path.lexists(p),'目标已存在，拒绝覆盖。')
            result=self.feishu.execute(tool,args,private_dir=tmp)
            if not upload:
                f=tmp/'download.bin';require(f.is_file() and not f.is_symlink() and f.stat().st_size<=MAX_FILE_BYTES,'下载产物不存在或超限。')
                data=f.read_bytes();require(len(data)<=MAX_FILE_BYTES,'下载产物超限。')
                p=target_path(self.root,self.scoped(rel,creating=True),existing=False)
                fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0),0o600)
                with os.fdopen(fd,'wb') as out:out.write(data);out.flush();os.fsync(out.fileno())
                self.scan=None;result={**result,'saved_relative_path':rel,'bytes':len(data)}
            return result

    def execute(self,command):
        cid=_id(command['command_id']);tool=command['tool'];args=command['args']
        fingerprint=sha(json.dumps([tool,args],sort_keys=True,ensure_ascii=False).encode())
        if cid in self.results:
            fp,result=self.results[cid];require(fp==fingerprint,'命令 ID 重用且内容不一致。');return result
        self.calls+=1;self.last=tool
        try:
            require(self.calls<=80 and isinstance(args,dict),'超过工具调用上限。')
            if tool.startswith('feishu.'):
                require(self.feishu is not None,'本次未授权飞书。');data=self.transfer_feishu(tool,args) if tool in ('feishu.drive_upload','feishu.drive_download') else self.feishu.execute(tool,args)
            else:
                func={'workspace.list':self.list_files,'workspace.search':self.search,'workspace.read':self.read,'workspace.replace':self.replace,'workspace.create':self.create,
                      'workspace.copy':lambda path,destination:fs609.stage_file(self,'copy',path,destination),
                      'workspace.move':lambda path,destination:fs609.stage_file(self,'move',path,destination),
                      'workspace.delete':lambda path:fs609.stage_file(self,'delete',path),
                      'workspace.mkdir':lambda path:fs609.stage_dir(self,'mkdir',path),
                      'workspace.rmdir':lambda path:fs609.stage_dir(self,'rmdir',path),
                      'workspace.directories':lambda start:fs609.list_dirs(self,start),
                      'workspace.read_page':lambda path,page,start:fs609.read_page(self,path,page,start),
                      'workspace.table_stats':lambda path,column,sheet:fs609.table_stats(self,path,column,sheet),
                      'workspace.office_edit':lambda path,operation:fs609.office_change(self,path,operation),
                      'workspace.office_create':lambda path,spec:fs609.office_create(self,path,spec)}.get(tool)
                require(func is not None,'未知工具，拒绝执行。')
                # Map protocol offset to implementation parameter.
                kwargs=dict(args)
                if 'offset' in kwargs:kwargs['start']=kwargs.pop('offset')
                data=func(**kwargs)
            result={'command_id':cid,'ok':True,'output':json.dumps(data,ensure_ascii=False)}
            require(len(result['output'])<=14000,'工具输出过长，请缩小范围。')
        except docx610.DocumentReadError as exc:
            result={'command_id':cid,'ok':False,'output':json.dumps({'diagnostic':{'category':'validation','document_code':exc.code,**exc.metadata},'message':str(exc)},ensure_ascii=False)}
        except FeishuDiagnostic as exc:
            result={'command_id':cid,'ok':False,'output':json.dumps({'diagnostic':exc.diagnostic,'message':str(exc)[:300]},ensure_ascii=False)}
        except (BrainError,OSError,TypeError,ValueError,KeyError,UnicodeError) as exc:
            result={'command_id':cid,'ok':False,'output':str(exc)[:350] if isinstance(exc,BrainError) else 'Tool failed: '+type(exc).__name__}
        except ImportError:
            result={'command_id':cid,'ok':False,'output':'缺少文档处理库；请运行 RC6.3 的 install_document_support.ps1。'}
        except Exception as exc:
            result={'command_id':cid,'ok':False,'output':'Tool failed: '+type(exc).__name__}
        self.results[cid]=(fingerprint,result)
        return result

    def apply(self,rel,backup_dir):
        require(self.edit and rel in self.stages,'无待确认修改。');stage=self.stages[rel]
        self.scoped(rel,creating=stage.original is None)
        clean_text(stage.text);require(len(stage.text.encode())<=MAX_WRITE_BYTES,'内容超限。')
        if stage.original:
            ctx=RunContext(self.group['id'],self.root,self.group['name'],(stage.original,),True,'')
            backup=apply_edit(ctx,Edit(stage.original,stage.text),backup_dir)
        else:
            p=target_path(self.root,rel,existing=False);require(not os.path.lexists(p),'目标已存在，拒绝覆盖。')
            fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0),0o600)
            try:
                with os.fdopen(fd,'wb') as f:f.write(stage.text.encode());f.flush();os.fsync(f.fileno())
            except OSError:
                raise BrainError('创建写入失败；可能留下部分新文件，请检查，不自动覆盖。') from None
            backup=None
        del self.stages[rel]
        return backup
