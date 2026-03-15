"""add negotiation_strategy to jobs

Revision ID: 008
Revises: 007
Create Date: 2026-03-12
"""
from alembic import op
import sqlalchemy as sa

revision = '008'
down_revision = '007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('jobs',
        sa.Column('negotiation_strategy', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('jobs', 'negotiation_strategy')
