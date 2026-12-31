"""Historial de conversaciones en la base de datos.

Es de solo agregar: nunca se edita ni se borra un mensaje ya enviado a Claude. Así
se aprovecha la caché de prompts y no se invalidan los bloques de razonamiento, que
la API solo acepta si todo lo anterior sigue idéntico.
"""
import json
import sqlite3
import time

from . import db

INACTIVIDAD = 12 * 3600  # segundos; después se empieza una conversación nueva


def abrir(con: sqlite3.Connection, telefono: str, version: str) -> int:
    """Devuelve la conversación vigente del teléfono, o crea una.

    `version` identifica el prompt, las herramientas y el modelo: si cambian con un
    despliegue, la conversación anterior ya no se puede continuar.
    """
    ahora = time.time()
    with db.candado, con:
        fila = con.execute(
            "SELECT id, version, actualizada_en FROM conversaciones "
            "WHERE telefono = ? AND abierta = 1 ORDER BY id DESC LIMIT 1", (telefono,),
        ).fetchone()
        if fila and fila["version"] == version and ahora - fila["actualizada_en"] < INACTIVIDAD:
            return fila["id"]
        con.execute("UPDATE conversaciones SET abierta = 0 WHERE telefono = ?", (telefono,))
        return con.execute(
            "INSERT INTO conversaciones (telefono, version, actualizada_en) VALUES (?, ?, ?)",
            (telefono, version, ahora),
        ).lastrowid


def cerrar(con: sqlite3.Connection, telefono: str) -> None:
    with db.candado, con:
        con.execute("UPDATE conversaciones SET abierta = 0 WHERE telefono = ?", (telefono,))


def agregar(con: sqlite3.Connection, conversacion: int, *mensajes: dict) -> None:
    """Guarda uno o varios mensajes juntos: o entran todos o ninguno."""
    with db.candado, con:
        con.executemany(
            "INSERT INTO mensajes (conversacion_id, rol, contenido) VALUES (?, ?, ?)",
            [(conversacion, m["role"], json.dumps(m["content"], ensure_ascii=False)) for m in mensajes],
        )
        con.execute("UPDATE conversaciones SET actualizada_en = ? WHERE id = ?", (time.time(), conversacion))


def leer(con: sqlite3.Connection, conversacion: int) -> list[dict]:
    with db.candado:
        filas = con.execute(
            "SELECT rol, contenido FROM mensajes WHERE conversacion_id = ? ORDER BY id", (conversacion,)
        ).fetchall()
    return [{"role": f["rol"], "content": json.loads(f["contenido"])} for f in filas]


def visible(con: sqlite3.Connection, telefono: str) -> list[dict]:
    """Solo lo que se ve en el chat: sin herramientas, razonamiento ni la nota de la fecha."""
    with db.candado:
        fila = con.execute(
            "SELECT id FROM conversaciones WHERE telefono = ? AND abierta = 1 ORDER BY id DESC LIMIT 1", (telefono,)
        ).fetchone()
    salida = []
    for m in leer(con, fila["id"]) if fila else []:
        textos = [b["text"] for b in m["content"] if b["type"] == "text"]
        if m["role"] == "user":
            textos = textos[1:]  # el primer bloque es la fecha
        elif any(b["type"] == "tool_use" for b in m["content"]):
            continue
        if textos:
            salida.append({"de": "cliente" if m["role"] == "user" else "bot", "texto": "".join(textos)})
    return salida
