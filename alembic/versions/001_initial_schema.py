"""initial schema — users, documents, jobs

Revision ID: 001
Revises:
Create Date: 2026-03-11
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = '001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── users ────────────────────────────────────────────────
    op.create_table(
        'users',
        sa.Column('id',              UUID(as_uuid=True), primary_key=True),
        sa.Column('email',           sa.String(255),     nullable=False),
        sa.Column('hashed_password', sa.Text(),          nullable=False),
        sa.Column('first_name',      sa.String(100),     nullable=False),
        sa.Column('last_name',       sa.String(100),     nullable=False),
        sa.Column('role',            sa.Enum(
            'viewer','analyst','team_lead','domain_admin','model_admin','super_admin',
            name='userrole'
        ), nullable=False, server_default='analyst'),
        sa.Column('is_active',       sa.Boolean(),       nullable=False, server_default='true'),
        sa.Column('tenant_id',       sa.String(100),     nullable=False, server_default='default'),
        sa.Column('created_at',      sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column('updated_at',      sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )
    op.create_index('ix_users_email',     'users', ['email'],     unique=True)
    op.create_index('ix_users_tenant_id', 'users', ['tenant_id'], unique=False)

    # ── documents ────────────────────────────────────────────
    op.create_table(
        'documents',
        sa.Column('id',                UUID(as_uuid=True), primary_key=True),
        sa.Column('filename',          sa.String(512),     nullable=False),
        sa.Column('original_filename', sa.String(512),     nullable=False),
        sa.Column('file_path',         sa.Text(),          nullable=False),
        sa.Column('file_extension',    sa.String(10),      nullable=False),
        sa.Column('size_bytes',        sa.Integer(),       nullable=False, server_default='0'),
        sa.Column('pages',             sa.Integer(),       nullable=True),
        sa.Column('content_hash',      sa.String(64),      nullable=True),
        sa.Column('uploaded_by',       UUID(as_uuid=True), nullable=False),
        sa.Column('tenant_id',         sa.String(100),     nullable=False, server_default='default'),
        sa.Column('created_at',        sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )
    op.create_index('ix_documents_tenant_id',    'documents', ['tenant_id'],    unique=False)
    op.create_index('ix_documents_uploaded_by',  'documents', ['uploaded_by'],  unique=False)
    op.create_index('ix_documents_content_hash', 'documents', ['content_hash'], unique=False)

    # ── jobs ─────────────────────────────────────────────────
    op.create_table(
        'jobs',
        sa.Column('id',              UUID(as_uuid=True), primary_key=True),
        sa.Column('document_id',     UUID(as_uuid=True), nullable=False),
        sa.Column('domain',          sa.String(50),      nullable=False, server_default='legal'),
        sa.Column('model_id',        sa.String(100),     nullable=True),
        sa.Column('status',          sa.Enum(
            'queued','processing','completed','failed','cancelled',
            name='jobstatus'
        ), nullable=False, server_default='queued'),
        sa.Column('progress_pct',    sa.Integer(),       nullable=False, server_default='0'),
        sa.Column('current_layer',   sa.String(100),     nullable=True),
        sa.Column('risk_score',      sa.Float(),         nullable=True),
        sa.Column('clauses_found',   sa.Integer(),       nullable=True),
        sa.Column('clauses_missing', sa.Integer(),       nullable=True),
        sa.Column('error_message',   sa.Text(),          nullable=True),
        sa.Column('created_by',      UUID(as_uuid=True), nullable=False),
        sa.Column('tenant_id',       sa.String(100),     nullable=False, server_default='default'),
        sa.Column('created_at',      sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column('started_at',      sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at',    sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_jobs_document_id', 'jobs', ['document_id'], unique=False)
    op.create_index('ix_jobs_status',      'jobs', ['status'],      unique=False)
    op.create_index('ix_jobs_tenant_id',   'jobs', ['tenant_id'],   unique=False)
    op.create_index('ix_jobs_created_by',  'jobs', ['created_by'],  unique=False)


def downgrade() -> None:
    op.drop_table('jobs')
    op.drop_table('documents')
    op.drop_table('users')
    op.execute("DROP TYPE IF EXISTS jobstatus")
    op.execute("DROP TYPE IF EXISTS userrole")
