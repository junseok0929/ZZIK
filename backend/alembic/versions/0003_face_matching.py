"""On-server face matching: album switch and member-confirmed face vectors per person."""
from alembic import op
import sqlalchemy as sa
revision='0003'
down_revision='0002'
branch_labels=None
depends_on=None

def upgrade():
    op.add_column('albums',sa.Column('face_matching',sa.Boolean(),nullable=False,server_default=sa.true()))
    op.add_column('people',sa.Column('face_samples',sa.JSON(),nullable=True))

def downgrade():
    op.drop_column('people','face_samples')
    op.drop_column('albums','face_matching')
