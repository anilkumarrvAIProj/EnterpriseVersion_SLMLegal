"""add clause_results table

Revision ID: 002
Revises: 001
Create Date: 2026-03-11
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = '002'
down_revision = '001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'clause_results',
        sa.Column('id',               UUID(as_uuid=True), primary_key=True),
        sa.Column('job_id',           UUID(as_uuid=True), nullable=False),
        sa.Column('document_id',      UUID(as_uuid=True), nullable=False),
        sa.Column('tenant_id',        sa.String(100),     nullable=False,
                  server_default='default'),

        # Clause identity
        sa.Column('clause_id',        sa.String(100),     nullable=False),
        sa.Column('clause_name',      sa.String(255),     nullable=False),
        sa.Column('category',         sa.String(50),      nullable=False),
        sa.Column('risk_weight',      sa.Integer(),       nullable=False,
                  server_default='5'),

        # L1 Detection
        sa.Column('found',            sa.Boolean(),       nullable=False,
                  server_default='false'),
        sa.Column('confidence',       sa.Float(),         nullable=True),
        sa.Column('chunks_checked',   sa.Integer(),       nullable=True),
        sa.Column('chunks_confirmed', sa.Integer(),       nullable=True),
        sa.Column('risk_contribution',sa.Float(),         nullable=True),
        sa.Column('raw_response',     sa.Text(),          nullable=True),

        # Stage 2+ extraction fields (null until Stage 2)
        sa.Column('extracted_text',   sa.Text(),          nullable=True),
        sa.Column('section_reference',sa.String(100),     nullable=True),
        sa.Column('page_number',      sa.Integer(),       nullable=True),
        sa.Column('char_start',       sa.Integer(),       nullable=True),
        sa.Column('char_end',         sa.Integer(),       nullable=True),

        sa.Column('created_at', sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_index('ix_clause_results_job_id',      'clause_results', ['job_id'])
    op.create_index('ix_clause_results_document_id', 'clause_results', ['document_id'])
    op.create_index('ix_clause_results_clause_id',   'clause_results', ['clause_id'])
    op.create_index('ix_clause_results_tenant_id',   'clause_results', ['tenant_id'])


def downgrade() -> None:
    op.drop_table('clause_results')
