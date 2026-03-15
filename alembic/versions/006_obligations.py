"""add obligations table

Revision ID: 006
Revises: 005
Create Date: 2026-03-12
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = '006'
down_revision = '005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'obligations',
        sa.Column('id',                UUID(as_uuid=True), primary_key=True),
        sa.Column('job_id',            UUID(as_uuid=True), nullable=False),
        sa.Column('document_id',       UUID(as_uuid=True), nullable=False),
        sa.Column('tenant_id',         sa.String(100),     nullable=False,
                  server_default='default'),
        sa.Column('clause_id',         sa.String(100),     nullable=True),

        # Obligation content
        sa.Column('obligation_text',   sa.Text(),          nullable=False),
        sa.Column('obligation_type',   sa.String(30),      nullable=False),
        sa.Column('obligated_party',   sa.String(20),      nullable=False),
        sa.Column('due_date',          sa.String(200),     nullable=True),
        sa.Column('trigger_condition', sa.String(300),     nullable=True),
        sa.Column('severity',          sa.String(20),      nullable=False,
                  server_default='MEDIUM'),
        sa.Column('is_recurring',      sa.Boolean(),       nullable=False,
                  server_default='false'),

        sa.Column('created_at', sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )

    op.create_index('ix_obligations_job_id',      'obligations', ['job_id'])
    op.create_index('ix_obligations_document_id', 'obligations', ['document_id'])
    op.create_index('ix_obligations_tenant_id',   'obligations', ['tenant_id'])
    op.create_index('ix_obligations_type',        'obligations', ['obligation_type'])
    op.create_index('ix_obligations_party',       'obligations', ['obligated_party'])
    op.create_index('ix_obligations_severity',    'obligations', ['severity'])

    # Add obligations_count to jobs table
    op.add_column('jobs',
        sa.Column('obligations_count', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_table('obligations')
    op.drop_column('jobs', 'obligations_count')
