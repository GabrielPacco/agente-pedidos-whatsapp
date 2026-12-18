"""Base de datos SQLite de la distribuidora: productos, pedidos y sus ítems."""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "distribuidora.db"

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


def inicializar(con: sqlite3.Connection) -> None:
    """Crea las tablas y carga el catálogo si está vacío."""
    con.executescript(ESQUEMA)
    if con.execute("SELECT COUNT(*) FROM productos").fetchone()[0] == 0:
        con.executemany("INSERT INTO productos VALUES (?, ?, ?, ?, ?)", PRODUCTOS_INICIALES)
    con.commit()
