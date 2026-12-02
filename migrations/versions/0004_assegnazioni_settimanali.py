"""assegnazioni settimanali al posto di assegnatari fissi e regole

Chi porta, ritira e sta con i bambini si decide ogni settimana: niente più assegnatario di
default né regole per giorno della settimana. Le eccezioni "reassign" (decisioni per una data
precisa) diventano assegnazioni; le settimane che le contengono risultano già pubblicate.

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-03 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'assignment',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('task_template_id', sa.Integer(), nullable=False),
        sa.Column('date', sa.Date(), nullable=False),
        sa.Column('assignee_id', sa.Integer(), nullable=True),
        sa.Column('canteen', sa.Boolean(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('(CURRENT_TIMESTAMP)'), nullable=False),
        sa.ForeignKeyConstraint(['task_template_id'], ['task_template.id'],
                                name='fk_assignment_task_template_id_task_template', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['assignee_id'], ['person.id'], name='fk_assignment_assignee_id_person'),
        sa.ForeignKeyConstraint(['created_by'], ['person.id'], name='fk_assignment_created_by_person'),
        sa.PrimaryKeyConstraint('id', name='pk_assignment'),
        sa.UniqueConstraint('task_template_id', 'date', name='uq_assignment_task_template_id'),
    )
    op.create_table(
        'week_plan',
        sa.Column('week_start', sa.Date(), nullable=False),
        sa.Column('published_at', sa.DateTime(), nullable=False),
        sa.Column('published_by', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['published_by'], ['person.id'], name='fk_week_plan_published_by_person'),
        sa.PrimaryKeyConstraint('week_start', name='pk_week_plan'),
    )

    # Le decisioni per una data precisa restano; un pranzo lasciato a "nessuno" era la mensa
    op.execute("""
        INSERT INTO assignment (task_template_id, date, assignee_id, canteen, created_by, created_at)
        SELECT o.task_template_id, o.date, o.assignee_id,
               CASE WHEN o.assignee_id IS NULL THEN 1 ELSE 0 END, o.created_by, o.created_at
        FROM override o JOIN task_template t ON t.id = o.task_template_id
        WHERE o.kind = 'reassign' AND (o.assignee_id IS NOT NULL OR t.type = 'meal')
    """)
    op.execute("""
        INSERT INTO week_plan (week_start, published_at)
        SELECT DISTINCT date(date, 'weekday 0', '-6 days'), CURRENT_TIMESTAMP FROM assignment
    """)
    op.execute("DELETE FROM override WHERE kind = 'reassign' AND new_time IS NULL AND note IS NULL")
    op.execute("UPDATE override SET kind = 'time_change' WHERE kind = 'reassign'")

    with op.batch_alter_table('override') as batch_op:
        batch_op.drop_column('assignee_id')
    with op.batch_alter_table('task_template') as batch_op:
        batch_op.drop_column('default_assignee_id')
    op.drop_table('assignment_rule')


def downgrade() -> None:
    op.create_table(
        'assignment_rule',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('task_template_id', sa.Integer(), nullable=False),
        sa.Column('weekday', sa.Integer(), nullable=True),
        sa.Column('assignee_id', sa.Integer(), nullable=True),
        sa.Column('valid_from', sa.Date(), nullable=False),
        sa.Column('valid_to', sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(['assignee_id'], ['person.id'], ),
        sa.ForeignKeyConstraint(['task_template_id'], ['task_template.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('task_template') as batch_op:
        batch_op.add_column(sa.Column('default_assignee_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_task_template_default_assignee_id_person', 'person',
                                    ['default_assignee_id'], ['id'])
    with op.batch_alter_table('override') as batch_op:
        batch_op.add_column(sa.Column('assignee_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_override_assignee_id_person', 'person', ['assignee_id'], ['id'])

    # Le assegnazioni tornano eccezioni "reassign" (senza default, ogni data è un'eccezione)
    op.execute("""
        UPDATE override SET kind = 'reassign',
            assignee_id = (SELECT a.assignee_id FROM assignment a
                           WHERE a.task_template_id = override.task_template_id AND a.date = override.date)
        WHERE kind = 'time_change' AND EXISTS (
            SELECT 1 FROM assignment a WHERE a.task_template_id = override.task_template_id AND a.date = override.date)
    """)
    op.execute("""
        INSERT INTO override (task_template_id, date, kind, assignee_id, created_by, created_at)
        SELECT a.task_template_id, a.date, 'reassign', a.assignee_id, a.created_by, a.created_at
        FROM assignment a
        WHERE NOT EXISTS (SELECT 1 FROM override o WHERE o.task_template_id = a.task_template_id AND o.date = a.date)
    """)
    op.drop_table('week_plan')
    op.drop_table('assignment')
