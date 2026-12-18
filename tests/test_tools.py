import json

import pytest

from app import db, tools

TEL = "51900000001"


@pytest.fixture
def con():
    c = db.conectar(":memory:")
    db.inicializar(c)
    return c


def stock(con, sku):
    return con.execute("SELECT stock FROM productos WHERE sku = ?", (sku,)).fetchone()[0]


def test_buscar_por_nombre_y_categoria(con):
    assert [p["sku"] for p in tools.buscar_productos(con, "ARROZ")] == ["ARR-5KG"]
    assert {p["sku"] for p in tools.buscar_productos(con, "lácteos")} == {"LEC-400"}


def test_crear_pedido_descuenta_stock_y_calcula_total(con):
    res = tools.crear_pedido(con, TEL, "Bodega Rosita", [
        {"sku": "ARR-5KG", "cantidad": 2},
        {"sku": "LEC-400", "cantidad": 10},
    ])
    assert res["total"] == round(2 * 24.90 + 10 * 4.10, 2)
    assert stock(con, "ARR-5KG") == 118
    assert stock(con, "LEC-400") == 490


def test_sku_repetido_se_suma(con):
    res = tools.crear_pedido(con, TEL, "Bodega Rosita", [
        {"sku": "AZU-1KG", "cantidad": 1}, {"sku": "AZU-1KG", "cantidad": 2},
    ])
    assert res["items"][0]["cantidad"] == 3


def test_stock_insuficiente_no_guarda_nada(con):
    with pytest.raises(tools.ErrorDeHerramienta, match="Stock insuficiente"):
        tools.crear_pedido(con, TEL, "Bodega Rosita", [
            {"sku": "ARR-5KG", "cantidad": 1},
            {"sku": "ATU-170", "cantidad": 1},  # stock 0
        ])
    assert stock(con, "ARR-5KG") == 120  # no se descontó a medias
    assert con.execute("SELECT COUNT(*) FROM pedidos").fetchone()[0] == 0


def test_estado_solo_para_el_mismo_telefono(con):
    pid = tools.crear_pedido(con, TEL, "Bodega Rosita", [{"sku": "GAS-3L", "cantidad": 1}])["pedido_id"]
    assert tools.estado_pedido(con, TEL, pid)["estado"] == "registrado"
    with pytest.raises(tools.ErrorDeHerramienta):
        tools.estado_pedido(con, "51999999999", pid)


def test_ejecutar_devuelve_error_al_modelo_en_vez_de_romperse(con):
    contenido, es_error = tools.ejecutar(con, TEL, "crear_pedido", {"cliente": "X", "items": [{"sku": "NOEXISTE", "cantidad": 1}]})
    assert es_error and "No existe" in contenido
    contenido, es_error = tools.ejecutar(con, TEL, "buscar_productos", {"texto": "aceite"})
    assert not es_error and json.loads(contenido)[0]["sku"] == "ACE-1L"
