"""Task-scoped file operations. Every mutation is staged and explicitly approved locally.
No model-controlled shell, recursive removal, absolute path or overwrite of new destinations.
The local directory must not be concurrently controlled by an untrusted process.
"""
from dataclasses import dataclass
from pathlib import Path
import csv
import io
import json
import math
import os
import shutil
import stat
import tempfile
import uuid
from .api import BrainError
from .executor import _plain_path
from .workspace import relative_path, safe_root, target_path, read_bytes, sha, check_zip

MAX_BINARY = 64 * 1024 * 1024
MAX_OFFICE = 32 * 1024 * 1024
MAX_OPS = 24
OFFICE = {'.docx','.xlsx','.pptx'}

@dataclass
class Operation:
    kind: str
    source: str | None
    dest: str | None
    digest: str | None
    preview: str
    data: bytes | None = None


def guard(ok, message):
    if not ok: raise BrainError(message)


def safe_rel(owner, value, *, existing=True, directory=False):
    from .project_tools import excluded
    guard(owner.root is not None,'没有授权工作区。');root=safe_root(owner.root)
    rel=relative_path(value)
    guard(not any(excluded(p) for p in rel.parts),'拒绝排除目录、隐藏文件和凭据路径。')
    key=rel.as_posix()
    guard(not owner.selected or (existing and not directory and key in owner.selected),'超出手动选择的文件范围。需要完整目录授权。')
    path=root.joinpath(*rel.parts)
    try:
        parent=_plain_path(path.parent)
        guard(parent.is_relative_to(root) and parent.is_dir(),'父目录必须存在且位于工作区内。')
        for p in (parent,*parent.parents):
            if p==root: break
            guard(not getattr(p.lstat(),'st_file_attributes',0)&2,'拒绝隐藏目录。')
        if existing:
            actual=_plain_path(path); info=actual.lstat()
            guard(actual.is_relative_to(root) and not getattr(info,'st_file_attributes',0)&2,'拒绝隐藏或越界目标。')
            guard(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink==1,'仅允许普通文件或明确的普通目录。')
        else: guard(not os.path.lexists(path),'目标已存在，不允许覆盖。')
    except OSError as exc: raise BrainError('路径不存在或不可安全访问。') from exc
    return key,path


def file_hash(path):
    h=__import__('hashlib').sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def pending(owner, kind, source=None, dest=None, digest=None, preview='', data=None):
    guard(owner.edit,'当前任务仅分析。')
    guard(len(owner.operations)+len(owner.stages)<MAX_OPS,'暂存操作达到安全上限。')
    def overlaps(a,b):return a==b or a.startswith(b+'/') or b.startswith(a+'/')
    targets=[x for x in (source,dest) if x]
    existing=list(owner.stages)+[p for op in owner.operations.values() for p in (op.source,op.dest) if p]
    guard(not any(overlaps(a,b) for a in targets for b in existing),'与其他待审核操作冲突；请分批执行。')
    ident=uuid.uuid4().hex
    owner.operations[ident]=Operation(kind,source,dest,digest,preview,data)
    return {'operation_id':ident,'operation':kind,'source':source,'destination':dest,'status':'staged_not_written','preview':preview[:400]}


def stage_file(owner,kind,path,destination=None):
    guard(owner.edit,'当前任务仅分析。')
    src,p=safe_rel(owner,path)
    guard(p.stat().st_size<=MAX_BINARY,'文件超过 64 MiB 单次变更安全上限。')
    dst=None
    if kind in ('copy','move'):
        dst,_=safe_rel(owner,destination,existing=False)
    digest=file_hash(p)
    return pending(owner,kind,src,dst,digest,f'{kind}: {src}'+(f' -> {dst}' if dst else '')+f'\n原文件大小：{p.stat().st_size} bytes\n待本地人工确认；删除/移动前保留恢复副本。')


def stage_dir(owner,kind,path):
    guard(owner.edit and not owner.selected,'需要完整目录的修改授权。')
    key,p=safe_rel(owner,path,existing=kind=='rmdir',directory=True)
    if kind=='rmdir':guard(not any(p.iterdir()),'仅允许删除空目录，不能递归删除。')
    return pending(owner,kind,key if kind=='rmdir' else None,key if kind=='mkdir' else None,None,f'{kind}: {key}\n仅在本地确认后执行。')


