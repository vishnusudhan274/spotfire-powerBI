
import os
from typing import Generator

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from sqlalchemy.pool import NullPool

load_dotenv()


def normalize_postgres_url(raw_url: str | None) -> str | None:
    """
    Normalizes PostgreSQL connection strings for Neon serverless compatibility:
    1. Converts 'postgres://' or 'postgresql+asyncpg://' schemes to SQLAlchemy's expected 'postgresql://'.
    2. Ensures 'sslmode=require' is appended for remote/cloud endpoints (e.g. Neon).
    """
    if not raw_url:
        return raw_url

    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    elif url.startswith("postgresql+asyncpg://"):
        url = "postgresql://" + url[len("postgresql+asyncpg://"):]

    is_local = "localhost" in url or "127.0.0.1" in url
    if not is_local and "sslmode=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}sslmode=require"

    return url


# Neon dual connection strings:
# 1. DATABASE_URL: Pooled endpoint (-pooler) for runtime queries via PgBouncer.
DATABASE_URL = normalize_postgres_url(os.getenv("DATABASE_URL"))

# 2. DIRECT_URL: Direct unpooled endpoint (without -pooler) for migrations & DDL.
# Falls back to MIGRATION_DATABASE_URL or DATABASE_URL if DIRECT_URL is unset.
DIRECT_URL = normalize_postgres_url(
    os.getenv("DIRECT_URL")
    or os.getenv("MIGRATION_DATABASE_URL")
    or os.getenv("DATABASE_URL")
)
MIGRATION_DATABASE_URL = DIRECT_URL

if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is not set in .env"
    )

# Explicit SSL connect_args for psycopg2 on remote hosts
runtime_connect_args = (
    {"sslmode": "require"}
    if DATABASE_URL and "localhost" not in DATABASE_URL and "127.0.0.1" not in DATABASE_URL
    else {}
)

migration_connect_args = (
    {"sslmode": "require"}
    if DIRECT_URL and "localhost" not in DIRECT_URL and "127.0.0.1" not in DIRECT_URL
    else {}
)

# Runtime engine (pooled connection for high concurrency)
engine = create_engine(
    DATABASE_URL,
    echo=False,
    future=True,
    connect_args=runtime_connect_args,
    pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
    max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),
    pool_recycle=int(os.getenv("DB_POOL_RECYCLE", "300")),
    pool_pre_ping=True,
)

# Migration engine (direct unpooled connection with NullPool to avoid transaction-pooler DDL locks)
migration_engine = create_engine(
    MIGRATION_DATABASE_URL,
    echo=False,
    future=True,
    connect_args=migration_connect_args,
    poolclass=NullPool,
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    future=True,
)

Base = declarative_base()


def get_db() -> Generator[Session, None, None]:
    """
    Standard FastAPI dependency to yield database sessions per request.
    """
    db = SessionLocal()

    try:
        yield db

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()


def get_db_session() -> Generator[Session, None, None]:
    """
    Alias generator for backward compatibility.
    """
    yield from get_db()


