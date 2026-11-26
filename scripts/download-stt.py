#!/usr/bin/env python3
"""Download model weights only, never execute repository code."""
import argparse,hashlib
from pathlib import Path
from huggingface_hub import snapshot_download
p=argparse.ArgumentParser();p.add_argument('--model',default='Systran/faster-whisper-base');p.add_argument('--revision');p.add_argument('--output',default='data/private/models/whisper');a=p.parse_args()
folder=Path(a.output);folder.mkdir(parents=True,exist_ok=True)
revision=a.revision or ('ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66' if a.model=='Systran/faster-whisper-base' else 'main')
path=snapshot_download(a.model,revision=revision,local_dir=folder,allow_patterns=['*.json','*.bin','*.txt'])
if a.model=='Systran/faster-whisper-base' and revision=='ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66':
    with (folder/'model.bin').open('rb') as weights:
        assert hashlib.file_digest(weights,'sha256').hexdigest()=='d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9','Model checksum mismatch'
print('Revision:',revision)
print('Model directory:',Path(path).resolve())