def list_dirs(owner,offset=0):
    guard(type(offset) is int and offset>=0,'无效偏移。')
    guard(owner.root is not None,'没有工作区。')
    if owner.selected:return {'directories':[],'scope':'selected','next_offset':None}
    from .project_tools import excluded
    names=[];visited=0;limited=False
    for root,dirs,files in os.walk(owner.root,followlinks=False):
        dirs[:]=[n for n in sorted(dirs) if not excluded(n) and not n.startswith('.')]
        for n in list(dirs):
            p=Path(root)/n;visited+=1
            if visited>5000:limited=True;break
            try:
                rel=p.relative_to(owner.root).as_posix();safe_rel(owner,rel,directory=True);names.append(rel)
            except (BrainError,OSError):dirs.remove(n)
        if limited:break
    names.sort();page=names[offset:offset+50]
    while page and len(json.dumps(page,ensure_ascii=False))>10000:page.pop()
    return {'directories':page,'next_offset':offset+len(page) if offset+len(page)<len(names) else None,'scan_limited':limited}


def raw_office(owner,path):
    from .project_tools import relpath
    path=relpath(path);key,p=safe_rel(owner,path)
    guard(p.suffix.lower() in OFFICE,'只支持 DOCX/XLSX/PPTX。')
    data=read_bytes(owner.root,key,MAX_OFFICE);check_zip(data)
    return key,p,data


def office_change(owner,path,operation):
    guard(owner.edit and isinstance(operation,dict),'无效的 Office 修改。')
    from .project_tools import clean_text
    key,p,raw=raw_office(owner,path);ext=p.suffix.lower();out=io.BytesIO()
    old=operation.get('old');new=operation.get('new')
    if ext=='.xlsx':
        from openpyxl import load_workbook
        import re
        guard(set(operation)=={'sheet','cell','old','new'},'Excel 参数为 sheet, cell, old, new。')
        cell=operation['cell'];guard(isinstance(cell,str) and re.fullmatch(r'[A-Z]{1,3}[1-9][0-9]{0,6}',cell),'单元格地址无效。')
        guard(new is None or type(new) in (int,float,bool,str),'仅支持普通单元格值。')
        if isinstance(new,str):
            clean_text(new);guard(len(new)<=32767 and (not new.startswith('=') or not re.search(r'(?i)\[|\]|https?:|\b(?:WEBSERVICE|HYPERLINK|RTD|DDE)\s*\(|\|',new)),'拒绝外部链接或不安全公式。')
        if type(new) is float:guard(math.isfinite(new),'非有限数值。')
        wb=load_workbook(io.BytesIO(raw),keep_links=False)
        try:
            guard(operation['sheet'] in wb.sheetnames,'工作表不存在。');c=wb[operation['sheet']][cell]
            guard(c.value==old and type(c.value)==type(old),'旧单元格值不匹配。');c.value=new;wb.save(out)
        finally:wb.close()
    elif ext=='.docx':
        from docx import Document
        guard(set(operation)=={'old','new'} and isinstance(old,str) and old and isinstance(new,str),'Word 参数为 old, new。');clean_text(new)
        doc=Document(io.BytesIO(raw));runs=[r for para in doc.paragraphs for r in para.runs]
        for t in doc.tables:
            for row in t.rows:
                for c in row.cells:
                    runs.extend(r for para in c.paragraphs for r in para.runs)
        # Merged cells may return the same XML run multiple times.
        runs=list({r._r:r for r in runs}.values());matches=[r for r in runs if old in r.text]
        guard(sum(r.text.count(old) for r in matches)==1,'旧文本必须在单个文本 run 中唯一出现。')
        matches[0].text=matches[0].text.replace(old,new,1);doc.save(out)
    else:
        from pptx import Presentation
        guard(set(operation)=={'slide','old','new'} and type(operation['slide']) is int and isinstance(old,str) and old and isinstance(new,str),'PPT 参数为 slide(从1开始), old, new。');clean_text(new)
        prs=Presentation(io.BytesIO(raw));i=operation['slide'];guard(1<=i<=len(prs.slides),'幻灯片不存在。')
        runs=[r for sh in prs.slides[i-1].shapes if sh.has_text_frame for para in sh.text_frame.paragraphs for r in para.runs]
        matches=[r for r in runs if old in r.text];guard(sum(r.text.count(old) for r in matches)==1,'旧文本必须在单个文本 run 中唯一出现。')
        matches[0].text=matches[0].text.replace(old,new,1);prs.save(out)
    data=out.getvalue();guard(len(data)<=MAX_OFFICE,'修改后 Office 文件过大。')
    return pending(owner,'office_edit',key,None,sha(raw),json.dumps(operation,ensure_ascii=False,default=str)+'\n尽量保留原格式；复杂特性可能受 Office 库限制。',data)


