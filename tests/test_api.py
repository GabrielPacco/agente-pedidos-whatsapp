import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient


def payload_de_meta():
    return {"entry": [{"changes": [{"value": {"messages": [
        {"id": "wamid.1", "from": "51911111111", "type": "text", "text": {"body": "precio del aceite"}},
        {"id": "wamid.2", "from": "51911111111", "type": "audio", "audio": {}},
    ]}}]}]}


@pytest.fixture
def cliente(monkeypatch, tmp_path):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("WA_VERIFY_TOKEN", "secreto")
    import importlib

    import app.main as main

    main = importlib.reload(main)
    monkeypatch.setattr(main.agente, "responder", lambda tel, txt: f"eco:{txt}")
    return TestClient(main.app), main


def test_chat(cliente):
    c, _ = cliente
    r = c.post("/chat", json={"telefono": "51900000001", "mensaje": "hola"})
    assert r.status_code == 200 and r.json()["respuesta"] == "eco:hola"


def test_chat_valida_entrada(cliente):
    c, _ = cliente
    assert c.post("/chat", json={"telefono": "1", "mensaje": ""}).status_code == 422


def test_verificacion_webhook(cliente):
    c, _ = cliente
    ok = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "secreto", "hub.challenge": "123"})
    assert ok.status_code == 200 and ok.text == "123"
    mal = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "otro", "hub.challenge": "123"})
    assert mal.status_code == 403


def test_extraer_mensajes_de_payload_de_meta(cliente):
    _, main = cliente
    assert main.extraer_mensajes(payload_de_meta()) == [
        {"id": "wamid.1", "telefono": "51911111111", "texto": "precio del aceite"},
        {"id": "wamid.2", "telefono": "51911111111", "texto": None},
    ]


def test_webhook_no_procesa_dos_veces_el_mismo_mensaje(cliente, monkeypatch):
    c, main = cliente
    vistos = []
    monkeypatch.setattr(main, "procesar_y_responder", lambda tel, txt: vistos.append(txt))
    for _ in range(2):  # Meta reenvía
        assert c.post("/webhook", json=payload_de_meta()).status_code == 200
    assert vistos == ["precio del aceite", None]


def test_webhook_exige_firma_si_whatsapp_esta_conectado(cliente, monkeypatch):
    c, main = cliente
    cuerpo = json.dumps({"entry": []}).encode()
    monkeypatch.setattr(main, "WA_TOKEN", "token")
    assert c.post("/webhook", content=cuerpo).status_code == 401  # sin secreto no se acepta nada
    monkeypatch.setattr(main, "WA_APP_SECRET", "clave")
    assert c.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": "sha256=mala"}).status_code == 401
    firma = "sha256=" + hmac.new(b"clave", cuerpo, hashlib.sha256).hexdigest()
    assert c.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firma}).status_code == 200


def test_panel_y_chat_web_se_apagan_fuera_de_la_demo(cliente, monkeypatch):
    c, main = cliente
    assert c.get("/panel").status_code == 200
    monkeypatch.setattr(main, "DEMO_WEB", False)
    assert c.get("/panel").status_code == 404
    assert c.post("/chat", json={"telefono": "51900000001", "mensaje": "hola"}).status_code == 404
