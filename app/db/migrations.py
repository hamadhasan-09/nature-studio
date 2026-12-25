"""Transactional Alembic startup and conservative adoption of legacy SQLite schemas."""
from __future__ import annotations

from threading import RLock

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Connection, Engine

from app.config import RESOURCE_ROOT

_migration_lock = RLock()
_INITIAL = "0001_initial_schema"


class MigrationError(RuntimeError):
    """Startup must stop when the schema cannot be safely upgraded."""


def migration_config(connection: Connection) -> Config:
    config = Config()
    config.set_main_option("script_location", str(RESOURCE_ROOT / "alembic").replace("%", "%%"))
    config.attributes["connection"] = connection
    config.attributes["database_url"] = connection.engine.url.render_as_string(hide_password=False)
    return config


def _signature(connection: Connection) -> dict:
    inspector = inspect(connection)
    result = {}
    for table in sorted(set(inspector.get_table_names()) - {"alembic_version"}):
        columns = tuple(sorted(
            (c["name"], c["type"]._type_affinity.__name__, c["nullable"], bool(c.get("primary_key")))
            for c in inspector.get_columns(table)
        ))
        foreign_keys = tuple(sorted(
            (tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]),
             (f.get("options") or {}).get("ondelete", "").upper())
            for f in inspector.get_foreign_keys(table)
        ))
        unique = {tuple(c["column_names"]) for c in inspector.get_unique_constraints(table)}
        unique.update(tuple(i["column_names"]) for i in inspector.get_indexes(table) if i.get("unique"))
        result[table] = (columns, foreign_keys, tuple(sorted(unique)))
    return result


def _verify_legacy(connection: Connection) -> None:
    reference = create_engine("sqlite:///:memory:")
    try:
        with reference.connect() as ref:
            command.upgrade(migration_config(ref), _INITIAL)
            if _signature(connection) != _signature(ref):
                raise MigrationError(
                    "Unrecognized legacy database schema. Restore a verified backup or review "
                    "the schema before upgrading. No automatic stamping was performed."
                )
    finally:
        reference.dispose()


def upgrade_database(engine: Engine) -> None:
    """Upgrade using one connection and an explicit SQLite DDL transaction."""
    with _migration_lock:
        try:
            with engine.begin() as connection:
                if connection.dialect.name == "sqlite":
                    connection.exec_driver_sql("BEGIN IMMEDIATE")
                config = migration_config(connection)
                tables = set(inspect(connection).get_table_names())
                if tables and "alembic_version" not in tables:
                    if connection.dialect.name != "sqlite":
                        raise MigrationError("Unversioned PostgreSQL databases require manual schema review.")
                    _verify_legacy(connection)
                    command.stamp(config, _INITIAL)
                command.upgrade(config, "head")
                if connection.dialect.name == "sqlite":
                    violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchmany(1)
                    if violations:
                        raise MigrationError("Foreign key violations detected. Repair the backup before upgrading.")
        except MigrationError:
            raise
        except Exception as exc:
            # Avoid exposing connection strings or credentials in desktop errors.
            detail = ""
            if engine.dialect.name == "sqlite":
                original = getattr(exc, "orig", None)
                if original is not None:
                    detail = f" SQLite reported: {original}."
            raise MigrationError(
                f"Database migration failed ({type(exc).__name__}).{detail} "
                "Startup was stopped. Check the database and restore a verified backup if needed."
            ) from exc
