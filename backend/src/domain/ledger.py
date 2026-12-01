from contextlib import contextmanager

from sqlalchemy import Connection, text

from .inputs import Sample


@contextmanager
def reference(connection: Connection):
    connection.execute(text("""
        CREATE TEMPORARY TABLE spice_stock (
            code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
            bin_slot VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            grams SMALLINT NOT NULL
        ) ENGINE=InnoDB
    """))
    try:
        yield
    finally:
        try:
            connection.execute(text("DROP TEMPORARY TABLE spice_stock"))
        except Exception:
            connection.invalidate()
            raise


def put(connection: Connection, sample: Sample) -> str:
    exists = connection.scalar(text("SELECT 1 FROM spice_stock WHERE code = :code"), {"code": sample.code})
    if exists:
        return "already_stocked"
    connection.execute(text(
        "INSERT INTO spice_stock (code, bin_slot, grams) VALUES (:code, :bin_slot, :grams)"
    ), sample.model_dump())
    return "stocked"


def remove(connection: Connection, code: str) -> str:
    deleted = connection.execute(text("DELETE FROM spice_stock WHERE code = :code"), {"code": code})
    return "retired" if deleted.rowcount else "not_found"


def lookup(connection: Connection, prefix: str, limit: int) -> tuple[int, list[dict]]:
    pattern = prefix.replace("_", "|_") + "%"
    where = " WHERE code LIKE :pattern ESCAPE '|'"
    parameters = {"pattern": pattern, "page_size": limit}
    total = connection.scalar(text("SELECT COUNT(*) FROM spice_stock" + where), parameters)
    rows = connection.execute(text(
        "SELECT code, bin_slot, grams FROM spice_stock" + where + " ORDER BY code LIMIT :page_size"
    ), parameters)
    return total, [dict(row) for row in rows.mappings()]


def snapshot(connection: Connection) -> list[dict]:
    rows = connection.execute(text("SELECT code, bin_slot, grams FROM spice_stock ORDER BY code"))
    return [dict(row) for row in rows.mappings()]
