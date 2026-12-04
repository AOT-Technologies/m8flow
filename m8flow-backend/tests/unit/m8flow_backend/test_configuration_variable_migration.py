# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

_PATH = (
    Path(__file__).resolve().parents[3]
    / "migrations"
    / "versions"
    / "d2f4a6b8c0e1_add_configuration_variable_schema.py"
)


def _migration():
    spec = importlib.util.spec_from_file_location("configuration_variable_migration", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _upgrade(connection) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        _migration().upgrade()


def _downgrade(connection) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        _migration().downgrade()


def _ci_index_migration():
    path = (
        _PATH.parent
        / "e3f5a7c9d1b2_add_ci_connector_variable_unique_index.py"
    )
    spec = importlib.util.spec_from_file_location("connector_variable_ci_index", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _upgrade_ci_index(connection) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        _ci_index_migration().upgrade()


def _downgrade_ci_index(connection) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        _ci_index_migration().downgrade()


def _sqlite_index_names(connection, table_name: str) -> set[str]:
    return set(
        connection.execute(
            sa.text(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = :table_name"
            ),
            {"table_name": table_name},
        ).scalars()
    )


def _legacy_schema(connection) -> None:
    connection.exec_driver_sql("CREATE TABLE m8flow_tenant (id VARCHAR(255) PRIMARY KEY)")
    connection.exec_driver_sql("CREATE TABLE user (id INTEGER PRIMARY KEY)")
    connection.exec_driver_sql(
        """CREATE TABLE m8flow_connector_configuration (
            id INTEGER PRIMARY KEY,
            m8f_tenant_id VARCHAR(255) NOT NULL,
            connector_type VARCHAR(50) NOT NULL,
            profile_name VARCHAR(255) NOT NULL,
            config_json JSON NOT NULL,
            secret_refs JSON NOT NULL,
            created_by_user_id INTEGER,
            created_at DATETIME,
            updated_at DATETIME
        )"""
    )
    connection.exec_driver_sql(
        """CREATE TABLE secret (
            id INTEGER PRIMARY KEY,
            key VARCHAR(255) NOT NULL,
            value TEXT NOT NULL,
            m8f_tenant_id VARCHAR(255) NOT NULL,
            created_by_user_id INTEGER,
            created_at DATETIME,
            updated_at DATETIME
        )"""
    )
    connection.exec_driver_sql("INSERT INTO m8flow_tenant (id) VALUES ('tenant-a')")
    connection.exec_driver_sql("INSERT INTO user (id) VALUES (7)")


def test_upgrade_preserves_legacy_rows_and_backfills_safe_metadata():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        connection.exec_driver_sql(
            """INSERT INTO m8flow_connector_configuration
               (id, m8f_tenant_id, connector_type, profile_name, config_json, secret_refs, created_by_user_id)
               VALUES (3, 'tenant-a', 'http', 'dev', '{"host":"localhost","port":null}',
                       '{"password":"cnx_3_password"}', 7)"""
        )
        connection.exec_driver_sql(
            "INSERT INTO secret (id, key, value, m8f_tenant_id, created_by_user_id) "
            "VALUES (1, 'API_TOKEN', 'encrypted-payload', 'tenant-a', 7), "
            "(2, 'cnx_3_password', 'encrypted-connector-password', 'tenant-a', 7)"
        )

        _upgrade(connection)

        named_value = connection.execute(
            sa.text(
                "SELECT name, is_sensitive, value, is_configured, provider_key "
                "FROM m8flow_named_value"
            )
        ).one()
        assert tuple(named_value) == ("API_TOKEN", 1, None, 1, "API_TOKEN")
        assert connection.execute(
            sa.text("SELECT count(*) FROM m8flow_named_value")
        ).scalar_one() == 1

        variables = {
            row.field_name: row
            for row in connection.execute(
                sa.text(
                    "SELECT field_name, is_sensitive, value, is_configured, provider_key "
                    "FROM m8flow_connector_variable"
                )
            )
        }
        assert variables["host"].value == '"localhost"'
        assert variables["port"].value is None
        assert variables["port"].is_configured == 0
        assert variables["password"].is_sensitive == 1
        assert variables["password"].value is None
        assert variables["password"].is_configured == 0
        assert variables["password"].provider_key == "cnx_3_password"

        legacy = connection.execute(
            sa.text("SELECT config_json, secret_refs FROM m8flow_connector_configuration WHERE id = 3")
        ).one()
        assert legacy.config_json == '{"host":"localhost","port":null}'
        assert legacy.secret_refs == '{"password":"cnx_3_password"}'
        assert connection.execute(sa.text("SELECT value FROM secret WHERE id = 1")).scalar_one() == (
            "encrypted-payload"
        )
        assert connection.execute(
            sa.text("SELECT value FROM secret WHERE id = 2")
        ).scalar_one() == "encrypted-connector-password"


def test_upgrade_rejects_case_insensitive_legacy_name_collision_before_schema_changes():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        connection.exec_driver_sql(
            "INSERT INTO secret (id, key, value, m8f_tenant_id) "
            "VALUES (1, 'ApiToken', 'encrypted-a', 'tenant-a'), "
            "(2, 'apitoken', 'encrypted-b', 'tenant-a')"
        )

        with pytest.raises(RuntimeError, match="case-insensitive configuration-variable names"):
            _upgrade(connection)

        assert "m8flow_named_value" not in sa.inspect(connection).get_table_names()
        assert "provider_key" not in {c["name"] for c in sa.inspect(connection).get_columns(
            "m8flow_connector_configuration"
        )}


def test_upgrade_rejects_legacy_secret_provider_key_over_255_before_schema_changes():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        connection.exec_driver_sql(
            "INSERT INTO secret (id, key, value, m8f_tenant_id) VALUES (?, ?, ?, ?)",
            (1, "K" * 256, "encrypted-payload", "tenant-a"),
        )

        with pytest.raises(
            RuntimeError,
            match=r"legacy secret.*256 characters.*provider keys up to 255 characters",
        ):
            _upgrade(connection)

        assert "m8flow_named_value" not in sa.inspect(connection).get_table_names()
        assert "provider_key" not in {
            column["name"]
            for column in sa.inspect(connection).get_columns("m8flow_connector_configuration")
        }


def test_upgrade_rejects_overlong_connector_secret_reference_before_schema_changes():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        connection.exec_driver_sql(
            "INSERT INTO m8flow_connector_configuration "
            "(id, m8f_tenant_id, connector_type, profile_name, config_json, secret_refs) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                3,
                "tenant-a",
                "http",
                "dev",
                "{}",
                json.dumps({"password": "K" * 256}),
            ),
        )

        with pytest.raises(
            RuntimeError,
            match=r"Connector profile 3.*longer than the 255-character provider_key column",
        ):
            _upgrade(connection)

        assert "m8flow_named_value" not in sa.inspect(connection).get_table_names()
        assert "m8flow_connector_variable" not in sa.inspect(connection).get_table_names()
        assert "provider_key" not in {
            column["name"]
            for column in sa.inspect(connection).get_columns("m8flow_connector_configuration")
        }


def test_upgrade_rejects_case_variant_connector_fields_before_schema_changes():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        connection.exec_driver_sql(
            "INSERT INTO m8flow_connector_configuration "
            "(id, m8f_tenant_id, connector_type, profile_name, config_json, secret_refs) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                3,
                "tenant-a",
                "http",
                "dev",
                json.dumps({"ApiKey": "plain-value"}),
                json.dumps({"apikey": "legacy-secret-ref"}),
            ),
        )

        with pytest.raises(
            RuntimeError,
            match=r"Connector profile 3.*case-insensitive field-name collisions.*ApiKey, apikey",
        ):
            _upgrade(connection)

        assert "m8flow_connector_variable" not in sa.inspect(connection).get_table_names()
        assert "provider_key" not in {
            column["name"]
            for column in sa.inspect(connection).get_columns("m8flow_connector_configuration")
        }


