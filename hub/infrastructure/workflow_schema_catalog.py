"""Immutable inventory for one schema-inspection call, never an authority cache."""
from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase

_ASCII_LOWER = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')


@dataclass(frozen=True, slots=True)
class SchemaCatalog:
    rows: tuple[tuple[str, str, str, str | None], ...]

    def has_table(self, name: str) -> bool:
        return any(row[0] == 'table' and row[1] == name for row in self.rows)

    def table_sql(self, name: str) -> str | None:
        return next((row[3] for row in self.rows if row[0] == 'table' and row[1] == name), None)

    def table_names(self, pattern: str | None = None, *, like: bool = False) -> frozenset[str]:
        names = (row[1] for row in self.rows if row[0] == 'table')
        if pattern is None:
            return frozenset(names)
        if like:
            # The existing LIKE namespace selectors use SQLite's default
            # ASCII case folding, '%' and '_' (including their wildcards).
            expression = ''.join('.*' if char == '%' else '.' if char == '_' else re.escape(char)
                                 for char in pattern.translate(_ASCII_LOWER))
            return frozenset(name for name in names if re.fullmatch(
                expression, name.translate(_ASCII_LOWER), flags=re.DOTALL))
        return frozenset(name for name in names if fnmatchcase(name, pattern))

    def containing(self, namespace: str) -> tuple[tuple[str, str, str, str | None], ...]:
        return tuple(row for row in self.rows if namespace in row[1].translate(_ASCII_LOWER)
                     or namespace in row[2].translate(_ASCII_LOWER))


def read_schema_catalog(connection) -> SchemaCatalog:
    cursor = connection.execute('SELECT type,name,tbl_name,sql FROM main.sqlite_master')
    try:
        return SchemaCatalog(tuple(tuple(row) for row in cursor.fetchall()))
    finally:
        cursor.close()
