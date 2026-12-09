"""Isolated text extraction worker. No network, credentials or Brain imports."""
import io
import json
import sys
import zipfile
import xml.etree.ElementTree as ET

MAX_UPLOAD = 8 * 1024 * 1024
MAX_TEXT = 2 * 1024 * 1024


def extract(kind, content):
    sections = []
    size = 0

    def add(text, locator):
        nonlocal size
        size += len(text.encode('utf-8'))
        if size > MAX_TEXT:
            raise ValueError('Extracted text exceeds 2 MiB')
        if text.strip():
            sections.append({'text': text, 'locator': locator})

    if kind in ('txt', 'md'):
        add(content.decode('utf-8-sig'), 'text')
    elif kind == 'pdf':
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise ValueError('Encrypted PDFs are unsupported')
        if len(reader.pages) > 100:
            raise ValueError('PDF exceeds 100 pages')
        for i, page in enumerate(reader.pages, 1):
            add(page.extract_text() or '', f'page:{i}')
    elif kind == 'docx':
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > 2000 or sum(i.file_size for i in entries) > 16 * 1024 * 1024:
                raise ValueError('Expanded DOCX exceeds limit')
            raw = archive.read('word/document.xml')
            if len(raw) > 4 * 1024 * 1024 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
                raise ValueError('Unsupported DOCX XML')
            root = ET.fromstring(raw)
            ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
            for i, paragraph in enumerate(root.iter(ns + 'p'), 1):
                add(''.join(node.text or '' for node in paragraph.iter(ns + 't')), f'paragraph:{i}')
    else:
        raise ValueError('Use UTF-8 TXT/MD, PDF or DOCX')
    if not sections:
        raise ValueError('No extractable text; scanned documents require OCR')
    return sections


def main():
    # Linux production worker: terminate excessive CPU/memory independently of
    # the server event loop. No PDF scripts, macros, external links or OCR run.
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    except ImportError:
        pass
    try:
        content = sys.stdin.buffer.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise ValueError('Upload exceeds 8 MiB')
        result = {'sections': extract(sys.argv[1], content)}
    except ImportError:
        result = {'error': 'PDF parser unavailable; install requirements-library.txt', 'status': 503}
    except Exception:
        result = {'error': 'Document invalid, unsupported, encrypted or exceeds extraction limits', 'status': 422}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
