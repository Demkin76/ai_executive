from alembic import context
from app.db import engine, Base
from app import models
config=context.config
def run():
    with engine.connect() as conn:
        context.configure(connection=conn,target_metadata=Base.metadata,render_as_batch=engine.dialect.name=='sqlite')
        with context.begin_transaction(): context.run_migrations()
run()
