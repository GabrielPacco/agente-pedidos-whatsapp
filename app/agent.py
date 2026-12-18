"""Agente de pedidos: bucle manual de tool use con la API de Claude.

Se escribe el bucle a mano (en vez del Tool Runner del SDK) para poder registrar
cada llamada a herramienta y para poder explicarlo paso a paso en una entrevista:

  1. Se envían el historial y las herramientas a Claude.
  2. Si responde con stop_reason == "tool_use", se ejecutan las herramientas.
  3. Se devuelven TODOS los tool_result en un solo mensaje de usuario.
  4. Se repite hasta que Claude responda con texto (end_turn).
"""
import logging
import os
import sqlite3
from datetime import date

from . import tools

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
- Si piden algo fuera de pedidos (reclamos, créditos, devoluciones), indica que un asesor humano los contactará.
"""


class Agente:
    def __init__(self, con: sqlite3.Connection, cliente_api=None):
        self.con = con
        self._cliente = cliente_api
        self.historiales: dict[str, list] = {}  # teléfono -> mensajes

    @property
    def cliente(self):
        # Import diferido: los tests usan un cliente falso y no necesitan el SDK.
        if self._cliente is None:
            import anthropic  # ant auth login o ANTHROPIC_API_KEY

            self._cliente = anthropic.Anthropic()
        return self._cliente

    def responder(self, telefono: str, texto: str) -> str:
        mensajes = self.historiales.setdefault(telefono, [])
        mensajes.append({"role": "user", "content": texto})

        for paso in range(MAX_PASOS):
            resp = self.cliente.beta.messages.create(
                model=MODELO,
                max_tokens=16000,
                system=SYSTEM + f"\nFecha de hoy: {date.today().isoformat()}.",
                tools=tools.DEFINICIONES,
                messages=mensajes,
                # Chat de atención: effort bajo basta y responde más rápido.
                output_config={"effort": "low"},
                # Si el modelo rechaza la solicitud por política, el servidor la
                # reintenta con otro modelo dentro de la misma llamada.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            # Se guarda el contenido completo (no solo el texto), tal como llegó.
            mensajes.append({"role": "assistant", "content": resp.content})

            if resp.stop_reason == "tool_use":
                resultados = []
                for bloque in resp.content:
                    if bloque.type != "tool_use":
                        continue
                    contenido, es_error = tools.ejecutar(self.con, telefono, bloque.name, bloque.input)
                    log.info("paso=%s herramienta=%s entrada=%s error=%s", paso, bloque.name, bloque.input, es_error)
                    resultados.append({
                        "type": "tool_result",
                        "tool_use_id": bloque.id,
                        "content": contenido,
                        "is_error": es_error,
                    })
                mensajes.append({"role": "user", "content": resultados})
                continue

            if resp.stop_reason == "refusal":
                return "Disculpa, no puedo ayudarte con eso. Un asesor te escribirá pronto."

            texto_final = "".join(b.text for b in resp.content if b.type == "text").strip()
            if resp.stop_reason == "max_tokens":
                log.warning("respuesta cortada por max_tokens")
            return texto_final or "Disculpa, ¿me repites tu consulta?"

        log.error("se alcanzó MAX_PASOS para %s", telefono)
        return "Tuve un problema procesando tu pedido. Un asesor te escribirá en breve."
