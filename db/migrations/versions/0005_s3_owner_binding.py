"""Strengthen the initially applied S3 outbox relationship without deleting data."""

from alembic import op

revision = "0005_s3_owner_binding"
down_revision = "0004_s3_replacements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_replacement_records_tenant_customer_id",
        "replacement_records",
        ["tenant_id", "customer_id", "id"],
    )
    op.drop_constraint("fk_outbox_jobs_replacement", "outbox_jobs", type_="foreignkey")
    op.create_foreign_key(
        "fk_outbox_jobs_tenant_customer_replacement",
        "outbox_jobs",
        "replacement_records",
        ["tenant_id", "customer_id", "replacement_id"],
        ["tenant_id", "customer_id", "id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_outbox_jobs_tenant_customer_replacement", "outbox_jobs", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_outbox_jobs_replacement",
        "outbox_jobs",
        "replacement_records",
        ["replacement_id"],
        ["id"],
    )
    op.drop_constraint(
        "uq_replacement_records_tenant_customer_id", "replacement_records", type_="unique"
    )
