"""Prueba el bucle del agente con un cliente falso: no llama a la API real."""
from types import SimpleNamespace as NS

import pytest

from app import db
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
        return self.respuestas.pop(0)


def texto(t):
    return NS(type="text", text=t)


def uso(id_, nombre, entrada):
    return NS(type="tool_use", id=id_, name=nombre, input=entrada)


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


def test_rechazo_devuelve_mensaje_seguro(con):
    falso = ClienteFalso([NS(stop_reason="refusal", content=[])])
    assert "asesor" in Agente(con, cliente_api=falso).responder(TEL, "...")


def test_tope_de_pasos(con, monkeypatch):
    monkeypatch.setattr("app.agent.MAX_PASOS", 2)
    bucle = [NS(stop_reason="tool_use", content=[uso(f"t{i}", "buscar_productos", {"texto": "x"})]) for i in range(2)]
    assert "asesor" in Agente(con, cliente_api=ClienteFalso(bucle)).responder(TEL, "...")
