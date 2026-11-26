import os,tempfile
os.environ['DATABASE_URL']='sqlite:///'+tempfile.mkdtemp(prefix='executive-test-')+'/test.db'
os.environ['ADMIN_PASSWORD']='test-password-long-enough'
os.environ['MODE']='DEMO'
os.environ['EXTERNAL_ACTIONS_ENABLED']='false'
os.environ['LLM_EXTERNAL_DATA_CONSENT']='false'
from cryptography.fernet import Fernet
os.environ['ENCRYPTION_KEY']=Fernet.generate_key().decode()
import pytest
from fastapi.testclient import TestClient
from app.main import app,login_attempts
from app.db import Base,engine,SessionLocal
from app.seed import seed

@pytest.fixture
def client():
    Base.metadata.drop_all(engine);Base.metadata.create_all(engine);login_attempts.clear()
    with SessionLocal() as db: seed(db)
    with TestClient(app,headers={'X-Executive-Request':'1'}) as c:
        assert c.post('/api/login',json={'username':'admin','password':'test-password-long-enough'}).status_code==200
        yield c
@pytest.fixture
def ctx(client):
    p=client.get('/api/profiles').json();pid=p[0]['id'];base='/api/p/'+pid
    return client,base,client.get(base+'/state').json(),p