def test_connector_variable_case_insensitive_index_rejects_future_case_variants():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        _upgrade(connection)
        _upgrade_ci_index(connection)

        connection.execute(
            sa.text(
                "INSERT INTO m8flow_connector_variable "
                "(m8f_tenant_id, connector_configuration_id, field_name, is_sensitive) "
                "VALUES ('tenant-a', 3, 'ApiKey', 0)"
            )
        )
        with pytest.raises(sa.exc.IntegrityError):
            connection.execute(
                sa.text(
                    "INSERT INTO m8flow_connector_variable "
                    "(m8f_tenant_id, connector_configuration_id, field_name, is_sensitive) "
                    "VALUES ('tenant-a', 3, 'apikey', 1)"
                )
            )

        assert _ci_index_migration().INDEX_NAME in _sqlite_index_names(
            connection, "m8flow_connector_variable"
        )


def test_connector_variable_ci_index_migration_rejects_existing_duplicates():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        _upgrade(connection)
        connection.execute(
            sa.text(
                "INSERT INTO m8flow_connector_variable "
                "(m8f_tenant_id, connector_configuration_id, field_name, is_sensitive) "
                "VALUES ('tenant-a', 3, 'ApiKey', 0), ('tenant-a', 3, 'apikey', 1)"
            )
        )

        with pytest.raises(
            RuntimeError,
            match=r"duplicate fields already exist.*3:'apikey'",
        ):
            _upgrade_ci_index(connection)

        assert _ci_index_migration().INDEX_NAME not in _sqlite_index_names(
            connection, "m8flow_connector_variable"
        )


