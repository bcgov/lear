"""add_meta_column_to_reviews

Revision ID: bb7e6cf7dc91
Revises: 7ab9e063925f
Create Date: 2026-12-12 21:43:51.000000

"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'bb7e6cf7dc91'
down_revision = '7ab9e063925f'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'reviews',
        sa.Column('meta', postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )


def downgrade():
    op.drop_column('reviews', 'meta')
