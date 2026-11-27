import pytest
from app.agent import evidence_timestamp

@pytest.mark.parametrize('transcript,evidence,expected',[
    ('00:07:30\nОбсуждение.\n00:07:45\nПришлите список.','00:07:45\nПришлите список.','[00:07:45]'),
    ('[00:07:30] Обсуждение.\n[00:07:45] Пришлите список.','[00:07:45] Пришлите список.','[00:07:45]'),
    ('00:07:30\nПришлите список.\n00:07:45\nДа, пришлю.','Пришлите список.\n00:07:45\nДа, пришлю.','[00:07:30]'),
    ('[00:07:30] Пришлите список.\n[00:07:45] Да, пришлю.','Пришлите список.\n[00:07:45] Да, пришлю.','[00:07:30]'),
    ('00:01\nДа.\n00:02\nДа.','Да.',None),
    ('00:01\nСписок.','Выдуманная цитата.',None),
    ('[0.0] ИИ: Уточните требования.\n[14.1] ИИ: Бюджет не учтён.','Уточните требования.','[00:00:00]'),
    ('[0.0] ИИ: Уточните требования.\n[14.1] ИИ: Бюджет не учтён.','Бюджет не учтён.','[00:00:14]'),
    ('[12.5] ИИ: Вопрос.\n[3661.9] ИИ: Ответ.','[3661.9] ИИ: Ответ.','[01:01:01]'),
    ('14.1 участников. Уточните требования.','Уточните требования.',None),
    ('[0.0] ИИ: Да.\n[14.1] ИИ: Да.','Да.',None),
])
def test_quote_start_timestamp(transcript,evidence,expected):
    assert evidence_timestamp(transcript,evidence)==expected

def test_protocol_edit_recomputes_timestamp(ctx):
    c,b,s,_=ctx
    m=c.post(b+'/meetings',json={'title':'Таймкод','transcript':'00:07:30\nОбсуждение.\n00:07:45\nПоручение: Проверить список | неизвестно | не указан'}).json()
    protocol=m['protocol'];protocol['tasks'][0]['timestamp']='[00:00:01]'
    result=c.put(b+'/meetings/'+m['id']+'/protocol',json=protocol)
    assert result.status_code==200
    assert result.json()['protocol']['tasks'][0]['timestamp']=='[00:07:45]'
