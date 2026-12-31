"""Prueba el bucle del agente con un cliente falso: no llama a la API real."""
from types import SimpleNamespace as NS

import anthropic
import httpx
import pytest

from app import db, historial
from app.agent import Agente

TEL = "51900000001"


class ClienteFalso:
    """Imita client.beta.messages.create devolviendo respuestas guionadas."""

    def __init__(self, respuestas):
        self.respuestas = list(respuestas)
        self.llamadas = []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kwargs):
        # copia superficial del historial tal como se envió en esta llamada
        self.llamadas.append({**kwargs, "messages": list(kwargs["messages"])})
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def texto(t):
    return NS(type="text", text=t)


def uso(id_, nombre, entrada):
    return NS(type="tool_use", id=id_, name=nombre, input=entrada)


def fin(t):
    return NS(stop_reason="end_turn", content=[texto(t)])


def fallo_de_red():
    return anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))


@pytest.fixture
def con():
    c = db.conectar(":memory:")
    db.inicializar(c)
    return c


def test_usa_la_herramienta_y_devuelve_el_resultado_al_modelo(con):
    falso = ClienteFalso([
        NS(stop_reason="tool_use", content=[texto("Déjame revisar."), uso("t1", "buscar_productos", {"texto": "arroz"})]),
        NS(stop_reason="end_turn", content=[texto("El arroz Costeño de 5 kg está a S/ 24.90.")]),
    ])
    agente = Agente(con, cliente_api=falso)

    assert "24.90" in agente.responder(TEL, "¿a cuánto el arroz?")

    segunda = falso.llamadas[1]["messages"]
    resultado = segunda[-1]["content"][0]
    assert resultado["type"] == "tool_result" and resultado["tool_use_id"] == "t1"
    assert "ARR-5KG" in resultado["content"] and resultado["is_error"] is False
    assert falso.llamadas[0]["tools"][0]["name"] == "buscar_productos"


def test_varias_herramientas_en_un_turno_van_en_un_solo_mensaje(con):
    falso = ClienteFalso([
        NS(stop_reason="tool_use", content=[
            uso("a", "buscar_productos", {"texto": "aceite"}),
            uso("b", "buscar_productos", {"texto": "azúcar"}),
        ]),
        NS(stop_reason="end_turn", content=[texto("Listo.")]),
    ])
    Agente(con, cliente_api=falso).responder(TEL, "aceite y azúcar")
    resultados = falso.llamadas[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in resultados] == ["a", "b"]


def test_error_de_herramienta_se_marca_is_error(con):
    falso = ClienteFalso([
        NS(stop_reason="tool_use", content=[uso("t1", "crear_pedido", {"cliente": "Bodega", "items": [{"sku": "ATU-170", "cantidad": 5}]})]),
        NS(stop_reason="end_turn", content=[texto("No hay stock de atún.")]),
    ])
    Agente(con, cliente_api=falso).responder(TEL, "sí, confirma")
    resultado = falso.llamadas[1]["messages"][-1]["content"][0]
    assert resultado["is_error"] is True and "Stock insuficiente" in resultado["content"]


def test_historial_se_mantiene_por_telefono(con):
    falso = ClienteFalso([
        NS(stop_reason="end_turn", content=[texto("Hola")]),
        NS(stop_reason="end_turn", content=[texto("Claro")]),
    ])
    agente = Agente(con, cliente_api=falso)
    agente.responder(TEL, "hola")
    agente.responder(TEL, "quiero arroz")
    assert len(falso.llamadas[1]["messages"]) == 3  # user, assistant, user


def test_rechazo_empieza_una_conversacion_nueva(con):
    falso = ClienteFalso([NS(stop_reason="refusal", content=[]), fin("Hola")])
    agente = Agente(con, cliente_api=falso)
    assert "no puedo ayudarte" in agente.responder(TEL, "algo prohibido")
    agente.responder(TEL, "hola")
    assert len(falso.llamadas[1]["messages"]) == 1  # no se reenvía el mensaje rechazado


