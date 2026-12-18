"""API: chat web para la demo, panel de pedidos y webhook de WhatsApp Cloud API."""
import hashlib
import hmac
import logging
import os
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import db
from .agent import Agente

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

app = FastAPI(title="Agente de pedidos por WhatsApp")
con = db.conectar(os.getenv("DB_PATH", db.DB_PATH))
db.inicializar(con)
agente = Agente(con)

WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "")
WA_TOKEN = os.getenv("WA_TOKEN", "")
WA_PHONE_NUMBER_ID = os.getenv("WA_PHONE_NUMBER_ID", "")
WA_APP_SECRET = os.getenv("WA_APP_SECRET", "")
GRAPH_VERSION = os.getenv("GRAPH_API_VERSION", "v21.0")  # revisa la versión vigente en la doc de Meta


class MensajeChat(BaseModel):
    telefono: str = Field(min_length=6, max_length=20)
    mensaje: str = Field(min_length=1, max_length=2000)


@app.get("/")
def chat_web():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.post("/chat")
def chat(m: MensajeChat):
    return {"respuesta": agente.responder(m.telefono, m.mensaje)}


@app.get("/productos")
def productos():
    return [dict(f) for f in con.execute("SELECT * FROM productos ORDER BY nombre")]


@app.get("/pedidos")
def pedidos():
    filas = con.execute("SELECT * FROM pedidos ORDER BY id DESC").fetchall()
    return [dict(f) for f in filas]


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
    if not WA_APP_SECRET:  # en desarrollo local se puede omitir
        return True
    esperada = "sha256=" + hmac.new(WA_APP_SECRET.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperada, firma or "")


def extraer_mensajes(payload: dict) -> list[tuple[str, str]]:
    """Devuelve [(telefono, texto)] de los mensajes de texto del payload de Meta."""
    salida = []
    for entrada in payload.get("entry", []):
        for cambio in entrada.get("changes", []):
            for msg in cambio.get("value", {}).get("messages", []):
                if msg.get("type") == "text":
                    salida.append((msg["from"], msg["text"]["body"]))
    return salida


def procesar_y_responder(telefono: str, texto: str) -> None:
    respuesta = agente.responder(telefono, texto)
    if not (WA_TOKEN and WA_PHONE_NUMBER_ID):
        logging.info("WhatsApp no configurado; respuesta para %s: %s", telefono, respuesta)
        return
    httpx.post(
        f"https://graph.facebook.com/{GRAPH_VERSION}/{WA_PHONE_NUMBER_ID}/messages",
        headers={"Authorization": f"Bearer {WA_TOKEN}"},
        json={"messaging_product": "whatsapp", "to": telefono, "type": "text", "text": {"body": respuesta}},
        timeout=20,
    ).raise_for_status()


@app.post("/webhook")
async def recibir_webhook(request: Request, tareas: BackgroundTasks):
    cuerpo = await request.body()
    if not firma_valida(cuerpo, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(status_code=401, detail="Firma inválida")
    # Se responde 200 de inmediato y el agente trabaja en segundo plano:
    # si Meta no recibe 200 rápido, reenvía el mensaje.
    for telefono, texto in extraer_mensajes(await request.json()):
        tareas.add_task(procesar_y_responder, telefono, texto)
    return {"ok": True}