def office_create(owner,path,spec):
    guard(owner.edit and isinstance(spec,dict),'无效的文档生成参数。')
    from .project_tools import clean_text
    dst,p=safe_rel(owner,path,existing=False);out=io.BytesIO();ext=p.suffix.lower()
    clean_text(json.dumps(spec,ensure_ascii=False))
    if ext=='.docx':
        from docx import Document
        guard(set(spec)=={'title','paragraphs'} and isinstance(spec['title'],str) and isinstance(spec['paragraphs'],list) and all(isinstance(x,str) for x in spec['paragraphs']),'DOCX 需要 title 和 paragraphs。')
        d=Document();d.add_heading(spec['title'],0)
        for x in spec['paragraphs']:d.add_paragraph(x)
        d.save(out)
    elif ext=='.xlsx':
        from openpyxl import Workbook
        guard(set(spec)=={'sheet','rows'} and isinstance(spec['sheet'],str) and isinstance(spec['rows'],list),'XLSX 需要 sheet 和 rows。')
        wb=Workbook();ws=wb.active;ws.title=spec['sheet']
        for row in spec['rows']:
            guard(isinstance(row,list) and all(x is None or type(x) in (str,int,float,bool) for x in row),'行必须是普通值数组。')
            guard(not any(isinstance(x,str) and x.startswith('=') for x in row),'新建表格暂不接受公式；可使用单元格修改工具。');ws.append(row)
        wb.save(out);wb.close()
    elif ext=='.pptx':
        from pptx import Presentation
        guard(set(spec)=={'slides'} and isinstance(spec['slides'],list),'PPTX 需要 slides。');prs=Presentation()
        for item in spec['slides']:
            guard(isinstance(item,dict) and set(item)=={'title','bullets'} and isinstance(item['title'],str) and isinstance(item['bullets'],list) and all(isinstance(x,str) for x in item['bullets']),'幻灯片需要 title 和 bullets。')
            sl=prs.slides.add_slide(prs.slide_layouts[1]);sl.shapes.title.text=item['title'];sl.placeholders[1].text='\n'.join(item['bullets'])
        prs.save(out)
    else:raise BrainError('只支持 DOCX/XLSX/PPTX。')
    return pending(owner,'office_create',None,dst,None,json.dumps(spec,ensure_ascii=False),out.getvalue())


def read_page(owner,path,page,offset=0):
    """Page-level extraction without the old 20-page/200-row all-or-nothing gate."""
    from .project_tools import clean_text,relpath
    path=relpath(path)
    guard(type(page) is int and page>=1 and type(offset) is int and offset>=0,'无效页码或偏移。')
    key,p=safe_rel(owner,path);ext=p.suffix.lower()
    if ext=='.docx':
        guard(page==1,'Word 使用正文字符偏移（不是排版页码）；page 必须为 1。')
        return {**owner.read_docx(key,offset),'page':1,'total_pages':1}
    raw=read_bytes(owner.root,key,MAX_BINARY)
    if ext=='.pdf':
        from pypdf import PdfReader
        pdf=PdfReader(io.BytesIO(raw));guard(not pdf.is_encrypted,'不支持加密 PDF。');total=len(pdf.pages);guard(page<=total,'页码超出范围。');text=pdf.pages[page-1].extract_text() or ''
        guard(text.strip(),'该页没有可提取文字（扫描件需 OCR）。')
    elif ext=='.pptx':
        from pptx import Presentation
        check_zip(raw);prs=Presentation(io.BytesIO(raw));total=len(prs.slides);guard(page<=total,'页码超出范围。');slide=prs.slides[page-1];parts=[]
        for sh in slide.shapes:
            if sh.has_text_frame:parts.append(sh.text)
            if sh.has_table:parts.extend(json.dumps([c.text for c in r.cells],ensure_ascii=False) for r in sh.table.rows)
        text='\n'.join(parts)
    elif ext=='.xlsx':
        from openpyxl import load_workbook
        check_zip(raw);wb=load_workbook(io.BytesIO(raw),read_only=True,data_only=False,keep_links=False)
        try:
            total=len(wb.worksheets);guard(page<=total,'工作表序号超出范围。');s=wb.worksheets[page-1];max_row=s.max_row or 0;max_col=s.max_column or 0
            guard(max_col<=1000,'工作表列数超出安全上限。');start=offset+1;guard(start<=max(1,max_row),'行偏移超出范围。')
            end=min(max_row,start+19);rows=[]
            for i,r in enumerate(s.iter_rows(min_row=start,max_row=max(start,end),values_only=True),start):
                line=json.dumps(list(r),ensure_ascii=False,default=str)
                if len(line)>8000:raise BrainError('单行内容过大，请另存较小列范围。')
                if len('\n'.join(rows))+len(line)>8000:break
                rows.append(line)
            text=clean_text('\n'.join(rows));owner.successful_reads.add(key)
            return {'path':key,'sheet':s.title,'page':page,'total_pages':total,'offset':offset,'offset_unit':'row','next_offset':offset+len(rows) if offset+len(rows)<max_row else None,'text':text,'total_rows':max_row,'columns':max_col}
        finally:wb.close()
    else:
        from .workspace import extract_document
        guard(page==1,'文本或 Word 使用第1页和字符偏移。');text=extract_document(key,raw);total=1
    text=clean_text(text);guard(offset<=len(text),'偏移超出内容。');end=min(len(text),offset+6500)
    while len(json.dumps(text[offset:end],ensure_ascii=False))>10000:end=offset+(end-offset)//2
    owner.successful_reads.add(key)
    return {'path':key,'page':page,'total_pages':total,'offset':offset,'offset_unit':'character','next_offset':end if end<len(text) else None,'text':text[offset:end],'total_chars':len(text)}


