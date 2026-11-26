import os,subprocess,sys

def test_fresh_upgrade_downgrade_and_upgrade(tmp_path):
    env={**os.environ,'DATABASE_URL':'sqlite:///'+str(tmp_path/'migrations.db'),'PYTHONPATH':'backend'}
    for action,target in [('upgrade','head'),('downgrade','002'),('upgrade','head')]:
        result=subprocess.run([sys.executable,'-m','alembic','-c','backend/alembic.ini',action,target],env=env,capture_output=True,text=True)
        assert result.returncode==0,result.stderr
