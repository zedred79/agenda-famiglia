"""casa e destinazione dopo il ritiro

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-02 15:49:50.506630

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("person", schema=None) as batch_op:
        batch_op.add_column(sa.Column("home_place_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key("fk_person_home_place_id_place", "place", ["home_place_id"], ["id"])

    with op.batch_alter_table("task_template", schema=None) as batch_op:
        batch_op.add_column(sa.Column("then_place_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key("fk_task_template_then_place_id_place", "place", ["then_place_id"], ["id"])

    with op.batch_alter_table("one_off_task", schema=None) as batch_op:
        batch_op.add_column(sa.Column("then_place_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key("fk_one_off_task_then_place_id_place", "place", ["then_place_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("one_off_task", schema=None) as batch_op:
        batch_op.drop_constraint("fk_one_off_task_then_place_id_place", type_="foreignkey")
        batch_op.drop_column("then_place_id")

    with op.batch_alter_table("task_template", schema=None) as batch_op:
        batch_op.drop_constraint("fk_task_template_then_place_id_place", type_="foreignkey")
        batch_op.drop_column("then_place_id")

    with op.batch_alter_table("person", schema=None) as batch_op:
        batch_op.drop_constraint("fk_person_home_place_id_place", type_="foreignkey")
        batch_op.drop_column("home_place_id")
