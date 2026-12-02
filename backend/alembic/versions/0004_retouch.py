"""Skin and face retouching settings on versions."""
from alembic import op
import sqlalchemy as sa
revision='0004'
down_revision='0003'
branch_labels=None
depends_on=None
COLUMNS=('warmth','skin_tone','skin_smooth','face_slim')

def upgrade():
    for name in COLUMNS:
        op.add_column('versions',sa.Column(name,sa.Float(),nullable=False,server_default='0'))

def downgrade():
    for name in reversed(COLUMNS):
        op.drop_column('versions',name)