def test_tope_de_pasos(con, monkeypatch):
    monkeypatch.setattr("app.agent.MAX_PASOS", 2)
    bucle = [NS(stop_reason="tool_use", content=[uso(f"t{i}", "buscar_productos", {"texto": "x"})]) for i in range(2)]
    assert "asesor" in Agente(con, cliente_api=ClienteFalso(bucle)).responder(TEL, "...")
    assert con.execute("SELECT COUNT(*) FROM escalamientos").fetchone()[0] == 1  # el aviso es real


def test_el_historial_sobrevive_a_un_reinicio(tmp_path):
    ruta = tmp_path / "t.db"
    c1 = db.conectar(ruta)
    db.inicializar(c1)
    Agente(c1, cliente_api=ClienteFalso([fin("Hola")])).responder(TEL, "soy Rosita")
    c1.close()

    c2 = db.conectar(ruta)
    db.inicializar(c2)
    falso = ClienteFalso([fin("Claro")])
    Agente(c2, cliente_api=falso).responder(TEL, "quiero arroz")
    enviados = falso.llamadas[0]["messages"]
    assert [m["role"] for m in enviados] == ["user", "assistant", "user"]
    assert enviados[0]["content"][1]["text"] == "soy Rosita"
    c2.close()


def test_historial_solo_crece(con):
    """Cada llamada debe repetir la anterior idéntica: si no, se pierde la caché."""
    falso = ClienteFalso([
        NS(stop_reason="tool_use", content=[uso("t1", "buscar_productos", {"texto": "arroz"})]), fin("S/ 24.90"), fin("Listo"),
    ])
    agente = Agente(con, cliente_api=falso)
    agente.responder(TEL, "¿arroz?")
    agente.responder(TEL, "gracias")
    a, b, c = (ll["messages"] for ll in falso.llamadas)
    assert b[:len(a)] == a and c[:len(b)] == b
    assert len({ll["system"] for ll in falso.llamadas}) == 1


def test_falla_de_la_api_despues_del_pedido_no_lo_duplica(con):
    falso = ClienteFalso([
        NS(stop_reason="tool_use", content=[
            uso("t1", "crear_pedido", {"cliente": "Rosita", "items": [{"sku": "ARR-5KG", "cantidad": 1}]})]),
        fallo_de_red(),
        fin("Tu pedido 1 ya está registrado."),
    ])
    agente = Agente(con, cliente_api=falso)
    assert "problema técnico" in agente.responder(TEL, "sí")
    agente.responder(TEL, "¿se registró?")
    # El modelo ve el resultado del pedido en el historial.
    assert any(b["type"] == "tool_result" and "pedido_id" in b["content"]
               for m in falso.llamadas[2]["messages"] for b in m["content"])


def test_respuesta_cortada_no_ejecuta_herramientas(con):
    falso = ClienteFalso([NS(stop_reason="max_tokens", content=[
        uso("t1", "crear_pedido", {"cliente": "Rosita", "items": [{"sku": "ARR-5KG", "cantidad": 1}]})])])
    Agente(con, cliente_api=falso).responder(TEL, "sí")
    assert con.execute("SELECT COUNT(*) FROM pedidos").fetchone()[0] == 0


def test_conversacion_vencida_empieza_de_cero(con, monkeypatch):
    falso = ClienteFalso([fin("Hola"), fin("Hola")])
    agente = Agente(con, cliente_api=falso)
    agente.responder(TEL, "hola")
    monkeypatch.setattr(historial, "INACTIVIDAD", 0)
    agente.responder(TEL, "hola de nuevo")
    assert len(falso.llamadas[1]["messages"]) == 1


def test_chat_visible_oculta_herramientas_y_fecha(con):
    falso = ClienteFalso([
        NS(stop_reason="tool_use", content=[texto("Reviso."), uso("t1", "buscar_productos", {"texto": "arroz"})]), fin("S/ 24.90"),
    ])
    Agente(con, cliente_api=falso).responder(TEL, "¿arroz?")
    assert historial.visible(con, TEL) == [{"de": "cliente", "texto": "¿arroz?"}, {"de": "bot", "texto": "S/ 24.90"}]
