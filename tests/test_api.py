import pytest
from fastapi.testclient import TestClient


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
    payload = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "51911111111", "type": "text", "text": {"body": "precio del aceite"}},
        {"from": "51911111111", "type": "image", "image": {}},
    ]}}]}]}
    assert main.extraer_mensajes(payload) == [("51911111111", "precio del aceite")]
