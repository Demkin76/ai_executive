"""Task sources, inbox notifications and calendar attendees."""
from alembic import op
import sqlalchemy as sa
revision='003'
down_revision='002'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('task_sources',sa.Column('id',sa.String(36),primary_key=True),sa.Column('profile_id',sa.String(36),sa.ForeignKey('profiles.id'),nullable=False),sa.Column('task_id',sa.String(36),sa.ForeignKey('tasks.id'),nullable=False),sa.Column('source_id',sa.String(100),nullable=False),sa.Column('evidence',sa.Text(),nullable=False),sa.Column('created_at',sa.String(40),nullable=False),sa.UniqueConstraint('task_id','source_id'))
    op.create_index('ix_task_sources_profile_id','task_sources',['profile_id']);op.create_index('ix_task_sources_task_id','task_sources',['task_id'])
    op.create_table('notifications',sa.Column('id',sa.String(36),primary_key=True),sa.Column('profile_id',sa.String(36),sa.ForeignKey('profiles.id'),nullable=False),sa.Column('key',sa.String(200),nullable=False,unique=True),sa.Column('title',sa.String(500),nullable=False),sa.Column('body',sa.Text(),nullable=False),sa.Column('target',sa.String(40),nullable=False),sa.Column('read',sa.Boolean(),nullable=False),sa.Column('created_at',sa.String(40),nullable=False))
    op.create_index('ix_notifications_profile_id','notifications',['profile_id'])
    op.add_column('calendar_events',sa.Column('recurrence_id',sa.String(100),nullable=True))
    constraints=sa.inspect(op.get_bind()).get_unique_constraints('calendar_events')
    old=next((c['name'] for c in constraints if c['column_names']==['uid']),None)
    with op.batch_alter_table('calendar_events',naming_convention={'uq':'uq_%(table_name)s_%(column_0_name)s'}) as batch:
        batch.drop_constraint(old or 'uq_calendar_events_uid',type_='unique')
        batch.create_unique_constraint('uq_calendar_events_profile_uid',['profile_id','uid'])
        batch.alter_column('uid',existing_type=sa.String(100),type_=sa.String(500))
    op.add_column('calendar_events' ,sa.Column('attendees',sa.JSON(),nullable=False,server_default='[]'))

def downgrade():
    with op.batch_alter_table('calendar_events') as batch:
        batch.drop_constraint('uq_calendar_events_profile_uid',type_='unique')
        batch.create_unique_constraint('uq_calendar_events_uid',['uid'])
        batch.drop_column('attendees');batch.drop_column('recurrence_id')
    op.drop_table('notifications');op.drop_table('task_sources')
