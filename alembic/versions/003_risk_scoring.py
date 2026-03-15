"""add risk scoring columns to clause_results

Revision ID: 003
Revises: 002
Create Date: 2026-03-12
"""
from alembic import op
import sqlalchemy as sa

revision = '003'
down_revision = '002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('clause_results',
        sa.Column('risk_score',     sa.Float(), nullable=True))
    op.add_column('clause_results',
        sa.Column('risk_rationale', sa.Text(),  nullable=True))
    op.add_column('clause_results',
        sa.Column('exposure_amount',sa.Float(), nullable=True))

    # Add executive_summary to jobs table
    op.add_column('jobs',
        sa.Column('executive_summary', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('clause_results', 'risk_score')
    op.drop_column('clause_results', 'risk_rationale')
    op.drop_column('clause_results', 'exposure_amount')
    op.drop_column('jobs', 'executive_summary')
