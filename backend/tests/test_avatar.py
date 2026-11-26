import httpx
import pytest
from app import integrations


@pytest.mark.parametrize('success_code',[100,1000])
def test_avatar_key_is_private_and_check_does_not_start_session(ctx,monkeypatch,success_code):
    client,base,state,profiles=ctx
    assert client.put(base+'/integrations/avatar',json={'config':{'sandbox':False},'secrets':{'api_key':'test-secret'}}).status_code==422
    assert client.put(base+'/integrations/avatar',json={'config':{},'secrets':{'api_key':'test-secret'}}).status_code==200
    snapshot=client.get(base+'/state').json()
    assert 'test-secret' not in str(snapshot)
    row=next(r for r in snapshot['integrations'] if r['kind']=='avatar')
    assert row['config']=={'provider':'liveavatar','sandbox':True} and row['has_secrets']
    def get(url,**kwargs):
        assert url=='https://api.liveavatar.com/v1/avatars/public'
        assert kwargs['headers']=={'X-API-KEY':'test-secret'}
        return httpx.Response(200,json={'code':success_code,'data':{'count':1,'results':[]}},request=httpx.Request('GET',url))
    monkeypatch.setattr(integrations.httpx,'get',get)
    result=client.post(base+'/integrations/avatar/test').json()
    assert result['ok'] and 'Сессия не запускалась' in result['message']
    other=client.get('/api/p/'+profiles[1]['id']+'/state').json()
    assert not any(r['kind']=='avatar' for r in other['integrations'])
