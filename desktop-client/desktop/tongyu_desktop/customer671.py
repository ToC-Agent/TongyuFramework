"""Local extraction of company names for the customer research employee.
Only the selected company names leave this module. Never submit raw workbook
rows, file paths, contact columns or template examples to public search.
"""
from __future__ import annotations
import csv
import io
import json
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .workspace import read_bytes
from .project_tools import discover, relpath

SUPPORTED={'.xlsx','.csv','.tsv','.docx','.pdf','.txt','.md'}
# Existing workspace path and secret-file validation still applies. Resource
# bounds protect parsing, not the number of companies researched.
MAX_FILE=64*1024*1024
MAX_UNPACKED=256*1024*1024
HEADER_NAMES={'客户名称','客户全称','企业名称','企业全称','公司名称','公司全称','单位名称','单位全称','供应商名称','供应商全称','供应商','采购商名称','采购单位','招标单位','投标单位','中标单位','潜在客户','目标企业','目标客户','客户','企业','公司','单位','主体名称','法人单位名称','company','companyname','customer','customername','supplier','suppliername','organization','organisation','entityname','legalname','buyer','buyername'}
TEMPLATE_HEADERS={'字段名称','字段名','字段展示示例','字段类型','数据来源','画像字段','crm对应字段','crm截图示例值','截图示例值','画像一级模块','画像二级模块','对应结论','fieldname','fieldtype','examplevalue','字段定义','字段含义','字段说明'}
HEADER_RE=re.compile(r'[\s_\-：:（）()]+')
SECRET=re.compile(r'(?i)api[_ -]?key|access[_ -]?token|password|密钥|密码|保密|银行账号|身份证|个人联系方式|@|https?://|(?:agt_|fk_|dlk_|sk-)[A-Za-z0-9_-]{8,}|(?<!\d)1[3-9]\d{9}(?!\d)')
NAME=re.compile(r'^[\w\u3400-\u9fff（）()·.\- &]+$',re.UNICODE)
SUFFIX=r'(?:股份有限责任公司|有限责任公司|股份有限公司|集团有限公司|有限公司|集团公司|公司|集团|研究院|研究所|合作社|事务所|工厂|分公司)'
LEGAL=re.compile(r'[\u3400-\u9fffA-Za-z0-9（）()·.\-]{2,100}?'+SUFFIX+r'(?:[\u3400-\u9fffA-Za-z0-9（）()·.\-]{1,40}分公司)?')
ENGLISH=re.compile(r'[A-Za-z0-9][A-Za-z0-9 .&()\-]{1,95}?\b(?:Inc\.?|Ltd\.?|Limited|LLC|LLP|Corp\.?|Corporation|PLC|GmbH|AG|Co\.,? Ltd\.?)\b',re.I)
LEADING=re.compile(r'^(?:(?:请|拟|现|需|本次|其中|包括|例如|如|以及|和|与|对|为|由|向|联系|分析|研究|调研|调查|检索|搜索|对接|拜访|客户|企业|公司|单位|名称|全称|供应商|采购商|目标|名单|序号|第\d+[项条家]|\d+[.、)])\s*)+')
PLACEHOLDER=re.compile(r'(?i)^(?:企业|公司|客户|供应商|单位|某公司|某企业|待确认|待补充|示例|样例|测试|无|未知|合计|总计|小计|n/?a|none|null)(?:[A-Z甲乙丙丁一二三四五六七八九十0-9]*|名称|全称)$')


def norm(v):return unicodedata.normalize('NFKC',str(v)).strip()
def header(v):return HEADER_RE.sub('',norm(v)).casefold()
def clean_name(v):
    if not isinstance(v,str):return None
    x=norm(v).strip(' \t\r\n\"\'“”‘’【】[]<>')
    x=re.sub(r'^(?:\d+\s*[、.．)）]|[-•*])\s*','',x)
    if len(x)<2 or len(x)>100 or x.isdecimal() or SECRET.search(x) or not NAME.fullmatch(x) or PLACEHOLDER.fullmatch(x) or header(x) in HEADER_NAMES|TEMPLATE_HEADERS:return None
    return x


