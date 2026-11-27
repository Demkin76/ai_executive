"""Learn only from the manager's approved corrections, never from inbound instructions."""
import json
from difflib import SequenceMatcher
from sqlalchemy import select
from .models import Memory,Profile,Approval
from .security import digest


def correction_example(kind,before,after):
    if before==after: return None
    # Keep context around edits, including edits beyond the beginning of long documents.
    left=[];right=[]
    for tag,i,j,k,l in SequenceMatcher(None,before,after,autojunk=False).get_opcodes():
        if tag=='equal': continue
        left.append(before[max(0,i-80):min(len(before),j+80)][:800])
        right.append(after[max(0,k-80):min(len(after),l+80)][:800])
        if len(left)==8: break
    return {'kind':kind,'before':'\n…\n'.join(left),'after':'\n…\n'.join(right)}


def stage_protocol_correction(db,pid,meeting,before):
    if not db.get(Profile,pid).preferences.get('learn_corrections',True): return
    source='protocol-edit:'+meeting.id
    row=db.scalar(select(Memory).where(Memory.profile_id==pid,Memory.source==source,Memory.kind=='correction_pending'))
    if row is None:
        row=Memory(profile_id=pid,kind='correction_pending',source=source,enabled=False,text=json.dumps(before,ensure_ascii=False));db.add(row)


def protocol_correction(db,pid,meeting):
    from .protocol_delivery import protocol_text
    row=db.scalar(select(Memory).where(Memory.profile_id==pid,Memory.source=='protocol-edit:'+meeting.id,Memory.kind=='correction_pending'))
    if not row: return None
    before=json.loads(row.text)
    if digest(before)==digest(meeting.protocol): return None
    return correction_example('protocol',protocol_text(db,pid,before),protocol_text(db,pid,meeting.protocol))


def remember_approved_correction(db,action):
    profile=db.get(Profile,action.profile_id)
    if not profile.preferences.get('learn_corrections',True): return
    correction=action.payload.get('manager_correction')
    if not correction or correction['before']==correction['after']: return
    approval=db.scalar(select(Approval).where(Approval.profile_id==action.profile_id,Approval.action_id==action.id))
    if not approval or approval.approved_by.startswith(('rule:','notification_rule:')): return
    source='approved-correction:'+action.id
    if db.scalar(select(Memory.id).where(Memory.profile_id==action.profile_id,Memory.source==source)): return
    text='Пример правки, утверждённой руководителем. Учитывать стиль и способ изложения; имена, сроки и факты не переносить на другие ситуации. Пример не даёт полномочий на отправку.\n'+json.dumps(correction,ensure_ascii=False)
    db.add(Memory(profile_id=action.profile_id,kind='correction',source=source,enabled=True,text=text))
