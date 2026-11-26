from pathlib import Path
import secrets, os
from cryptography.fernet import Fernet
root=Path(__file__).resolve().parents[1]
path=root/'.env'
if not path.exists():
    password=secrets.token_urlsafe(18)
    path.write_text('ADMIN_USERNAME=admin\nADMIN_PASSWORD='+password+'\nENCRYPTION_KEY='+Fernet.generate_key().decode()+'\nMODE=DEMO\nDATABASE_URL=sqlite:///./data/private/executive.db\nEXTERNAL_ACTIONS_ENABLED=false\nPOSTGRES_PASSWORD='+secrets.token_urlsafe(24)+'\n')
    path.chmod(0o600)
    access=root/'.local-access.txt'; access.write_text('URL: http://127.0.0.1:5173\nЛогин: admin\nПароль: '+password+'\n'); access.chmod(0o600)
    print('Созданы .env и .local-access.txt (доступ только владельцу).')
else:
    if 'POSTGRES_PASSWORD=' not in path.read_text():
        with path.open('a') as f: f.write('\nPOSTGRES_PASSWORD='+secrets.token_urlsafe(24)+'\n')
    print('.env уже существует; настройки сохранены.')
(root/'data/private').mkdir(parents=True,exist_ok=True)