def template_row(row):
    names=[header(x) for x in row if isinstance(x,str)]
    matches=sum(x in TEMPLATE_HEADERS or '示例值' in x or '字段展示示例' in x or x.startswith('画像数仓映射') for x in names)
    return matches>=2 or (matches>=1 and any('字段' in x and ('示例' in x or '类型' in x) for x in names))


def text_names(text):
    # Unstructured documents are candidate discovery, not guaranteed named
    # entity recognition. Users can correct the preview before search.
    if not isinstance(text,str):return []
    result=[]
    for part in re.split(r'[\n\r\t，,；;。！？!?、：:|/]',norm(text)):
        part=part.strip(' \"\'“”‘’[]【】<>')
        if not part:continue
        for regex in (LEGAL,ENGLISH):
            for m in regex.finditer(part):
                value=clean_name(LEADING.sub('',m.group(0)))
                if value and value not in result:result.append(value)
    return result

@dataclass
class Extraction:
    sources: dict[str,list[str]]=field(default_factory=dict)
    _keys: dict[str,str]=field(default_factory=dict,repr=False)
    example_sources: dict[str,list[str]]=field(default_factory=dict)
    warnings: list[str]=field(default_factory=list)
    templates: list[str]=field(default_factory=list)
    read_files: int=0
    @property
    def names(self):return list(self.sources)
    def add(self,value,location):
        name=clean_name(value)
        if name is None:return
        canonical=self._keys.setdefault(name.casefold(),name)
        # Retain enough provenance for the preview without quadratic payloads.
        locs=self.sources.setdefault(canonical,[])
        if location not in locs and len(locs)<4:locs.append(location)
    def example(self,value,location):
        name=clean_name(value)
        if name and (LEGAL.fullmatch(name) or ENGLISH.fullmatch(name)):
            locs=self.example_sources.setdefault(name,[])
            if location not in locs and len(locs)<4:locs.append(location)
    def texts(self,text,loc):
        for name in text_names(text):self.add(name,loc)


def rows_into(result,rows,label):
    columns=None;template=False;field_columns=[];example_columns=[]
    for n,row in enumerate(rows,1):
        row=list(row)
        if template_row(row):
            template=True;columns=None
            headers=[header(v) if isinstance(v,str) else '' for v in row]
            f=[i for i,h in enumerate(headers) if h in ('字段名称','字段名','画像字段','crm对应字段','fieldname')]
            e=[i for i,h in enumerate(headers) if '示例值' in h or '字段展示示例' in h or h=='examplevalue']
            if f and e:field_columns,example_columns=f,e
            if label not in result.templates:result.templates.append(label)
            continue
        if template:
            # A field dictionary may contain real-looking company examples.
            # Present them separately only for optional explicit selection.
            if any(i<len(row) and isinstance(row[i],str) and header(row[i]) in HEADER_NAMES for i in field_columns):
                for i in example_columns:
                    if i<len(row):result.example(row[i],f'{label} / 第{n}行（示例）')
            continue
        cols=[i for i,v in enumerate(row) if isinstance(v,str) and header(v) in HEADER_NAMES]
        # A real name column wins over heuristics. Do not extract contacts,
        # account fields or examples from arbitrary adjacent cells.
        if cols and (columns is None or any(i in columns for i in cols)):
            columns=cols;continue
        if columns is not None:
            for i in columns:
                if i<len(row) and isinstance(row[i],str):
                    x=row[i].strip();loc=f'{label} / 第{n}行'
                    if re.search(r'[\n；;、]',x):
                        for part in re.split(r'[\n；;、]',x):result.add(part,loc)
                    else:result.add(x,loc)
        else:
            for v in row:
                if isinstance(v,str):result.texts(v,f'{label} / 第{n}行')


