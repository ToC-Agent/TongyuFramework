"""Read the main WordprocessingML part directly, without inflating embedded media.
Read-only, scoped to the caller's previously validated ordinary local path.
Bound actual XML work (not whole document/media size). Character-based chunks,
not Word's rendered page numbers. No DTD, entities, links or external resources.
"""
import hashlib
import json
import os
import re
import stat
import zipfile
import zlib
from xml.parsers import expat
from .api import BrainError

XML_LIMIT = 256 * 1024 * 1024
PARAGRAPH_LIMIT = 4 * 1024 * 1024
CHUNK_CHARS = 6500
WIRE_CHARS = 9000
NS = ('http://schemas.openxmlformats.org/wordprocessingml/2006/main',
      'http://purl.oclc.org/ooxml/wordprocessingml/main')
OLE = bytes.fromhex('D0CF11E0A1B11AE1')

class DocumentReadError(BrainError):
    def __init__(self, code, message, **metadata):
        super().__init__(message)
        self.code = code
        self.metadata = metadata


def _error(code, message, **meta):
    raise DocumentReadError(code, message, **meta)


def _tag(name):
    uri, _, local = name.rpartition('}')
    return local if uri in NS else ''


class _BodyReader:
    def __init__(self, offset, query):
        self.offset = offset
        self.query = re.compile(re.escape(query), re.IGNORECASE) if query else None
        self.total = 0
        self.window = []
        self.hits = []
        self.digest = hashlib.sha256()
        self.body = False
        self.body_seen = False
        self.paragraphs = []
        self.sizes = []
        self.depth = 0
        self.skip = 0
        self.in_text = False
        self.count = 0
        self.has_text = False

    def emit(self, value):
        from .project_tools import clean_text
        clean_text(value)  # preserve existing credential/secret rejection
        start = self.total
        self.total += len(value)
        self.digest.update(value.encode('utf-8'))
        a = max(start, self.offset)
        b = min(self.total, self.offset + CHUNK_CHARS)
        if b > a:
            self.window.append(value[a-start:b-start])
        if self.query and not self.hits:
            match = self.query.search(value)
            if match:
                # Return matching vicinity, preserving actual character positions.
                i = match.start()
                self.hits.append({'paragraph': self.count, 'offset': start + i,
                                  'excerpt': value[max(0, i-80):i+180]})

    def append(self, text):
        if not self.paragraphs or not text:
            return
        self.sizes[-1] += len(text)
        if self.sizes[-1] > PARAGRAPH_LIMIT:
            _error('docx_paragraph_budget', '单个 Word 段落超过 4 Mi 字符安全解析预算。')
        self.paragraphs[-1].append(text)

    def start(self, name, attrs):
        self.depth += 1
        if self.depth > 256:
            _error('docx_xml_depth', 'Word 正文 XML 嵌套过深，拒绝不安全文档。')
        tag = _tag(name)
        if tag == 'body':
            self.body = self.body_seen = True
        if not self.body:
            return
        if self.skip or tag in ('del', 'moveFrom'):
            self.skip += 1
            return
        if tag == 'p':
            self.paragraphs.append([])
            self.sizes.append(0)
        elif tag == 't':
            self.in_text = True
        elif tag == 'tab':
            self.append('\t')
        elif tag in ('br', 'cr'):
            self.append('\n')
        elif tag == 'tbl' and not self.paragraphs:
            self.emit('[表格]\n')
        elif tag == 'tr' and not self.paragraphs:
            self.emit('[表格行]\n')

    def end(self, name):
        self.depth -= 1
        tag = _tag(name)
        if not self.body:
            return
        if self.skip:
            self.skip -= 1
            return
        if tag == 't':
            self.in_text = False
        elif tag == 'p' and self.paragraphs:
            value = ''.join(self.paragraphs.pop())
            self.sizes.pop()
            if self.paragraphs:
                self.append(value + '\n')
            else:
                self.count += 1
                if value.strip():
                    self.has_text = True
                self.emit(value + '\n')
        elif tag == 'body':
            self.body = False

    def data(self, text):
        if self.body and self.in_text and not self.skip:
            self.append(text)


