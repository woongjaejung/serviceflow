"""Add durable OIDC identity, session, and authorization-attempt records."""

import sqlalchemy as sa
from alembic import op

revision = "0006_s4_auth"
down_revision = "0005_s3_owner_binding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auth_principals",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("issuer", sa.String(500), nullable=False),
        sa.Column("subject", sa.String(500), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_auth_principals_tenant"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_auth_principals_tenant_customer",
        ),
        sa.UniqueConstraint("issuer", "subject", name="uq_auth_principals_issuer_subject"),
        sa.CheckConstraint("role IN ('customer', 'agent')", name="ck_auth_principals_role"),
        sa.CheckConstraint(
            "(role = 'customer' AND customer_id IS NOT NULL) OR "
            "(role = 'agent' AND customer_id IS NULL)",
            name="ck_auth_principals_role_customer",
        ),
    )
    op.create_table(
        "auth_sessions",
        sa.Column("hash", sa.String(64), primary_key=True, nullable=False),
        sa.Column("principal_id", sa.Uuid(), nullable=False),
        sa.Column("csrf_token", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["principal_id"], ["auth_principals.id"], name="fk_auth_sessions_principal"
        ),
    )
    op.create_table(
        "login_attempts",
        sa.Column("hash", sa.String(64), primary_key=True, nullable=False),
        sa.Column("browser_hash", sa.String(64), nullable=False),
        sa.Column("nonce", sa.String(128), nullable=False),
        sa.Column("verifier", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("login_attempts")
    op.drop_table("auth_sessions")
    op.drop_table("auth_principals")
