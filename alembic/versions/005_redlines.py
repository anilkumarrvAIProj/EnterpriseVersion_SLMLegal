"""add redline columns to clause_results

Revision ID: 005
Revises: 004
Create Date: 2026-03-12
"""
from alembic import op
import sqlalchemy as sa

revision = '005'
down_revision = '004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('clause_results',
        sa.Column('suggested_text',      sa.Text(),      nullable=True))
    op.add_column('clause_results',
        sa.Column('redline_instruction', sa.Text(),      nullable=True))
    op.add_column('clause_results',
        sa.Column('redline_status',      sa.String(20),  nullable=True))

    # Add redline_summary to jobs table
    op.add_column('jobs',
        sa.Column('redline_summary', sa.Text(), nullable=True))

    op.create_index(
        'ix_clause_results_redline_status',
        'clause_results',
        ['redline_status']
    )


def downgrade() -> None:
    op.drop_index('ix_clause_results_redline_status', 'clause_results')
    op.drop_column('clause_results', 'suggested_text')
    op.drop_column('clause_results', 'redline_instruction')
    op.drop_column('clause_results', 'redline_status')
    op.drop_column('jobs',           'redline_summary')
