"""Separate manual customer records from account-linked customer records."""

from alembic import op
import sqlalchemy as sa


revision = "029ca77ab041"
down_revision = "eff54357eb71"
branch_labels = None
depends_on = None

NAMING = {"uq": "uq_%(table_name)s_%(column_0_N_name)s"}


def upgrade():
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        # PostgreSQL named the originally unnamed constraint in revision 1.
        constraints = sa.inspect(connection).get_unique_constraints("customers")
        name, = (c["name"] for c in constraints if c["column_names"] == ["business_id", "email"])
        op.drop_constraint(name, "customers", type_="unique")
    else:
        with op.batch_alter_table("customers", naming_convention=NAMING) as batch:
            batch.drop_constraint("uq_customers_business_id_email", type_="unique")
    op.create_index("ix_customers_business_email", "customers", ["business_id", "email"])
    op.create_index(
        "uq_customers_manual_email", "customers", ["business_id", "email"],
        unique=True, sqlite_where=sa.text("user_id IS NULL"), postgresql_where=sa.text("user_id IS NULL"),
    )


def downgrade():
    with op.batch_alter_table("customers", naming_convention=NAMING) as batch:
        batch.drop_index("uq_customers_manual_email")
        batch.drop_index("ix_customers_business_email")
        batch.create_unique_constraint("uq_customers_business_id_email", ["business_id", "email"])
