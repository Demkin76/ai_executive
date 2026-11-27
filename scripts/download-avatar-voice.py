"""Download pinned Piper Dmitri files; verify before publishing them locally."""
import argparse
import hashlib
from pathlib import Path
import urllib.request

REVISION = '5ec43b186ef915a195d3ddbcfd9916e76c503c3f'
FILES = {
    'ru_RU-dmitri-medium.onnx': '9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a',
    'ru_RU-dmitri-medium.onnx.json': 'c3741c9c1558fc38e902fd80d39155c32a7d019d7d17e3a43eac66b7bd3fbe09',
    'MODEL_CARD': '4da875aca6642bd96f0327705e874cbbcc44bc1790ee1d08b3fc0eb266523e5d',
}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--directory', default='data/private/piper-dmitri')
    target=Path(parser.parse_args().directory)
    target.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        final=target/name
        if final.exists() and hashlib.sha256(final.read_bytes()).hexdigest()==expected:
            continue
        temporary=target/(name+'.part')
        try:
            url=f'https://huggingface.co/rhasspy/piper-voices/resolve/{REVISION}/ru/ru_RU/dmitri/medium/{name}'
            digest=hashlib.sha256();size=0
            with urllib.request.urlopen(url,timeout=60) as response, temporary.open('wb') as out:
                while chunk:=response.read(1024*1024):
                    size+=len(chunk)
                    if size>70*1024*1024: raise ValueError('Download too large')
                    out.write(chunk);digest.update(chunk)
            if digest.hexdigest()!=expected: raise ValueError('Checksum mismatch: '+name)
            temporary.replace(final)
        finally:
            temporary.unlink(missing_ok=True)
    print('Piper Dmitri: all SHA256 checks passed')

if __name__=='__main__': main()
