"""number_series.period_key: remembers which month/year the counter belongs to

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('number_series') as batch:
        batch.add_column(sa.Column('period_key', sa.String(length=10), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('number_series') as batch:
        batch.drop_column('period_key')
