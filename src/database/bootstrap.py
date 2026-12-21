"""One-time local bootstrap of the dedicated project role, database and .env entry.

Never prints or returns the generated password; it is only written to the git-ignored .env.
Existing databases are left untouched: only the dedicated ``signal_collector`` role and
database are created (or the role password is rotated if the role already exists).
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import psycopg
from psycopg import sql

from src.config import DEFAULT_ENV_FILE

PROJECT_ROLE = "signal_collector"
PROJECT_DB = "signal_collector"


@dataclass(frozen=True)
class BootstrapResult:
    role_name: str
    database_name: str
    role_created: bool
    role_password_rotated: bool
    database_created: bool
    host: str
    port: int
    schema_ready: bool
    env_updated: bool


def build_dsn(user: str, password: str, host: str, port: int, dbname: str) -> str:
    return (
        f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{quote(dbname, safe='')}"
    )


def set_env_value(env_path: Path | str, key: str, value: str) -> None:
    """Set/replace ``KEY=value`` in an env file, keeping all other lines intact."""
    path = Path(env_path)
    lines: list[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()
    prefix = key + "="
    replaced = False
    for idx, line in enumerate(lines):
        if line.startswith(prefix):
            lines[idx] = prefix + value
            replaced = True
            break
    if not replaced:
        lines.append(prefix + value)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def init_project_database(
    *,
    host: str = "127.0.0.1",
    port: int = 5432,
    admin_user: str = "postgres",
    admin_password: str,
    project_role: str = PROJECT_ROLE,
    project_db: str = PROJECT_DB,
    env_path: Path | str = DEFAULT_ENV_FILE,
) -> BootstrapResult:
    """Create role/database with the superuser connection and persist DATABASE_URL."""
    password = secrets.token_urlsafe(24)
    with psycopg.connect(
        host=host,
        port=port,
        user=admin_user,
        password=admin_password,
        dbname="postgres",
        connect_timeout=10,
        autocommit=True,
    ) as admin_conn:
        with admin_conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (project_role,))
            role_exists = cur.fetchone() is not None
            if role_exists:
                cur.execute(
                    sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                        sql.Identifier(project_role), sql.Literal(password)
                    )
                )
            else:
                cur.execute(
                    sql.SQL("CREATE ROLE {} WITH LOGIN PASSWORD {}").format(
                        sql.Identifier(project_role), sql.Literal(password)
                    )
                )
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (project_db,))
            db_exists = cur.fetchone() is not None
            if not db_exists:
                cur.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8'").format(
                        sql.Identifier(project_db), sql.Identifier(project_role)
                    )
                )

    dsn = build_dsn(project_role, password, host, port, project_db)
    set_env_value(env_path, "DATABASE_URL", dsn)

    # verify the new credentials and create tables
    from src.database.postgres import Database

    db = Database(dsn)
    db.connect()
    try:
        db.ensure_schema()
    finally:
        db.close()

    return BootstrapResult(
        role_name=project_role,
        database_name=project_db,
        role_created=not role_exists,
        role_password_rotated=role_exists,
        database_created=not db_exists,
        host=host,
        port=port,
        schema_ready=True,
        env_updated=True,
    )
