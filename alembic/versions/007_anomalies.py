"""add anomaly_flags table

Revision ID: 007
Revises: 006
Create Date: 2026-03-12
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = '007'
down_revision = '006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'anomaly_flags',
        sa.Column('id',               UUID(as_uuid=True), primary_key=True),
        sa.Column('job_id',           UUID(as_uuid=True), nullable=False),
        sa.Column('document_id',      UUID(as_uuid=True), nullable=False),
        sa.Column('tenant_id',        sa.String(100),     nullable=False,
                  server_default='default'),

        sa.Column('anomaly_type',     sa.String(50),      nullable=False),
        sa.Column('severity',         sa.String(20),      nullable=False,
                  server_default='MEDIUM'),
        sa.Column('title',            sa.String(200),     nullable=False),
        sa.Column('description',      sa.Text(),          nullable=True),
        sa.Column('affected_clauses', sa.Text(),          nullable=True),
        sa.Column('recommendation',   sa.Text(),          nullable=True),

        sa.Column('created_at', sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_index('ix_anomaly_flags_job_id',   'anomaly_flags', ['job_id'])
    op.create_index('ix_anomaly_flags_severity', 'anomaly_flags', ['severity'])
    op.create_index('ix_anomaly_flags_type',     'anomaly_flags', ['anomaly_type'])

    # Add anomalies_count to jobs table
    op.add_column('jobs',
        sa.Column('anomalies_count', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_table('anomaly_flags')
    op.drop_column('jobs', 'anomalies_count')