def test_connector_variable_ci_index_downgrade_removes_index():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        _upgrade(connection)
        _upgrade_ci_index(connection)

        _downgrade_ci_index(connection)

        assert _ci_index_migration().INDEX_NAME not in _sqlite_index_names(
            connection, "m8flow_connector_variable"
        )


def test_upgrade_is_idempotent_when_configuration_schema_is_already_complete():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        connection.exec_driver_sql(
            "INSERT INTO secret (id, key, value, m8f_tenant_id) "
            "VALUES (1, 'API_TOKEN', 'encrypted-payload', 'tenant-a')"
        )
        _upgrade(connection)
        before = connection.execute(
            sa.text(
                "SELECT COUNT(*) FROM m8flow_named_value WHERE name = 'API_TOKEN'"
            )
        ).scalar_one()

        _upgrade(connection)

        after = connection.execute(
            sa.text(
                "SELECT COUNT(*) FROM m8flow_named_value WHERE name = 'API_TOKEN'"
            )
        ).scalar_one()
        assert before == after == 1


def test_downgrade_refuses_to_drop_backfilled_data():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        connection.exec_driver_sql(
            "INSERT INTO secret (id, key, value, m8f_tenant_id) "
            "VALUES (1, 'API_TOKEN', 'encrypted-payload', 'tenant-a')"
        )
        _upgrade(connection)
        with pytest.raises(RuntimeError, match="Refusing to drop m8flow_named_value"):
            _downgrade(connection)
        assert "m8flow_named_value" in sa.inspect(connection).get_table_names()


def test_empty_schema_downgrade_removes_only_additive_schema():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        _upgrade(connection)
        _downgrade(connection)
        tables = set(sa.inspect(connection).get_table_names())
        assert "m8flow_named_value" not in tables
        assert "m8flow_connector_variable" not in tables
        assert "secret" in tables
        assert "provider_key" not in {
            c["name"] for c in sa.inspect(connection).get_columns("m8flow_connector_configuration")
        }


def test_downgrade_tolerates_partially_created_configuration_schema():
    with sa.create_engine("sqlite://").begin() as connection:
        _legacy_schema(connection)
        connection.exec_driver_sql(
            "ALTER TABLE m8flow_connector_configuration ADD COLUMN provider_key VARCHAR(512)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE m8flow_named_value (id VARCHAR(36) PRIMARY KEY, m8f_tenant_id VARCHAR(255))"
        )

        _downgrade(connection)

        tables = set(sa.inspect(connection).get_table_names())
        assert "m8flow_named_value" not in tables
        assert "m8flow_connector_variable" not in tables
        columns = {
            column["name"]
            for column in sa.inspect(connection).get_columns("m8flow_connector_configuration")
        }
        assert "provider_key" not in columns
        assert "schema_version" not in columns


def test_downgrade_is_safe_when_migration_created_no_tables():
    with sa.create_engine("sqlite://").begin() as connection:
        _downgrade(connection)
        assert sa.inspect(connection).get_table_names() == []


def test_rls_ddl_uses_only_registered_table_and_policy_identifiers(monkeypatch):
    migration = _migration()
    with sa.create_engine("sqlite://").connect() as connection:
        monkeypatch.setattr(migration, "_is_postgres", lambda _bind: True)
        statements = []

        def capture(statement):
            statements.append(str(statement.compile(dialect=connection.dialect)))

        monkeypatch.setattr(migration.op, "execute", capture)
        migration._enable_rls(connection, migration.NAMED_VALUE_TABLE)
        assert migration.NAMED_VALUE_TABLE in statements[0]
        assert migration.NAMED_VALUE_TENANT_POLICY in statements[1]
        assert migration.NAMED_VALUE_BYPASS_POLICY in statements[2]

        count_before_invalid_input = len(statements)
        with pytest.raises(ValueError, match="No tenant RLS policy is defined"):
            migration._enable_rls(connection, 'named_value; DROP TABLE "secret')
        assert len(statements) == count_before_invalid_input

        connection.exec_driver_sql("CREATE TABLE m8flow_named_value (id VARCHAR(36) PRIMARY KEY)")
        connection.exec_driver_sql("CREATE TABLE m8flow_connector_variable (id INTEGER PRIMARY KEY)")
        migration._drop_rls_policies(connection)
        assert any(
            f"DROP POLICY IF EXISTS {migration.CONNECTOR_TENANT_POLICY} "
            f"ON {migration.CONNECTOR_VARIABLE_TABLE}" in statement
            for statement in statements
        )