def table_stats(owner,path,column,sheet):
    from .project_tools import relpath
    path=relpath(path)
    key,p=safe_rel(owner,path);guard(isinstance(column,str) and column,'需要列名。');raw=read_bytes(owner.root,key,MAX_BINARY)
    from .project_tools import clean_text
    if p.suffix.lower() in ('.csv','.tsv'):
        reader=csv.DictReader(io.StringIO(clean_text(raw.decode('utf-8-sig'))),delimiter='\t' if p.suffix.lower()=='.tsv' else ',')
        guard(column in (reader.fieldnames or []),'列名不存在。');values=(row[column] for row in reader);wb=None
    elif p.suffix.lower()=='.xlsx':
        from openpyxl import load_workbook
        check_zip(raw);wb=load_workbook(io.BytesIO(raw),read_only=True,data_only=True,keep_links=False)
        try:
            guard(sheet in wb.sheetnames,'工作表不存在。');it=wb[sheet].iter_rows(values_only=True);header=next(it,());guard(column in header,'列名不存在。');i=header.index(column);values=(r[i] if i<len(r) else None for r in it)
        except Exception:wb.close();raise
    else:raise BrainError('统计工具仅支持 CSV/TSV/XLSX。')
    n=missing=invalid=0;mean=m2=0.;lo=hi=None
    try:
        for value in values:
            if value is None or value=='':missing+=1;continue
            try:
                if type(value) is bool:raise ValueError()
                x=float(value)
                if not math.isfinite(x):raise ValueError()
            except (TypeError,ValueError,OverflowError):invalid+=1;continue
            n+=1;delta=x-mean;mean+=delta/n;m2+=delta*(x-mean);lo=x if lo is None else min(lo,x);hi=x if hi is None else max(hi,x)
    finally:
        if wb:wb.close()
    owner.successful_reads.add(key)
    return {'path':key,'sheet':sheet,'column':column,'numeric_count':n,'missing':missing,'nonnumeric':invalid,'min':lo,'max':hi,'mean':mean if n else None,'sample_std':math.sqrt(max(0,m2/(n-1))) if n>1 else None,'formula_note':'XLSX uses saved cached values; formulas are not recalculated.'}


def write_new(path,data):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0),0o600)
    try:
        with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
    except Exception:
        path.unlink(missing_ok=True);raise


def apply(owner,ident,backup_dir):
    guard(owner.edit and ident in owner.operations,'没有待确认操作。');op=owner.operations[ident]
    src=dst=backup=None
    if op.source:
        _,src=safe_rel(owner,op.source,directory=op.kind=='rmdir')
        if op.digest:guard(src.stat().st_size<=MAX_BINARY and file_hash(src)==op.digest,'原文件已变化，拒绝操作。')
    if op.dest:_,dst=safe_rel(owner,op.dest,existing=False,directory=op.kind=='mkdir')
    if op.kind=='mkdir':dst.mkdir()
    elif op.kind=='rmdir':src.rmdir() # never recursive
    elif op.kind=='office_create':write_new(dst,op.data)
    else:
        if op.kind in ('delete','move','office_edit'):
            backup_dir=Path(backup_dir);backup_dir.mkdir(parents=True,exist_ok=True)
            backup=backup_dir/(uuid.uuid4().hex+'_'+src.name);write_new(backup,src.read_bytes());guard(file_hash(backup)==op.digest,'备份校验失败。')
        if op.kind=='copy':write_new(dst,src.read_bytes());guard(file_hash(dst)==op.digest,'源文件发生变化；请检查新文件。')
        elif op.kind=='move':
            write_new(dst,src.read_bytes());guard(file_hash(dst)==op.digest and file_hash(src)==op.digest,'源文件变化，未删除原文件。');src.unlink()
        elif op.kind=='delete':guard(file_hash(src)==op.digest,'源文件变化，未删除。');src.unlink()
        elif op.kind=='office_edit':
            fd,tmp=tempfile.mkstemp(prefix='.tongyu-edit-',dir=src.parent);os.close(fd)
            try:
                Path(tmp).write_bytes(op.data);guard(file_hash(src)==op.digest,'源文件变化，未覆盖。');os.replace(tmp,src)
            finally:Path(tmp).unlink(missing_ok=True)
        else:raise BrainError('未知操作。')
    owner.operations.pop(ident);owner.scan=None
    return backup
