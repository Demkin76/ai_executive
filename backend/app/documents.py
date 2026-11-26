import io, zipfile
from pathlib import Path
MAX_BYTES=12*1024*1024

def extract(name,content,depth=0):
    if len(content)>MAX_BYTES: raise ValueError('Файл превышает 12 МБ')
    ext=Path(name).suffix.lower()
    if ext in ('.txt','.md','.csv'): return [(name,content.decode('utf-8-sig',errors='replace'))]
    if ext=='.pdf':
        from pypdf import PdfReader
        reader=PdfReader(io.BytesIO(content))
        if len(reader.pages)>300: raise ValueError('PDF превышает 300 страниц')
        return [(name,'\n'.join(page.extract_text() or '' for page in reader.pages))]
    if ext=='.docx':
        from docx import Document
        # DOCX is a ZIP; bound decompression before opening.
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            if sum(i.file_size for i in z.infolist())>MAX_BYTES*4: raise ValueError('DOCX слишком велик после распаковки')
        doc=Document(io.BytesIO(content))
        return [(name,'\n'.join([p.text for p in doc.paragraphs]+[' | '.join(c.text for c in r.cells) for t in doc.tables for r in t.rows]))]
    if ext=='.zip' and depth==0:
        out=[]
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            if len(z.infolist())>50 or sum(i.file_size for i in z.infolist())>MAX_BYTES*4: raise ValueError('Архив слишком большой')
            for info in z.infolist():
                if info.is_dir(): continue
                if Path(info.filename).suffix.lower() in ('.txt','.md','.pdf','.docx'):
                    out.extend(extract(Path(info.filename).name,z.read(info),1))
        if not out: raise ValueError('В архиве нет поддерживаемых документов')
        return out
    raise ValueError('Поддерживаются TXT, MD, PDF, DOCX и ZIP')
