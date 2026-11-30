"""limit max weeks to 20

Revision ID: 7a7d3e6679ad
Revises: 3c8dcad76508
Create Date: 2026-11-30 15:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7a7d3e6679ad"
down_revision: str | Sequence[str] | None = "3c8dcad76508"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (table, column, constraint) of each maximum number of weeks.
MAX_WEEKS = [
    ("stores", "default_max_weeks", "ck_stores_default_max_weeks_range"),
    ("store_customers", "max_weeks", "ck_store_customers_max_weeks_range"),
]


def upgrade() -> None:
    """Lower every maximum above 20 weeks to 20, about 5 months, and keep it there."""
    for table, column, constraint in MAX_WEEKS:
        op.execute(f"UPDATE {table} SET {column} = 20 WHERE {column} > 20")
        op.drop_constraint(op.f(constraint), table, type_="check")
        op.create_check_constraint(op.f(constraint), table, f"{column} BETWEEN 1 AND 20")


def downgrade() -> None:
    """Allow 99 weeks again. The maximums lowered to 20 stay at 20."""
    for table, column, constraint in MAX_WEEKS:
        op.drop_constraint(op.f(constraint), table, type_="check")
        op.create_check_constraint(op.f(constraint), table, f"{column} BETWEEN 1 AND 99")
