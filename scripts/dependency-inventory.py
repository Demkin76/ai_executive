#!/usr/bin/env python3
"""Export installed package metadata; this is an inventory, not a license verdict."""
import json
from importlib import metadata
from pathlib import Path
root=Path(__file__).resolve().parents[1]
python=[]
for dist in sorted(metadata.distributions(),key=lambda d:d.metadata.get('Name','').lower()):
    m=dist.metadata
    license=m.get('License-Expression') or m.get('License')
    classifiers=[v for v in m.get_all('Classifier',[]) if v.startswith('License ::')]
    python.append({'name':m['Name'],'version':dist.version,'license_metadata':license,'license_classifiers':classifiers,'license_files':m.get_all('License-File',[])})
lock=json.loads((root/'frontend/package-lock.json').read_text())
npm=[{'path':path,'version':p.get('version'),'license_metadata':p.get('license'),'dev':p.get('dev',False)} for path,p in lock['packages'].items() if path]
out=root/'docs/DEPENDENCIES.json'
out.write_text(json.dumps({'note':'Installed Python environment (including optional STT); npm lock metadata. Not a legal assessment. Model weights and external service terms are separate.','python':python,'npm':npm},ensure_ascii=False,indent=2)+'\n')
print(f'Wrote {out.name}: {len(python)} Python and {len(npm)} npm entries')
