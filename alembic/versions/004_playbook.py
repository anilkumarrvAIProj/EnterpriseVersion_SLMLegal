"""add playbook comparison columns to clause_results

Revision ID: 004
Revises: 003
Create Date: 2026-03-12
"""
from alembic import op
import sqlalchemy as sa

revision = '004'
down_revision = '003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('clause_results',
        sa.Column('playbook_verdict',      sa.String(20), nullable=True))
    op.add_column('clause_results',
        sa.Column('deviation_summary',     sa.Text(),     nullable=True))
    op.add_column('clause_results',
        sa.Column('negotiation_priority',  sa.Integer(),  nullable=True))

    # Add negotiation_summary to jobs table
    op.add_column('jobs',
        sa.Column('negotiation_summary',   sa.Text(),     nullable=True))

    op.create_index(
        'ix_clause_results_playbook_verdict',
        'clause_results',
        ['playbook_verdict']
    )
    op.create_index(
        'ix_clause_results_negotiation_priority',
        'clause_results',
        ['negotiation_priority']
    )


def downgrade() -> None:
    op.drop_index('ix_clause_results_negotiation_priority', 'clause_results')
    op.drop_index('ix_clause_results_playbook_verdict',     'clause_results')
    op.drop_column('clause_results', 'playbook_verdict')
    op.drop_column('clause_results', 'deviation_summary')
    op.drop_column('clause_results', 'negotiation_priority')
    op.drop_column('jobs',           'negotiation_summary')
