"""party contact person / mobile / email; shipment.container_size

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('party') as b:
        b.add_column(sa.Column('contact_person', sa.String(120), nullable=False, server_default=''))
        b.add_column(sa.Column('mobile', sa.String(60), nullable=False, server_default=''))
        b.add_column(sa.Column('email', sa.String(200), nullable=False, server_default=''))
    with op.batch_alter_table('shipment') as b:
        b.add_column(sa.Column('container_size', sa.String(10), nullable=False, server_default='20'))


def downgrade() -> None:
    raise NotImplementedError
