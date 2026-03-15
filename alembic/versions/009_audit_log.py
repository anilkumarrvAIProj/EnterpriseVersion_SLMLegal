"""audit_log table — H8 compliance audit trail

Revision ID: 009
Revises: 008
Create Date: 2026-03-15
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision    = '009'
down_revision = '008'
branch_labels = None
depends_on    = None


def upgrade() -> None:
    op.create_table(
        'audit_logs',
        sa.Column('id',            UUID(as_uuid=True), primary_key=True),
        sa.Column('user_id',       sa.String(100),     nullable=False),
        sa.Column('user_email',    sa.String(255),     nullable=False),
        sa.Column('tenant_id',     sa.String(100),     nullable=False),
        sa.Column('ip_address',    sa.String(45),      nullable=True),
        sa.Column('action',        sa.String(100),     nullable=False),
        sa.Column('resource_type', sa.String(100),     nullable=True),
        sa.Column('resource_id',   sa.String(200),     nullable=True),
        sa.Column('detail',        sa.Text(),          nullable=True),
        sa.Column('success',       sa.Boolean(),       nullable=False, server_default='true'),
        sa.Column('error_msg',     sa.Text(),          nullable=True),
        sa.Column('created_at',    sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )
    op.create_index('ix_audit_logs_user_id',       'audit_logs', ['user_id'])
    op.create_index('ix_audit_logs_tenant_id',     'audit_logs', ['tenant_id'])
    op.create_index('ix_audit_logs_action',        'audit_logs', ['action'])
    op.create_index('ix_audit_logs_created_at',    'audit_logs', ['created_at'])
    op.create_index('ix_audit_tenant_action',      'audit_logs', ['tenant_id', 'action'])
    op.create_index('ix_audit_tenant_ts',          'audit_logs', ['tenant_id', 'created_at'])


def downgrade() -> None:
    op.drop_table('audit_logs')
