"""Herramientas que el agente puede usar.

Regla de oro: el modelo NUNCA inventa precios, stock ni estados. Todo dato del
negocio sale de la base de datos a través de estas funciones.
"""
import json
import sqlite3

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
]


class ErrorDeHerramienta(Exception):
    """Error esperado (stock insuficiente, sku inexistente...). Se le devuelve al modelo."""


def buscar_productos(con: sqlite3.Connection, texto: str) -> list[dict]:
    patron = f"%{texto.strip().lower()}%"
    filas = con.execute(
        "SELECT sku, nombre, categoria, precio, stock FROM productos "
        "WHERE lower(nombre) LIKE ? OR lower(categoria) LIKE ? ORDER BY nombre",
        (patron, patron),
    ).fetchall()
    return [dict(f) for f in filas]


def crear_pedido(con: sqlite3.Connection, telefono: str, cliente: str, items: list[dict]) -> dict:
    if not items:
        raise ErrorDeHerramienta("El pedido no tiene productos.")
    if not cliente.strip():
        raise ErrorDeHerramienta("Falta el nombre del cliente.")

    # Juntar sku repetidos y validar todo ANTES de escribir.
    cantidades: dict[str, int] = {}
    for it in items:
        if it["cantidad"] <= 0:
            raise ErrorDeHerramienta(f"Cantidad inválida para {it['sku']}.")
        cantidades[it["sku"]] = cantidades.get(it["sku"], 0) + it["cantidad"]

    lineas, total = [], 0.0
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

    # Transacción: o se guarda todo o nada.
    with con:
        cur = con.execute(
            "INSERT INTO pedidos (cliente, telefono, total) VALUES (?, ?, ?)",
            (cliente.strip(), telefono, round(total, 2)),
        )
        pedido_id = cur.lastrowid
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


def ejecutar(con: sqlite3.Connection, telefono: str, nombre: str, entrada: dict) -> tuple[str, bool]:
    """Ejecuta una herramienta y devuelve (contenido_json, es_error) para el tool_result.

    El teléfono no lo elige el modelo: viene del canal (WhatsApp), así nadie puede
    consultar pedidos ajenos pidiéndoselo al agente.
    """
    try:
        if nombre == "buscar_productos":
            res = buscar_productos(con, entrada["texto"])
        elif nombre == "crear_pedido":
            res = crear_pedido(con, telefono, entrada["cliente"], entrada["items"])
        elif nombre == "estado_pedido":
            res = estado_pedido(con, telefono, entrada["pedido_id"])
        else:
            return f"Herramienta desconocida: {nombre}", True
        return json.dumps(res, ensure_ascii=False), False
    except ErrorDeHerramienta as e:
        return str(e), True
    except (KeyError, TypeError) as e:
        return f"Argumentos inválidos para {nombre}: {e}", True
