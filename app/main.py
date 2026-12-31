"""API: chat web para la demo, panel de pedidos y webhook de WhatsApp Cloud API."""
import hashlib
import hmac
import logging
import os
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import db, historial
from .agent import Agente

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
for ruidoso in ("httpx", "httpx2"):
    logging.getLogger(ruidoso).setLevel(logging.WARNING)
log = logging.getLogger("api")

app = FastAPI(title="Agente de pedidos por WhatsApp")
con = db.conectar(os.getenv("DB_PATH", db.DB_PATH))
db.inicializar(con)
agente = Agente(con)

WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "")
WA_TOKEN = os.getenv("WA_TOKEN", "")
WA_PHONE_NUMBER_ID = os.getenv("WA_PHONE_NUMBER_ID", "")
WA_APP_SECRET = os.getenv("WA_APP_SECRET", "")
GRAPH_VERSION = os.getenv("GRAPH_API_VERSION", "v21.0")  # revisa la versión vigente en la doc de Meta

# El chat web y el panel no piden contraseña: son para la demo en tu PC. Con WhatsApp
# conectado el servidor queda expuesto a internet, así que se apagan solos.
DEMO_WEB = os.getenv("DEMO_WEB", "0" if WA_TOKEN else "1") == "1"


def solo_demo() -> None:
    if not DEMO_WEB:
        raise HTTPException(status_code=404)


demo = APIRouter(dependencies=[Depends(solo_demo)])

Telefono = Annotated[str, Field(min_length=6, max_length=20)]


class MensajeChat(BaseModel):
    telefono: Telefono
    mensaje: str = Field(min_length=1, max_length=2000)


def consultar(sql: str) -> list[dict]:
    with db.candado:
        return [dict(f) for f in con.execute(sql)]


@demo.get("/")
def chat_web():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@demo.post("/chat")
def chat(m: MensajeChat):
    return {"respuesta": agente.responder(m.telefono, m.mensaje)}


@demo.get("/chat/{telefono}")
def ver_chat(telefono: Telefono):
    return historial.visible(con, telefono)


@demo.delete("/chat/{telefono}")
def nueva_conversacion(telefono: Telefono):
    historial.cerrar(con, telefono)
    return {"ok": True}


@demo.get("/productos")
def productos():
    return consultar("SELECT * FROM productos ORDER BY nombre")


@demo.get("/panel")
def panel():
    """Todo lo que muestra el panel de la demo, en una sola consulta."""
    return {
        "pedidos": consultar(
            "SELECT p.*, (SELECT group_concat(i.cantidad || ' x ' || pr.nombre, ', ') FROM pedido_items i "
            "JOIN productos pr ON pr.sku = i.sku WHERE i.pedido_id = p.id) AS detalle "
            "FROM pedidos p ORDER BY p.id DESC LIMIT 20"),
        "escalamientos": consultar("SELECT * FROM escalamientos ORDER BY id DESC LIMIT 20"),
        "llamadas": consultar("SELECT * FROM llamadas ORDER BY id DESC LIMIT 20"),
    }


app.include_router(demo)


# --- WhatsApp Cloud API ----------------------------------------------------

@app.get("/webhook")
def verificar_webhook(
    modo: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    reto: str = Query("", alias="hub.challenge"),
):
    """Meta llama a este endpoint una vez para comprobar que el webhook es tuyo."""
    if modo == "subscribe" and WA_VERIFY_TOKEN and hmac.compare_digest(token, WA_VERIFY_TOKEN):
        return PlainTextResponse(reto)
    raise HTTPException(status_code=403, detail="Token de verificación inválido")


def firma_valida(cuerpo: bytes, firma: str) -> bool:
    if not WA_APP_SECRET:
        # Solo se omite en local; con WhatsApp conectado, sin secreto no se acepta nada.
        return not WA_TOKEN
    esperada = "sha256=" + hmac.new(WA_APP_SECRET.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperada, firma or "")


def extraer_mensajes(payload: dict) -> list[dict]:
    """Devuelve id, teléfono y texto de cada mensaje. Audios, fotos, etc. llegan con texto None."""
    salida = []
    for entrada in payload.get("entry", []):
        for cambio in entrada.get("changes", []):
            for msg in cambio.get("value", {}).get("messages", []):
                texto = msg["text"]["body"] if msg.get("type") == "text" else None
                salida.append({"id": msg["id"], "telefono": msg["from"], "texto": texto})
    return salida


def es_nuevo(id_mensaje: str) -> bool:
    """Registra el mensaje; False si ya se había recibido (Meta reenvía si hay demoras)."""
    with db.candado, con:
        return con.execute("INSERT OR IGNORE INTO recibidos (id) VALUES (?)", (id_mensaje,)).rowcount == 1


def procesar_y_responder(telefono: str, texto: str | None) -> None:
    if texto is None:
        respuesta = "Por ahora solo puedo leer mensajes de texto. ¿Me lo escribes, por favor?"
    else:
        respuesta = agente.responder(telefono, texto)
    if not (WA_TOKEN and WA_PHONE_NUMBER_ID):
        log.info("WhatsApp no configurado; respuesta: %s", respuesta)
        return
    try:
        httpx.post(
            f"https://graph.facebook.com/{GRAPH_VERSION}/{WA_PHONE_NUMBER_ID}/messages",
            headers={"Authorization": f"Bearer {WA_TOKEN}"},
            json={"messaging_product": "whatsapp", "to": telefono, "type": "text", "text": {"body": respuesta}},
            timeout=20,
        ).raise_for_status()
    except httpx.HTTPError as e:
        log.error("no se pudo enviar la respuesta por WhatsApp: %s", e)


@app.post("/webhook")
async def recibir_webhook(request: Request, tareas: BackgroundTasks):
    cuerpo = await request.body()
    if not firma_valida(cuerpo, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(status_code=401, detail="Firma inválida")
    # Se responde 200 de inmediato y el agente trabaja en segundo plano:
    # si Meta no recibe 200 rápido, reenvía el mensaje.
    for m in extraer_mensajes(await request.json()):
        if es_nuevo(m["id"]):
            tareas.add_task(procesar_y_responder, m["telefono"], m["texto"])
    return {"ok": True}