def ensure_schema_compatibility():
    """
    Self-healing migration: aligns legacy PostgreSQL columns with
    the runtime models.

    This function is intentionally idempotent.

    Existing tables and columns are preserved.

    The migration_state table stores the persisted Migration
    Workbench state separately from the pipeline RunRecord.

    RunRecord:
        Stores the actual 11-stage backend pipeline execution.

    migration_state:
        Stores the user's Migration Workbench state, including
        Stage 1-7, selected view, snapshot, completed stages,
        source file and active run.
    """

    with migration_engine.begin() as conn:

        # ---------------------------------------------------------
        # Application compatibility
        # ---------------------------------------------------------
        conn.execute(
            text(
                """
                ALTER TABLE application
                ADD COLUMN IF NOT EXISTS created_at
                    TIMESTAMPTZ DEFAULT NOW(),
                ADD COLUMN IF NOT EXISTS description
                    TEXT;
                """
            )
        )

        # ---------------------------------------------------------
        # Project compatibility
        # ---------------------------------------------------------
        conn.execute(
            text(
                """
                ALTER TABLE project
                ADD COLUMN IF NOT EXISTS created_at
                    TIMESTAMPTZ DEFAULT NOW(),
                ADD COLUMN IF NOT EXISTS description
                    TEXT;
                """
            )
        )

        # ---------------------------------------------------------
        # Run compatibility
        # ---------------------------------------------------------
        conn.execute(
            text(
                """
                ALTER TABLE run
                ADD COLUMN IF NOT EXISTS project_id
                    VARCHAR DEFAULT 'proj-global-fin',
                ADD COLUMN IF NOT EXISTS snapshot_id
                    VARCHAR,
                ADD COLUMN IF NOT EXISTS created_at
                    TIMESTAMPTZ DEFAULT NOW();
                """
            )
        )

        # ---------------------------------------------------------
        # Review decision compatibility
        #
        # Human-review decisions generated by Detect/Repair need
        # to be tied to the exact migration run.
        #
        # Nullable is intentional so existing review decisions
        # remain valid after this schema upgrade.
        # ---------------------------------------------------------
        conn.execute(
            text(
                """
                ALTER TABLE review_decision
                ADD COLUMN IF NOT EXISTS run_id VARCHAR;
                """
            )
        )

        # Index is also self-healing.
        conn.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS
                    ix_review_decision_run_id
                ON review_decision (run_id);
                """
            )
        )

        # ---------------------------------------------------------
        # Object compatibility
        # ---------------------------------------------------------
        conn.execute(
            text(
                """
                ALTER TABLE object
                ADD COLUMN IF NOT EXISTS name
                    VARCHAR DEFAULT 'Unnamed Object',
                ADD COLUMN IF NOT EXISTS sub_type
                    VARCHAR,
                ADD COLUMN IF NOT EXISTS source_container
                    VARCHAR,
                ADD COLUMN IF NOT EXISTS source_locator
                    VARCHAR DEFAULT '',
                ADD COLUMN IF NOT EXISTS expression_or_code
                    TEXT,
                ADD COLUMN IF NOT EXISTS complexity_score
                    INTEGER DEFAULT 3,
                ADD COLUMN IF NOT EXISTS upstream_count
                    INTEGER DEFAULT 0,
                ADD COLUMN IF NOT EXISTS downstream_count
                    INTEGER DEFAULT 0,
                ADD COLUMN IF NOT EXISTS notes
                    TEXT;

                ALTER TABLE object
                ALTER COLUMN source_locator DROP NOT NULL;
                """
            )
        )

        # ---------------------------------------------------------
        # Target model table
        # ---------------------------------------------------------
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS target_model (
                    id VARCHAR PRIMARY KEY,
                    tenant_id VARCHAR NOT NULL,
                    project_id VARCHAR NOT NULL,
                    application_id VARCHAR NOT NULL,
                    run_id VARCHAR,
                    snapshot_id VARCHAR NOT NULL,
                    model_name VARCHAR NOT NULL,
                    model_format VARCHAR NOT NULL
                        DEFAULT 'TARGET_MODEL_JSON',
                    generator_version VARCHAR NOT NULL
                        DEFAULT 'target-model-generator-v1',
                    status VARCHAR NOT NULL
                        DEFAULT 'GENERATED',
                    deployment_status VARCHAR NOT NULL
                        DEFAULT 'NOT_DEPLOYED',
                    definition JSONB NOT NULL,
                    deployment_metadata JSONB,
                    error_message TEXT,
                    created_at TIMESTAMPTZ
                        DEFAULT NOW(),
                    updated_at TIMESTAMPTZ
                        DEFAULT NOW()
                );
                """
            )
        )

        # ---------------------------------------------------------
        # Migration Workbench state
        #
        # IMPORTANT:
        # This is NOT a replacement for RunRecord.
        #
        # RunRecord:
        #   Actual backend pipeline execution state.
        #
        # migration_state:
        #   UI/workflow state that must survive browser refresh.
        #
        # One row exists for each tenant/project/application
        # combination.
        # ---------------------------------------------------------
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS migration_state (
                    id VARCHAR PRIMARY KEY,

                    tenant_id VARCHAR NOT NULL,

                    project_id VARCHAR NOT NULL,

                    application_id VARCHAR NOT NULL,

                    current_stage INTEGER NOT NULL
                        DEFAULT 1,

                    current_view VARCHAR NOT NULL
                        DEFAULT 'workspace',

                    snapshot_id VARCHAR,

                    source_file_name VARCHAR,

                    source_file_size BIGINT,

                    active_run_id VARCHAR,

                    run_status VARCHAR NOT NULL
                        DEFAULT 'IN_RUN',

                    completed_stages JSONB NOT NULL
                        DEFAULT '[]'::jsonb,

                    updated_at TIMESTAMPTZ NOT NULL
                        DEFAULT NOW(),

                    CONSTRAINT
                        uq_migration_state_context
                    UNIQUE (
                        tenant_id,
                        project_id,
                        application_id
                    )
                );
                """
            )
        )

        # ---------------------------------------------------------
        # Migration-state lookup index
        # ---------------------------------------------------------
        conn.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS
                    ix_migration_state_context
                ON migration_state (
                    tenant_id,
                    project_id,
                    application_id
                );
                """
            )
        )


try:
    ensure_schema_compatibility()

except Exception as exc:
    print(
        f"Schema migration warning: {exc}"
    )