"""¿La base tiene el esquema que espera el código? Se revisa al arrancar.

`create_all` crea las tablas que faltan, pero NO altera las existentes: una base de una versión anterior a
la que no se le aplicó su migración (RUNBOOK, «Cambiar de versión») arrancaba bien y reventaba con 500 en la
primera consulta que tocaba la columna nueva. Aquí se compara el esquema vivo contra los modelos y la API se
niega a arrancar, diciendo qué falta.
"""
from __future__ import annotations

from sqlalchemy import Connection, inspect

from app.domain.models import Base


def diferencias_de_esquema(conexion: Connection, *, esquema: str | None = None) -> list[str]:
    """Columnas que faltan y, en PostgreSQL, columnas con otro tipo. Vacía si la base está al día.

    Las tablas que no existen no cuentan: las crea `create_all`.
    """
    inspector = inspect(conexion)
    dialecto = conexion.dialect
    diferencias: list[str] = []
    for tabla in Base.metadata.sorted_tables:
        if not inspector.has_table(tabla.name, schema=esquema):
            continue
        vivas = {c["name"]: c for c in inspector.get_columns(tabla.name, schema=esquema)}
        for columna in tabla.columns:
            viva = vivas.get(columna.name)
            if viva is None:
                diferencias.append(f"falta la columna {tabla.name}.{columna.name}")
            elif dialecto.name == "postgresql":
                # En SQLite el tipo reflejado no es el declarado (p. ej. un Enum vuelve como VARCHAR).
                esperado = columna.type.compile(dialect=dialecto)
                encontrado = viva["type"].compile(dialect=dialecto)
                if esperado != encontrado:
                    diferencias.append(
                        f"{tabla.name}.{columna.name} es {encontrado} y el código espera {esperado}"
                    )
    return diferencias
