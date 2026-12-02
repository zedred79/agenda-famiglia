"""luogo del giorno per pranzo e pomeriggio

Pranzo e pomeriggio non hanno più un luogo fisso: si decide data per data (activity_day), come la
mensa, che passa dall'assegnazione del compito al giorno dell'attività. Le date già decise tengono il
luogo che avevano.

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-03 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'activity_day',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('activity_id', sa.Integer(), nullable=False),
        sa.Column('date', sa.Date(), nullable=False),
        sa.Column('place_id', sa.Integer(), nullable=True),
        sa.Column('canteen', sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(['activity_id'], ['activity.id'], name='fk_activity_day_activity_id_activity',
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['place_id'], ['place.id'], name='fk_activity_day_place_id_place'),
        sa.PrimaryKeyConstraint('id', name='pk_activity_day'),
        sa.UniqueConstraint('activity_id', 'date', name='uq_activity_day_activity_id'),
    )
    # Mensa: dall'assegnazione del pranzo al giorno dell'attività
    op.execute("""
        INSERT INTO activity_day (activity_id, date, place_id, canteen)
        SELECT DISTINCT t.activity_id, a.date, NULL, 1
        FROM assignment a JOIN task_template t ON t.id = a.task_template_id
        WHERE a.canteen = 1
    """)
    # Le date già decise di pranzo e pomeriggio tengono il luogo che avevano
    op.execute("""
        INSERT INTO activity_day (activity_id, date, place_id, canteen)
        SELECT DISTINCT t.activity_id, a.date, act.place_id, 0
        FROM assignment a
        JOIN task_template t ON t.id = a.task_template_id
        JOIN activity act ON act.id = t.activity_id
        WHERE act.kind IN ('meal', 'afternoon') AND act.place_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM activity_day d WHERE d.activity_id = t.activity_id AND d.date = a.date)
    """)
    op.execute("DELETE FROM assignment WHERE canteen = 1")
    with op.batch_alter_table('assignment') as batch_op:
        batch_op.drop_column('canteen')
    op.execute("UPDATE activity SET place_id = NULL WHERE kind IN ('meal', 'afternoon')")


def downgrade() -> None:
    with op.batch_alter_table('assignment') as batch_op:
        batch_op.add_column(sa.Column('canteen', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("""
        INSERT INTO assignment (task_template_id, date, assignee_id, canteen, created_at)
        SELECT t.id, d.date, NULL, 1, CURRENT_TIMESTAMP
        FROM activity_day d JOIN task_template t ON t.activity_id = d.activity_id
        WHERE d.canteen = 1 AND t.type = 'meal'
          AND NOT EXISTS (SELECT 1 FROM assignment a WHERE a.task_template_id = t.id AND a.date = d.date)
    """)
    # Il luogo fisso torna quello usato più di recente
    op.execute("""
        UPDATE activity SET place_id = (
            SELECT d.place_id FROM activity_day d
            WHERE d.activity_id = activity.id AND d.place_id IS NOT NULL ORDER BY d.date DESC LIMIT 1)
        WHERE kind IN ('meal', 'afternoon') AND place_id IS NULL
    """)
    op.drop_table('activity_day')
