"""Agente de pedidos: bucle manual de tool use con la API de Claude.

Se escribe el bucle a mano (en vez del Tool Runner del SDK) para poder registrar
cada llamada a herramienta y para poder explicarlo paso a paso en una entrevista:

  1. Se envían el historial y las herramientas a Claude.
  2. Si responde con stop_reason == "tool_use", se ejecutan las herramientas.
  3. Se devuelven TODOS los tool_result en un solo mensaje de usuario.
  4. Se repite hasta que Claude responda con texto (end_turn).
"""
import hashlib
import json
import logging
import os
import sqlite3
import threading
from datetime import date

import anthropic

from . import historial, tools

log = logging.getLogger("agente")

MODELO = os.getenv("MODELO_CLAUDE", "claude-opus-5-5")
MAX_PASOS = 8  # tope de vueltas del bucle por mensaje del cliente

SYSTEM = """Eres el asistente de pedidos por WhatsApp de Distribuidora Misti (Arequipa), que vende al por mayor a bodegas.

Cómo trabajas:
- Responde en español peruano, breve y amable, como en un chat de WhatsApp (sin markdown ni tablas).
- Precios, stock, productos y estados de pedido salen SIEMPRE de tus herramientas. Nunca los inventes ni los estimes. Si una herramienta no devuelve el dato, dilo.
- Para cotizar, usa buscar_productos y muestra nombre, precio en soles y si hay stock.
- Antes de usar crear_pedido, resume los productos, cantidades y el total, pide el nombre del cliente o de su bodega y espera un "sí" explícito.
- Si no hay stock suficiente, dilo y ofrece una alternativa de la misma categoría.
- Horarios, reparto, envío, pagos, crédito y devoluciones: responde solo con lo que devuelva consultar_politicas. Si no aparece ahí, di que no tienes el dato y ofrece un asesor.
- Usa escalar_a_asesor para reclamos, solicitudes de crédito o cuando pidan hablar con una persona. No digas que un asesor escribirá si no la usaste.

Cada mensaje del cliente llega precedido por la fecha del día, que agrega el sistema.
"""

PROBLEMA = "Disculpa, tuve un problema técnico. ¿Me escribes de nuevo en un momento?"

# Si cambia algo de esto, las conversaciones guardadas no se pueden continuar.
VERSION = hashlib.sha256(json.dumps([MODELO, SYSTEM, tools.DEFINICIONES]).encode()).hexdigest()[:16]


def a_dict(bloque) -> dict:
    """Convierte un bloque de la respuesta a JSON sin perder ni agregar campos."""
    return bloque.to_dict() if hasattr(bloque, "to_dict") else dict(vars(bloque))


class Agente:
    def __init__(self, con: sqlite3.Connection, cliente_api=None):
        self.con = con
        self._cliente = cliente_api
        self._turnos: dict[str, threading.Lock] = {}

    @property
    def cliente(self):
        if self._cliente is None:
            # ant auth login o ANTHROPIC_API_KEY. El SDK ya reintenta los fallos pasajeros.
            self._cliente = anthropic.Anthropic(timeout=60)
        return self._cliente

    def responder(self, telefono: str, texto: str) -> str:
        # Un mensaje a la vez por cliente: si manda dos seguidos, el segundo espera.
        with self._turnos.setdefault(telefono, threading.Lock()):
            try:
                return self._responder(telefono, texto)
            except anthropic.AnthropicError as e:
                # Lo ya guardado se conserva: si el pedido alcanzó a registrarse, el
                # próximo mensaje lo encuentra en el historial y no se duplica.
                log.error("falló la API de Claude: %s: %s", type(e).__name__, e)
                return PROBLEMA

    def _llamar(self, mensajes: list[dict]):
        resp = self.cliente.beta.messages.create(
            model=MODELO,
            max_tokens=16000,
            system=SYSTEM,
            tools=tools.DEFINICIONES,
            messages=mensajes,
            # Lo que no cambia (prompt, herramientas e historial) se lee de caché.
            cache_control={"type": "ephemeral"},
            # Chat de atención: effort bajo basta y responde más rápido.
            output_config={"effort": "low"},
            # Si el modelo rechaza la solicitud por política, el servidor la
            # reintenta con otro modelo dentro de la misma llamada.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        uso = getattr(resp, "usage", None)
        if uso:
            log.info("tokens entrada=%s cache_escrita=%s cache_leida=%s salida=%s", uso.input_tokens,
                     uso.cache_creation_input_tokens, uso.cache_read_input_tokens, uso.output_tokens)
        return resp

    def _responder(self, telefono: str, texto: str) -> str:
        conv = historial.abrir(self.con, telefono, VERSION)
        # La fecha va en el mensaje y no en SYSTEM: si SYSTEM cambiara a medianoche,
        # invalidaría la caché y la conversación en curso.
        historial.agregar(self.con, conv, {"role": "user", "content": [
            {"type": "text", "text": f"[Fecha: {date.today().isoformat()}]\n"},
            {"type": "text", "text": texto},
        ]})

        for paso in range(MAX_PASOS):
            resp = self._llamar(historial.leer(self.con, conv))
            asistente = {"role": "assistant", "content": [a_dict(b) for b in resp.content]}

            if resp.stop_reason == "tool_use":
                resultados = []
                for bloque in resp.content:
                    if bloque.type != "tool_use":
                        continue
                    contenido, es_error = tools.ejecutar(self.con, telefono, bloque.name, bloque.input)
                    log.info("paso=%s herramienta=%s error=%s", paso, bloque.name, es_error)
                    resultados.append({
                        "type": "tool_result",
                        "tool_use_id": bloque.id,
                        "content": contenido,
                        "is_error": es_error,
                    })
                # Juntos: un tool_use guardado sin su resultado rompería la conversación.
                historial.agregar(self.con, conv, asistente, {"role": "user", "content": resultados})
                continue

            if resp.stop_reason == "end_turn":
                texto_final = "".join(b.text for b in resp.content if b.type == "text").strip()
                if texto_final:
                    historial.agregar(self.con, conv, asistente)
                return texto_final or "Disculpa, ¿me repites tu consulta?"

            if resp.stop_reason == "refusal":
                # Si se dejara abierta, el mensaje rechazado se reenviaría en cada turno.
                historial.cerrar(self.con, telefono)
                return "Disculpa, no puedo ayudarte con eso. ¿Te ayudo con algún pedido?"

            # max_tokens u otro corte: la respuesta está incompleta, no se guarda ni se ejecuta.
            log.warning("respuesta incompleta: stop_reason=%s", resp.stop_reason)
            return PROBLEMA

        log.error("se alcanzó MAX_PASOS")
        tools.ejecutar(self.con, telefono, "escalar_a_asesor", {"motivo": "El asistente no pudo completar la consulta."})
        return "Tuve un problema procesando tu pedido. Ya avisé a un asesor para que te escriba."
