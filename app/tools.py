"""Herramientas que el agente puede usar.

Regla de oro: el modelo NUNCA inventa precios, stock ni estados. Todo dato del
negocio sale de la base de datos a través de estas funciones.
"""
import json
import sqlite3

from . import db
from .texto import palabras, terminos

# Definiciones que se envían a Claude. `strict: True` garantiza que los
# argumentos cumplan el esquema (por eso additionalProperties: false y required).
DEFINICIONES = [
    {
        "name": "buscar_productos",
        "description": (
            "Busca productos del catálogo por nombre o categoría. Devuelve sku, "
            "nombre, precio en soles y stock disponible. Úsala antes de cotizar o "
            "de crear un pedido para obtener el sku exacto."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "texto": {"type": "string", "description": "Palabra a buscar, p. ej. 'arroz' o 'lácteos'."}
            },
            "required": ["texto"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "crear_pedido",
        "description": (
            "Registra un pedido y descuenta el stock. Solo úsala cuando el cliente "
            "haya confirmado explícitamente los productos, las cantidades y su nombre."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "cliente": {"type": "string", "description": "Nombre del cliente o de su bodega."},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "sku": {"type": "string"},
                            "cantidad": {"type": "integer"},
                        },
                        "required": ["sku", "cantidad"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["cliente", "items"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "estado_pedido",
        "description": "Consulta el estado, los ítems y el total de un pedido por su número.",
        "input_schema": {
            "type": "object",
            "properties": {"pedido_id": {"type": "integer"}},
            "required": ["pedido_id"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "consultar_politicas",
        "description": (
            "Busca en los documentos de la empresa: horarios, zonas y días de reparto, costo de "
            "envío, pedido mínimo, formas de pago, crédito, devoluciones, boletas y facturas. "
            "Devuelve las secciones más parecidas a la consulta."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "consulta": {"type": "string", "description": "Palabras clave, p. ej. 'costo de envío pedido mínimo'."}
            },
            "required": ["consulta"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "escalar_a_asesor",
        "description": (
            "Avisa a un asesor humano para que contacte al cliente. Úsala si el cliente pide hablar con "
            "una persona, tiene un reclamo, solicita crédito o necesita algo que las demás herramientas no resuelven."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "motivo": {"type": "string", "description": "Resumen de una frase de lo que necesita el cliente."}
            },
            "required": ["motivo"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


class ErrorDeHerramienta(Exception):
    """Error esperado (stock insuficiente, sku inexistente...). Se le devuelve al modelo."""


def buscar_productos(con: sqlite3.Connection, texto: str) -> list[dict]:
    """Ordena por cuántas palabras coinciden, sin importar tildes, plurales ni el orden.

    Las medidas ("5kg") solo desempatan: pedir "queso 5 kg" no debe devolver arroz de 5 kg.
    El catálogo es pequeño, así que se compara en Python; con miles de productos iría a FTS5.
    """
    buscados = terminos(texto)
    nombres = [t for t in buscados if not t[0].isdigit()]
    medidas = [t for t in buscados if t[0].isdigit()]
    puntuados = []
    for f in con.execute("SELECT sku, nombre, categoria, precio, stock FROM productos ORDER BY nombre"):
        propias = palabras(f"{f['nombre']} {f['categoria']}")
        aciertos = sum(any(p.startswith(t) for p in propias) for t in nombres)
        if aciertos:
            puntuados.append((aciertos, sum(m in propias for m in medidas), dict(f)))
    if not puntuados:
        return []
    mejor = max(p[0] for p in puntuados)
    return [p[2] for p in sorted(puntuados, key=lambda p: -p[1]) if p[0] == mejor]


def crear_pedido(con: sqlite3.Connection, telefono: str, cliente: str, items: list[dict]) -> dict:
    if not items:
        raise ErrorDeHerramienta("El pedido no tiene productos.")
    if not cliente.strip():
        raise ErrorDeHerramienta("Falta el nombre del cliente.")

    # Juntar sku repetidos.
    cantidades: dict[str, int] = {}
    for it in items:
        if it["cantidad"] <= 0:
            raise ErrorDeHerramienta(f"Cantidad inválida para {it['sku']}.")
        cantidades[it["sku"]] = cantidades.get(it["sku"], 0) + it["cantidad"]

    # Transacción: o se guarda todo o nada. IMMEDIATE bloquea la escritura desde antes
    # de leer el stock, para que dos pedidos a la vez no vendan la misma unidad.
    lineas, total = [], 0.0
    with con:
        con.execute("BEGIN IMMEDIATE")
        for sku, cant in cantidades.items():
            p = con.execute("SELECT nombre, precio, stock FROM productos WHERE sku = ?", (sku,)).fetchone()
            if p is None:
                raise ErrorDeHerramienta(f"No existe el producto con sku {sku}.")
            if p["stock"] < cant:
                raise ErrorDeHerramienta(
                    f"Stock insuficiente de {p['nombre']}: pidió {cant}, hay {p['stock']}."
                )
            lineas.append((sku, cant, p["precio"], p["nombre"]))
            total += cant * p["precio"]

        pedido_id = con.execute(
            "INSERT INTO pedidos (cliente, telefono, total) VALUES (?, ?, ?)",
            (cliente.strip(), telefono, round(total, 2)),
        ).lastrowid
        for sku, cant, precio, _ in lineas:
            con.execute(
                "INSERT INTO pedido_items (pedido_id, sku, cantidad, precio) VALUES (?, ?, ?, ?)",
                (pedido_id, sku, cant, precio),
            )
            con.execute("UPDATE productos SET stock = stock - ? WHERE sku = ?", (cant, sku))

    return {
        "pedido_id": pedido_id,
        "total": round(total, 2),
        "items": [{"sku": s, "nombre": n, "cantidad": c, "precio": pr} for s, c, pr, n in lineas],
    }


def estado_pedido(con: sqlite3.Connection, telefono: str, pedido_id: int) -> dict:
    p = con.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
    # Un cliente solo puede ver sus propios pedidos.
    if p is None or p["telefono"] != telefono:
        raise ErrorDeHerramienta(f"No encontré el pedido {pedido_id} para este número.")
    items = con.execute(
        "SELECT i.sku, pr.nombre, i.cantidad, i.precio FROM pedido_items i "
        "JOIN productos pr ON pr.sku = i.sku WHERE i.pedido_id = ?",
        (pedido_id,),
    ).fetchall()
    return {
        "pedido_id": p["id"],
        "estado": p["estado"],
        "total": p["total"],
        "creado_en": p["creado_en"],
        "items": [dict(i) for i in items],
    }


def consultar_politicas(con: sqlite3.Connection, consulta: str) -> list[dict]:
    """Recuperación léxica (FTS5 + BM25) de las secciones más relevantes."""
    buscados = terminos(consulta)
    if not buscados:
        return []
    filas = con.execute(
        # El título pesa el triple que el texto.
        "SELECT titulo, texto FROM politicas WHERE politicas MATCH ? ORDER BY bm25(politicas, 3.0, 1.0) LIMIT 3",
        (" OR ".join(f'"{t}"*' for t in buscados),),
    ).fetchall()
    return [dict(f) for f in filas]


def escalar_a_asesor(con: sqlite3.Connection, telefono: str, motivo: str) -> dict:
    """Registra el aviso; si ya hay uno pendiente de ese cliente, no lo duplica."""
    with con:
        fila = con.execute(
            "SELECT id FROM escalamientos WHERE telefono = ? AND estado = 'pendiente'", (telefono,)
        ).fetchone()
        if fila:
            con.execute("UPDATE escalamientos SET motivo = motivo || ' | ' || ? WHERE id = ?", (motivo, fila["id"]))
            return {"caso": fila["id"], "estado": "pendiente"}
        caso = con.execute("INSERT INTO escalamientos (telefono, motivo) VALUES (?, ?)", (telefono, motivo)).lastrowid
    return {"caso": caso, "estado": "pendiente"}


def ejecutar(con: sqlite3.Connection, telefono: str, nombre: str, entrada: dict) -> tuple[str, bool]:
    """Ejecuta una herramienta y devuelve (contenido_json, es_error) para el tool_result.

    El teléfono no lo elige el modelo: viene del canal (WhatsApp), así nadie puede
    consultar pedidos ajenos pidiéndoselo al agente.
    """
    with db.candado:
        contenido, es_error = _ejecutar(con, telefono, nombre, entrada)
        with con:
            con.execute(
                "INSERT INTO llamadas (telefono, herramienta, entrada, error) VALUES (?, ?, ?, ?)",
                (telefono, nombre, json.dumps(entrada, ensure_ascii=False), es_error),
            )
    return contenido, es_error


def _ejecutar(con: sqlite3.Connection, telefono: str, nombre: str, entrada: dict) -> tuple[str, bool]:
    try:
        if nombre == "buscar_productos":
            res = buscar_productos(con, entrada["texto"])
        elif nombre == "crear_pedido":
            res = crear_pedido(con, telefono, entrada["cliente"], entrada["items"])
        elif nombre == "estado_pedido":
            res = estado_pedido(con, telefono, entrada["pedido_id"])
        elif nombre == "consultar_politicas":
            res = consultar_politicas(con, entrada["consulta"])
        elif nombre == "escalar_a_asesor":
            res = escalar_a_asesor(con, telefono, entrada["motivo"])
        else:
            return f"Herramienta desconocida: {nombre}", True
        return json.dumps(res, ensure_ascii=False), False
    except ErrorDeHerramienta as e:
        return str(e), True
    except (KeyError, TypeError) as e:
        return f"Argumentos inválidos para {nombre}: {e}", True
