import json
from concurrent.futures import ThreadPoolExecutor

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


@pytest.mark.parametrize("texto, sku", [
    ("azucar", "AZU-1KG"), ("atun", "ATU-170"), ("lacteos", "LEC-400"), ("arroces", "ARR-5KG"),
    ("aceites", "ACE-1L"), ("leche gloria", "LEC-400"), ("arroz de 5 kilos", "ARR-5KG"), ("inca kola 3l", "GAS-3L"),
])
def test_buscar_como_escribe_la_gente(con, texto, sku):
    assert [p["sku"] for p in tools.buscar_productos(con, texto)] == [sku]


def test_buscar_no_inventa_parecidos(con):
    assert tools.buscar_productos(con, "queso 5 kg") == []  # no debe ofrecer arroz por ser de 5 kg
    assert tools.buscar_productos(con, "") == []


@pytest.mark.parametrize("consulta, titulo", [
    ("a que hora atienden", "Horario de atención"),
    ("costo de envio", "Costo de envío y pedido mínimo"),
    ("aceptan yape", "Formas de pago"),
    ("reparten en Cayma", "Zonas y días de reparto"),
    ("producto vencido devolucion", "Cambios y devoluciones"),
    ("necesito factura", "Boletas y facturas"),
    ("credito", "Crédito para bodegas"),
])
def test_politicas_encuentra_la_seccion(con, consulta, titulo):
    assert tools.consultar_politicas(con, consulta)[0]["titulo"] == titulo


def test_politicas_sin_coincidencias_o_con_simbolos(con):
    assert tools.consultar_politicas(con, "criptomonedas") == []
    assert tools.consultar_politicas(con, '"* OR (') == []


def test_escalar_no_duplica_el_caso(con):
    a = tools.escalar_a_asesor(con, TEL, "Reclamo por producto roto")
    b = tools.escalar_a_asesor(con, TEL, "Pide que lo llamen")
    assert a["caso"] == b["caso"]


def test_pedidos_simultaneos_no_venden_de_mas(tmp_path):
    """Dos servidores (dos conexiones) quieren las últimas unidades a la vez."""
    ruta = tmp_path / "t.db"
    conexiones = [db.conectar(ruta) for _ in range(4)]
    db.inicializar(conexiones[0])

    def pedir(c):
        try:
            tools.crear_pedido(c, TEL, "Bodega", [{"sku": "DET-2KG", "cantidad": 25}])  # hay 40
            return True
        except tools.ErrorDeHerramienta:
            return False

    with ThreadPoolExecutor(4) as hilos:
        assert sum(hilos.map(pedir, conexiones)) == 1
    assert stock(conexiones[0], "DET-2KG") == 15
    for c in conexiones:
        c.close()
