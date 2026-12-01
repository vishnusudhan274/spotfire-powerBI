import os
from sqlalchemy import text

TENANT_TABLES = [
    "project",
    "application",
    "snapshot",
    "object",
    "upload_session",
    "run",
    "stage",
    "run_event",
    "validation_metric",
    "journey",
    "journey_step",
    "decision",
    "decision_audit",
    "certification_gate",
    "certification",
    "outbox",
]


def set_tenant_context(session, tenant_id: str):
    """
    Sets transaction-local configuration for PostgreSQL Row-Level Security.
    """
    if not tenant_id or not str(tenant_id).strip():
        raise ValueError("tenant_id must be a non-empty string to establish database context.")

    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        session.execute(
            text("SELECT set_config('app.current_tenant_id', :tenant_id, true)"),
            {"tenant_id": str(tenant_id).strip()},
        )


def apply_rls_policies(admin_engine):
    """
    Enforces fail-closed RLS on app_runtime while allowing setup/seed via admin role.
    """
    with admin_engine.connect() as conn:
        for table in TENANT_TABLES:
            # Enable RLS
            conn.execute(text(f'ALTER TABLE IF EXISTS "{table}" ENABLE ROW LEVEL SECURITY;'))
            
            # Drop previous policies
            conn.execute(text(f'DROP POLICY IF EXISTS tenant_isolation_policy ON "{table}";'))
            conn.execute(text(f'DROP POLICY IF EXISTS tenant_bypass_admin ON "{table}";'))
            
            # Policy 1: Fail-closed tenant isolation for runtime users
            conn.execute(
                text(
                    f"""
                    CREATE POLICY tenant_isolation_policy ON "{table}"
                    FOR ALL
                    TO app_runtime
                    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))
                    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
                    """
                )
            )

            # Policy 2: Allow admin/postgres superuser to seed and inspect
            conn.execute(
                text(
                    f"""
                    CREATE POLICY tenant_bypass_admin ON "{table}"
                    FOR ALL
                    TO postgres
                    USING (true)
                    WITH CHECK (true);
                    """
                )
            )

            # Tenant index for high query performance
            conn.execute(
                text(
                    f'CREATE INDEX IF NOT EXISTS "ix_{table}_tenant_id" ON "{table}" (tenant_id);'
                )
            )
        conn.commit()
    print("PostgreSQL fail-closed RLS policies applied successfully across all tenant tables.")