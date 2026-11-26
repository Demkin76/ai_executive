#!/usr/bin/env python3
"""Authenticated smoke check; no external messages, no new records."""
import argparse,os,json,time
from urllib.error import URLError
from urllib.request import build_opener,HTTPCookieProcessor,Request
from http.cookiejar import CookieJar
from dotenv import dotenv_values
p=argparse.ArgumentParser();p.add_argument('--url',default='http://127.0.0.1:8080');args=p.parse_args()
cfg={**dotenv_values('.env'),**os.environ};base=args.url.rstrip('/');opener=build_opener(HTTPCookieProcessor(CookieJar()))
def request(path,data=None):
    raw=json.dumps(data).encode() if data is not None else None
    with opener.open(Request(base+'/api'+path,data=raw,headers={'Content-Type':'application/json','X-Executive-Request':'1'}),timeout=20) as response:return json.load(response)
for attempt in range(20):
    try:
        health=request('/health');break
    except URLError:
        if attempt==19: raise
        time.sleep(0.5)
print('Health:',health['status'])
request('/login',{'username':cfg.get('ADMIN_USERNAME','admin'),'password':cfg['ADMIN_PASSWORD']})
profiles=request('/profiles');print('Authenticated; profiles:',len(profiles))
for profile in profiles:
    prefix='/p/'+profile['id'];state=request(prefix+'/state');metrics=request(prefix+'/metrics')
    assert all(row['profile_id']==profile['id'] for key in ('tasks','emails','meetings','actions') for row in state[key])
    assert metrics['llm_requests']>=0
print('Profile isolation and metrics: OK')
request('/logout',{});print('Logout: OK')