def zip_guard(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(x.file_size for x in z.infolist())>MAX_UNPACKED:raise ValueError('Office 文档解压体积超过解析资源上限，请拆分文件')


def decode(data):
    for enc in ('utf-8-sig','utf-16' if data[:2] in (b'\xff\xfe',b'\xfe\xff') else 'gb18030'):
        try:return data.decode(enc)
        except UnicodeError:pass
    raise ValueError('文本编码无法识别')


def extract_data(result,data,suffix,label):
    suffix=suffix.lower()
    if suffix=='.xlsx':
        zip_guard(data)
        from openpyxl import load_workbook
        workbook=load_workbook(io.BytesIO(data),read_only=True,data_only=True,keep_links=False)
        try:
            for sheet in workbook:
                sheet.reset_dimensions()
                rows_into(result,sheet.iter_rows(values_only=True),label+' / '+sheet.title)
        finally:workbook.close()
    elif suffix in ('.csv','.tsv'):
        text=decode(data)
        try:delimiter='\t' if suffix=='.tsv' else csv.Sniffer().sniff(text[:8192],delimiters=',;\t').delimiter
        except csv.Error:delimiter=','
        rows_into(result,csv.reader(io.StringIO(text),delimiter=delimiter),label)
    elif suffix=='.docx':
        zip_guard(data)
        from docx import Document
        doc=Document(io.BytesIO(data))
        for i,p in enumerate(doc.paragraphs,1):result.texts(p.text,f'{label} / 段落{i}')
        for i,table in enumerate(doc.tables,1):rows_into(result,([c.text for c in row.cells] for row in table.rows),f'{label} / 表{i}')
    elif suffix=='.pdf':
        from pypdf import PdfReader
        pdf=PdfReader(io.BytesIO(data))
        readable=False
        for i,page in enumerate(pdf.pages,1):
            text=page.extract_text() or '';readable|=bool(text.strip())
            result.texts(text,f'{label} / 第{i}页')
        if not readable:result.warnings.append(label+'：没有可提取文字（扫描件暂不支持 OCR）')
    elif suffix in ('.txt','.md'):
        for i,line in enumerate(decode(data).splitlines(),1):result.texts(line,f'{label} / 第{i}行')
    else:raise ValueError('暂不支持该格式')
    result.read_files+=1


def extract_group(group,files):
    result=Extraction()
    if not group:return result
    if not files:
        scan=discover(group['root']);files=list(scan.candidates)
        if scan.limited:result.warnings.append('目录扫描达到工作区资源上限，已识别文件仍可继续；可直接补充遗漏企业或选定名单文件。')
    for file in dict.fromkeys(files):
        label=Path(file).name;suffix=Path(file).suffix.lower()
        if suffix not in SUPPORTED:
            result.warnings.append(label+'：非企业名单支持格式，未读取');continue
        try:
            safe=relpath(file);data=read_bytes(group['root'],safe,MAX_FILE)
            extract_data(result,data,suffix,label)
        except Exception as exc:
            # No raw contents/credentials in a diagnostic; continue other files.
            result.warnings.append(label+'：读取失败（'+type(exc).__name__+'）')
    return result


def automatic_names(extracted,instruction):
    """Respect explicit attachment investigation without a modal confirmation.

    Real list rows always win. Template examples become candidates only when
    the user explicitly requests research on companies in the uploaded file.
    They are names, not factual source evidence.
    """
    names=list(extracted.names)
    if not names and extracted.example_sources:
        text=norm(instruction)
        wants_file=bool(re.search(r'(?:上传|附件|文档|文件|表格|Excel|excel|名单|表中|表内)',text,re.I))
        wants_companies=bool(re.search(r'企业|公司|客户|供应商|采购商',text))
        wants_research=bool(re.search(r'调查|研判|分析|调研|研究|检索|对接|评估|核验',text))
        if wants_file and wants_companies and wants_research:names=list(extracted.example_sources)
    return edited_names('\n'.join(names))

def edited_names(text):
    names=[];seen=set()
    for line in text.splitlines():
        if not line.strip():continue
        name=clean_name(line)
        if name is None:raise ValueError('企业名称须逐行填写，不含联系方式、凭证、网址或说明文字。')
        key=name.casefold()
        if key not in seen:names.append(name);seen.add(key)
    return names


def report_xlsx(report,path):
    """Export the deterministic report sections, not invented numeric values."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment,Font,PatternFill
    from openpyxl.utils import get_column_letter
    wb=Workbook();summary=wb.active;summary.title='对接决策'
    fields=wb.create_sheet('画像核验');evidence=wb.create_sheet('证据来源');details=wb.create_sheet('研判明细');original=wb.create_sheet('报告原文');missing=wb.create_sheet('缺失字段')
    def row(ws,values):
        # Explicit string cell type prevents formula injection from public or
        # user-provided text, while retaining the literal value.
        ws.append([str(v) if v is not None else '' for v in values]);
        for c in ws[ws.max_row]:c.data_type='s'
    row(summary,['企业','最终建议','主体核验','已审计证据条数']);row(fields,['企业','字段编号 / 位置','公开参考值','原定义来源','证据']);row(evidence,['企业','证据编号','来源与检索时间']);row(details,['企业','章节','内容']);row(original,['序号','原始 Markdown（逐行）']);row(missing,['企业','字段编号','模块','字段名称','状态','原定义来源'])
    company='';section='';in_summary=False;companies=[];present={}
    def split_table(line):return [x.strip().replace('\\|','|') for x in re.split(r'(?<!\\)\|',line.strip().strip('|'))]
    for i,line in enumerate(report.splitlines(),1):
        for offset in range(0,max(1,len(line)),30000):row(original,[i,line[offset:offset+30000]])
        if line.startswith('## '):
            section='';company=line[3:].strip();in_summary=company=='对接决策总览';continue
        if line.startswith('### '):section=line[4:].strip();continue
        if line.startswith('|'):
            cols=split_table(line)
            if not cols or cols[0] in ('企业','字段编号 / 位置') or all(re.fullmatch(r'[:\- ]+',x or '-') for x in cols):continue
            if in_summary and len(cols)==4:
                row(summary,[cols[0],cols[1].replace('**',''),cols[2],cols[3]]);companies.append(cols[0])
            elif section=='客户画像字段核验' and len(cols)==4:
                row(fields,[company,*cols]);fid=cols[0].split(' ',1)[0];present.setdefault(company,set()).add(fid)
            continue
        m=re.match(r'^- \[(E\d+-\d+)\]\s+(.*)',line)
        if section=='检索覆盖与来源' and m:row(evidence,[company,m.group(1),m.group(2)]);continue
        if company and not in_summary and line.strip():
            for offset in range(0,len(line),30000):row(details,[company,section or '综合结论',line[offset:offset+30000]])
    contract=Path(__file__).with_name('customer_schema672.json')
    if contract.is_file():
        schema=json.loads(contract.read_text(encoding='utf-8'))['fields']
        for co in companies:
            for f in schema:
                if f['id'] not in present.get(co,set()):
                    label={'internal':'需内部系统/业务方','analysis':'待分析','excluded':'不采集个人信息','not_visualized':'待授权图谱','public_reference':'公开资料未核验'}[f['access']]
                    row(missing,[co,f['id'],f['module'],f['label'],label,f['source']])
    for ws,widths in ((summary,[36,18,18,20]),(fields,[34,46,66,32,25]),(evidence,[36,18,100]),(details,[36,28,100]),(original,[12,120]),(missing,[34,14,26,52,25,38])):
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for c in ws[1]:c.fill=PatternFill('solid',fgColor='24495E');c.font=Font(color='FFFFFF',bold=True);c.alignment=Alignment(wrap_text=True,vertical='center')
        ws.row_dimensions[1].height=25
        for idx,width in enumerate(widths,1):ws.column_dimensions[get_column_letter(idx)].width=width
        for r in ws.iter_rows(min_row=2):
            for c in r:c.alignment=Alignment(wrap_text=True,vertical='top')
    wb.save(path)