def scan(path, offset=0, query=None):
    """Validate and scan only word/document.xml. Retain just the requested window.
    Reparse on later requests; this bounds memory without maintaining stale copies.
    The package is not extracted, rendered, edited, or sent to an external service.
    """
    if type(offset) is not int or offset < 0:
        _error('invalid_offset', '字符偏移必须是非负整数。')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    reader = _BodyReader(offset, query)
    meta = {}
    try:
        with os.fdopen(os.open(path, flags), 'rb') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                _error('docx_not_regular', '仅允许授权范围内的普通非硬链接文件。')
            meta['file_bytes'] = st.st_size
            header = f.read(8)
            if header.startswith(OLE):
                _error('docx_ole_container', '文件是 OLE 容器，可能是加密 Word 或旧版 DOC，并非可直接读取的 DOCX ZIP。请在 Word 中另存为未加密 DOCX。', **meta)
            f.seek(0)
            with zipfile.ZipFile(f) as z:
                parts = [i for i in z.infolist() if i.filename == 'word/document.xml']
                if len(parts) != 1:
                    _error('docx_missing_body', '未找到唯一的 word/document.xml；文件格式异常或不是标准 DOCX。', **meta)
                item = parts[0]
                meta['body_xml_bytes'] = item.file_size
                if item.flag_bits & 1:
                    _error('docx_encrypted_body', 'Word 正文 ZIP 条目已加密，请提供解密后的副本。', **meta)
                if item.file_size > XML_LIMIT:
                    _error('docx_xml_budget', 'Word 正文 XML 本身超过 256 MiB 安全解析预算（与图片大小无关）。', **meta)
                parser = expat.ParserCreate(namespace_separator='}')
                parser.StartElementHandler = reader.start
                parser.EndElementHandler = reader.end
                parser.CharacterDataHandler = reader.data
                def deny(*args):
                    _error('docx_unsafe_xml', 'Word 正文包含不允许的 DTD 或外部实体。', **meta)
                parser.StartDoctypeDeclHandler = deny
                parser.EntityDeclHandler = deny
                parser.ExternalEntityRefHandler = deny
                read = 0
                with z.open(item, 'r') as source:
                    while True:
                        block = source.read(64 * 1024)
                        if not block:
                            break
                        read += len(block)
                        if read > XML_LIMIT:
                            _error('docx_xml_budget', 'Word 正文 XML 实际解压内容超过安全解析预算。', **meta)
                        parser.Parse(block, False)
                    parser.Parse(b'', True)
                if read != item.file_size:
                    _error('docx_invalid_zip', 'Word 正文条目实际大小与目录记录不一致。', **meta)
            end_stat = os.fstat(f.fileno())
            if (st.st_size, st.st_mtime_ns) != (end_stat.st_size, end_stat.st_mtime_ns):
                _error('docx_changed', '文档在读取过程中发生变化，请保存后重试。', **meta)
    except DocumentReadError:
        raise
    except BrainError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError):
        _error('docx_invalid_zip', 'DOCX ZIP 容器无效、已损坏或正文校验失败。', **meta)
    except expat.ExpatError:
        _error('docx_invalid_xml', 'Word 正文 XML 格式无效，无法可靠提取。', **meta)
    except (RuntimeError, NotImplementedError):
        _error('docx_unsupported_zip', 'Word 正文使用不支持的压缩或加密方式。', **meta)
    except OSError:
        _error('docx_io', '无法打开或读取授权的 Word 文件，请检查权限和占用情况。', **meta)
    if not reader.body_seen:
        _error('docx_invalid_xml', 'Word 正文 XML 没有有效的正文元素。', **meta)
    if not reader.has_text:
        _error('docx_no_text', 'Word 正文没有可提取文字（可能仅含图片或扫描件；本版未接入 OCR）。', **meta)
    if offset > reader.total:
        _error('invalid_offset', '偏移超过已提取正文长度。', **meta)
    text = ''.join(reader.window)
    while len(json.dumps(text, ensure_ascii=False)) > WIRE_CHARS:
        text = text[:max(1, len(text)//2)]
    end = offset + len(text)
    return dict(meta, text=text, offset=offset, offset_unit='character',
                next_offset=end if end < reader.total else None, total_chars=reader.total,
                paragraphs=reader.count, digest=reader.digest.hexdigest(),
                format='docx_body', coverage='正文段落及表格文字；不含图片、页眉页脚、批注、脚注及实际排版页码。',
                matches=reader.hits)
