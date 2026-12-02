"""fine diversa per una sola data

Un compito con durata (pomeriggio, pranzo) può finire a un orario diverso solo in una data, come
già succedeva per l'orario d'inizio.

Revision ID: 0006
Revises: 0005
Create Date: 2026-10-06 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0006'
down_revision: Union[str, Sequence[str], None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('override') as batch_op:
        batch_op.add_column(sa.Column('new_until_time', sa.Time(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('override') as batch_op:
        batch_op.drop_column('new_until_time')
