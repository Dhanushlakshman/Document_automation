"""PRD changes: contract/booking fields, per-tenant permissions, Void, per-container documents

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

TRIGGERS = ('document_confirmed_no_update', 'document_confirmed_no_delete')

UPDATE_TRIGGER = """
CREATE TRIGGER document_confirmed_no_update
BEFORE UPDATE ON document
WHEN OLD.status = 'Confirmed' AND NOT (
    NEW.status IN ('Superseded', 'Void')
    AND NEW.tenant_id IS OLD.tenant_id AND NEW.shipment_id IS OLD.shipment_id
    AND NEW.doc_type IS OLD.doc_type AND NEW.sub_key IS OLD.sub_key AND NEW.number IS OLD.number
    AND NEW.revision IS OLD.revision AND NEW.doc_date IS OLD.doc_date
    AND NEW.field_snapshot IS OLD.field_snapshot
    AND NEW.file_id IS OLD.file_id AND NEW.pdf_file_id IS OLD.pdf_file_id
    AND NEW.confirmed_by IS OLD.confirmed_by AND NEW.confirmed_at IS OLD.confirmed_at
)
BEGIN
    SELECT RAISE(ABORT, 'confirmed document is immutable; create a revision');
END;
"""
DELETE_TRIGGER = """
CREATE TRIGGER document_confirmed_no_delete
BEFORE DELETE ON document
WHEN OLD.status IN ('Confirmed', 'Superseded', 'Void')
BEGIN
    SELECT RAISE(ABORT, 'confirmed document cannot be deleted');
END;
"""


def upgrade() -> None:
    for t in TRIGGERS:
        op.execute(f'DROP TRIGGER IF EXISTS {t}')

    with op.batch_alter_table('tenant') as b:
        b.add_column(sa.Column('phone', sa.String(60), nullable=False, server_default=''))
        b.add_column(sa.Column('authorised_signatory', sa.String(120), nullable=False, server_default=''))
        b.add_column(sa.Column('remarks_clause', sa.Text(), nullable=False, server_default=''))

    with op.batch_alter_table('commodity') as b:
        b.add_column(sa.Column('scrap_type', sa.String(20), nullable=False, server_default='Unshredded'))
        b.add_column(sa.Column('physical_form', sa.String(40), nullable=False, server_default='Solid'))

    with op.batch_alter_table('shipment') as b:
        b.add_column(sa.Column('sc_date', sa.Date(), nullable=True))
        b.add_column(sa.Column('incoterm', sa.String(30), nullable=False, server_default='EX-YARD'))
        b.add_column(sa.Column('payment_terms', sa.Text(), nullable=False, server_default=''))
        b.add_column(sa.Column('advance_amount', sa.String(40), nullable=True))
        b.add_column(sa.Column('advance_pct', sa.String(40), nullable=True))
        b.add_column(sa.Column('packing', sa.String(20), nullable=False, server_default='Loose'))
        b.add_column(sa.Column('shipment_term', sa.String(60), nullable=False, server_default='Prompt Shipment'))
        b.add_column(sa.Column('job_no', sa.String(60), nullable=True))
        b.add_column(sa.Column('carrier_ref', sa.String(60), nullable=True))
        b.add_column(sa.Column('booking_issue_date', sa.Date(), nullable=True))
        b.add_column(sa.Column('booking_date', sa.Date(), nullable=True))
        b.add_column(sa.Column('eta', sa.Date(), nullable=True))
        b.add_column(sa.Column('cut_off', sa.Date(), nullable=True))
        b.add_column(sa.Column('final_destination', sa.String(120), nullable=True))
        b.add_column(sa.Column('booking_count', sa.Integer(), nullable=True))
        b.add_column(sa.Column('booking_size', sa.String(10), nullable=True))
        b.add_column(sa.Column('weight_limit_kg', sa.String(40), nullable=True))
        b.add_column(sa.Column('booking_file_id', sa.Integer(), nullable=True))
        b.create_foreign_key('fk_shipment_booking_file', 'file_object', ['booking_file_id'], ['id'])

    op.create_table(
        'role_permission',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('tenant_id', sa.Integer(), sa.ForeignKey('tenant.id'), nullable=False),
        sa.Column('role', sa.String(20), nullable=False),
        sa.Column('permission', sa.String(30), nullable=False),
        sa.UniqueConstraint('tenant_id', 'role', 'permission', name='uq_role_permission'),
    )
    op.create_index('ix_role_permission_tenant_id', 'role_permission', ['tenant_id'])

    # document: sub_key + doc_date, Void status, wider unique constraint
    with op.batch_alter_table('document') as b:
        b.add_column(sa.Column('sub_key', sa.String(30), nullable=False, server_default=''))
        b.add_column(sa.Column('doc_date', sa.Date(), nullable=True))
        b.drop_constraint('uq_document_revision', type_='unique')
        b.drop_constraint('ck_document_status', type_='check')
        b.create_unique_constraint('uq_document_revision',
                                   ['tenant_id', 'shipment_id', 'doc_type', 'sub_key', 'revision'])
        b.create_check_constraint('ck_document_status',
                                  "status IN ('Draft','Checked','Confirmed','Superseded','Void')")

    op.execute(UPDATE_TRIGGER)
    op.execute(DELETE_TRIGGER)


def downgrade() -> None:
    raise NotImplementedError("Downgrade from 0003 is not supported")
