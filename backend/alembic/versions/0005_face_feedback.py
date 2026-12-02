"""Member feedback on automatic face matches (scores only), for checking thresholds."""
from alembic import op
import sqlalchemy as sa
revision='0005'
down_revision='0004'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('face_feedback',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('album_id',sa.String(36),sa.ForeignKey('albums.id',ondelete='CASCADE'),nullable=False),
        sa.Column('kind',sa.String(20),nullable=False),
        sa.Column('outcome',sa.String(20),nullable=False),
        sa.Column('score',sa.Float(),nullable=True),
        sa.Column('top3',sa.Float(),nullable=True),
        sa.Column('margin',sa.Float(),nullable=True),
        sa.Column('true_score',sa.Float(),nullable=True),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False))
    op.create_index('ix_face_feedback_album_id','face_feedback',['album_id'])

def downgrade():
    op.drop_index('ix_face_feedback_album_id','face_feedback')
    op.drop_table('face_feedback')
