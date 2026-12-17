"""FTS5 full-text index for shipments and documents (SQLite). Filled by services/search.py.

Revision ID: 0005
Revises: 0004
"""
from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE VIRTUAL TABLE search_index USING fts5("
        "tenant_id UNINDEXED, shipment_id UNINDEXED, kind UNINDEXED, ref UNINDEXED, title, body, "
        "tokenize='porter unicode61')")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS search_index")
