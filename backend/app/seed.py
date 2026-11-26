from datetime import datetime,timedelta,timezone
from sqlalchemy import select
from .models import *
from .security import hash_password
from .config import settings
from .agent import analyze_mail,protocol
from .services import create_task,scan_risks

def seed(db):
    if db.scalar(select(User)): return
    cfg=settings()
    if len(cfg.admin_password)<12: raise RuntimeError('Задайте ADMIN_PASSWORD длиной не менее 12 символов через scripts/setup.py')
    user=User(username=cfg.admin_username,password_hash=hash_password(cfg.admin_password)); db.add(user); db.flush()
    if cfg.mode!='DEMO' or not cfg.seed_demo_data: db.commit(); return
    for idx,(name,department) in enumerate([('Иван Крутько','SMB и Digital'),('Анна Волкова','Операционное направление')]):
        p=Profile(owner_id=user.id,name=name,role='Директор направления',department=department); db.add(p); db.flush()
        employees=[]
        for ename in (['Дмитрий Соколов','Мария Орлова','Алексей Петров','Елена Миронова'] if idx==0 else ['Олег Сергеев','Ирина Павлова']):
            e=Employee(profile_id=p.id,name=ename,email=f'employee{idx}-{len(employees)}@example.com');db.add(e);employees.append(e)
        db.flush()
        db.add(Memory(profile_id=p.id,text='Отвечай сотрудникам кратко, не более трёх предложений.',source='Синтетический демонстрационный набор'))
        subjects=['Согласование бюджета Digital 300','Статус запуска партнёрской программы','Подготовить отчёт по клиентам SMB','Для сведения: дайджест отрасли','Проверить условия нового договора','Итоги недели команды продаж','Запрос ресурсов на пилот','План встречи с командой']
        for i in range(80 if idx==0 else 8):
            subject=subjects[i%len(subjects)]
            mail=Email(profile_id=p.id,message_id=f'demo-{idx}-{i}@example.com',sender=employees[i%len(employees)].email,subject=subject+(f' · {i//8+1}' if i>=8 else ''),body=('Просим согласовать бюджет пилота Digital 300: 450 000 ₽. Без вашего решения закупка не начнётся.' if i%8==0 else f'{subject}. Просим посмотреть материалы и подтвердить следующий шаг. Это синтетическое письмо для демонстрации.'),received_at=(datetime.now(timezone.utc)-timedelta(minutes=i*18)).isoformat())
            db.add(mail);analyze_mail(db,p.id,mail)
        for j,title in enumerate(['Согласовать план запуска Digital 300','Подготовить клиентское предложение','Обновить прогноз продаж','Собрать обратную связь по пилоту','Проверить готовность команды']):
            due=(datetime.now(timezone.utc)+timedelta(days=j-2)).replace(hour=15,minute=0,second=0,microsecond=0).isoformat()
            task,_=create_task(db,p.id,{'title':title,'employee_id':employees[j%len(employees)].id,'due_at':due,'priority':'high' if j==0 else 'normal','description':'Синтетические данные. Статус выполнения требует подтверждения.'})
            if j==3: task.status='in_progress'
        for j,title in enumerate(['Digital 300 · запуск пилота','Еженедельная встреча SMB','Партнёрская программа']):
            due=(datetime.now(timezone.utc)+timedelta(days=3+j)).date().isoformat()
            text=f'Встреча: {title}\nРешение: провести проверку готовности перед запуском.\n[12:30] Поручение: Подготовить материалы «{title}» | {employees[j%len(employees)].name} | {due}\nПоручение: Уточнить критерии успеха | неизвестно | срок не определён'
            meeting=Meeting(profile_id=p.id,title=title,transcript=text,protocol=protocol(db,p.id,title,text));db.add(meeting)
        today=datetime.now(timezone.utc).replace(hour=11,minute=0,second=0,microsecond=0)
        for j,title in enumerate(['Команда SMB · недельные приоритеты','Digital 300 · статус пилота','Встреча с партнёрами']):
            start=today+timedelta(hours=j*2)
            db.add(CalendarEvent(profile_id=p.id,uid=f'demo-{idx}-{j}',title=title,start=start.isoformat(),end=(start+timedelta(minutes=45)).isoformat(),status='synthetic'))
        scan_risks(db,p.id)
    db.commit()
