"""Base de datos SQLite: catálogo, pedidos, conversaciones y políticas."""
import re
import sqlite3
import threading
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
DB_PATH = RAIZ / "distribuidora.db"
CONOCIMIENTO = RAIZ / "conocimiento"

# FastAPI atiende en varios hilos y todos comparten una conexión: sin este candado,
# un hilo podría confirmar o deshacer la transacción a medias de otro.
candado = threading.RLock()

ESQUEMA = """
CREATE TABLE IF NOT EXISTS productos (
    sku        TEXT PRIMARY KEY,
    nombre     TEXT NOT NULL,
    categoria  TEXT NOT NULL,
    precio     REAL NOT NULL CHECK (precio > 0),
    stock      INTEGER NOT NULL CHECK (stock >= 0)
);
CREATE TABLE IF NOT EXISTS pedidos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente    TEXT NOT NULL,
    telefono   TEXT NOT NULL,
    estado     TEXT NOT NULL DEFAULT 'registrado',
    total      REAL NOT NULL,
    creado_en  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS pedido_items (
    pedido_id  INTEGER NOT NULL REFERENCES pedidos(id),
    sku        TEXT NOT NULL REFERENCES productos(sku),
    cantidad   INTEGER NOT NULL CHECK (cantidad > 0),
    precio     REAL NOT NULL,
    PRIMARY KEY (pedido_id, sku)
);
CREATE TABLE IF NOT EXISTS conversaciones (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    telefono       TEXT NOT NULL,
    version        TEXT NOT NULL,
    abierta        INTEGER NOT NULL DEFAULT 1,
    actualizada_en REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversaciones_telefono ON conversaciones (telefono, abierta);
CREATE TABLE IF NOT EXISTS mensajes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversacion_id INTEGER NOT NULL REFERENCES conversaciones(id),
    rol             TEXT NOT NULL,
    contenido       TEXT NOT NULL  -- JSON con los bloques tal como van a la API
);
CREATE INDEX IF NOT EXISTS idx_mensajes_conversacion ON mensajes (conversacion_id);
-- Mensajes de WhatsApp ya recibidos: Meta puede enviar el mismo más de una vez.
CREATE TABLE IF NOT EXISTS recibidos (
    id          TEXT PRIMARY KEY,
    recibido_en TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS escalamientos (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    telefono  TEXT NOT NULL,
    motivo    TEXT NOT NULL,
    estado    TEXT NOT NULL DEFAULT 'pendiente',
    creado_en TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
-- Qué herramientas usó el agente, para poder auditar cada respuesta.
CREATE TABLE IF NOT EXISTS llamadas (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    telefono    TEXT NOT NULL,
    herramienta TEXT NOT NULL,
    entrada     TEXT NOT NULL,
    error       INTEGER NOT NULL,
    creado_en   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE VIRTUAL TABLE IF NOT EXISTS politicas
    USING fts5(titulo, texto, tokenize = "unicode61 remove_diacritics 2");
"""

PRODUCTOS_INICIALES = [
    ("ARR-5KG", "Arroz extra Costeño 5 kg", "abarrotes", 24.90, 120),
    ("AZU-1KG", "Azúcar rubia Cartavio 1 kg", "abarrotes", 4.20, 300),
    ("ACE-1L", "Aceite vegetal Primor 1 L", "abarrotes", 9.80, 80),
    ("LEC-400", "Leche evaporada Gloria 400 g (lata)", "lácteos", 4.10, 500),
    ("FID-500", "Fideo spaghetti Don Vittorio 500 g", "abarrotes", 3.60, 200),
    ("ATU-170", "Atún en trozos Florida 170 g", "conservas", 6.50, 0),
    ("DET-2KG", "Detergente Bolívar 2 kg", "limpieza", 21.50, 40),
    ("GAS-3L", "Gaseosa Inca Kola 3 L", "bebidas", 11.90, 60),
]


def conectar(ruta: str | Path = DB_PATH) -> sqlite3.Connection:
    con = sqlite3.connect(ruta, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def fragmentos(carpeta: Path = CONOCIMIENTO) -> list[tuple[str, str]]:
    """Parte los .md en secciones «## Título» para buscar y citar cada una por separado."""
    salida = []
    for archivo in sorted(carpeta.glob("*.md")):
        for seccion in re.split(r"^## ", archivo.read_text(encoding="utf-8"), flags=re.M)[1:]:
            titulo, _, texto = seccion.partition("\n")
            salida.append((titulo.strip(), texto.strip()))
    return salida


def inicializar(con: sqlite3.Connection) -> None:
    """Crea las tablas, carga el catálogo si está vacío y vuelve a indexar las políticas."""
    con.executescript(ESQUEMA)
    if con.execute("SELECT COUNT(*) FROM productos").fetchone()[0] == 0:
        con.executemany("INSERT INTO productos VALUES (?, ?, ?, ?, ?)", PRODUCTOS_INICIALES)
    con.execute("DELETE FROM politicas")
    con.executemany("INSERT INTO politicas (titulo, texto) VALUES (?, ?)", fragmentos())
    con.commit()
