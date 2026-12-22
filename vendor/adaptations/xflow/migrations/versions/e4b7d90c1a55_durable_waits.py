"""durable_waits — une attente survit à un redémarrage

Revision ID: e4b7d90c1a55
Revises: c7a1e5d2f904
Create Date: 2026-12-23 00:00:00

`xflow_runs.resume_at` : quand reprendre un run suspendu par une attente. `touched_at` : sa dernière écriture, pour reconnaître celui dont le
processus est mort. Idempotent : les colonnes peuvent déjà exister (base neuve, créée par `Base.metadata.create_all`).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e4b7d90c1a55'
down_revision: Union[str, Sequence[str], None] = 'c7a1e5d2f904'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = 'ix_xflow_runs_resume_at'


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if 'xflow_runs' not in inspector.get_table_names():
        return
    have = {c['name'] for c in inspector.get_columns('xflow_runs')}
    for name in ('resume_at', 'touched_at'):
        if name not in have:
            op.add_column('xflow_runs', sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    if INDEX not in {i['name'] for i in inspector.get_indexes('xflow_runs')}:
        op.create_index(INDEX, 'xflow_runs', ['resume_at'])


def downgrade() -> None:
    op.drop_index(INDEX, table_name='xflow_runs')
    op.drop_column('xflow_runs', 'touched_at')
    op.drop_column('xflow_runs', 'resume_at')
