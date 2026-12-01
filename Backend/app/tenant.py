from contextlib import contextmanager
from sqlalchemy import text
from app.db import SessionLocal

DEFAULT_TENANT_ID = "tenant-default"


@contextmanager
def tenant_session(tenant_id: str = DEFAULT_TENANT_ID):
    """
    Opens a session and establishes the trusted tenant context for this
    transaction, per the guide's RLS pattern (SET LOCAL app.tenant_id).
    Must be called before any tenant-scoped query in the same transaction.
    """
    session = SessionLocal()
    try:
        # PostgreSQL provides transaction-local tenant settings for RLS.
        # SQLite is supported for local development and has no equivalent;
        # database-level isolation is therefore only enforced on PostgreSQL.
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            session.execute(text("SET LOCAL app.tenant_id = :tid"), {"tid": tenant_id})
        yield session
    finally:
        session.close()