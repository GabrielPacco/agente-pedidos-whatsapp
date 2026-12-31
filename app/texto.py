"""Normaliza texto para buscar como escribe la gente en WhatsApp.

"Azúcar", "azucar" y "AZUCARES" deben encontrar lo mismo, y "5 kg" igual que "5kg".
"""
import re
import unicodedata

VACIAS = set(
    "a al algo con cual cuales cuanto cuanta cuesta cuestan de del el ella en es esta hay la las lo los "
    "me mi mis necesito para por precio que quiero se si son su sus tiene tienen un una unas uno unos y".split()
)
UNIDADES = r"(kg|kilos?|gr?|gramos?|lt?|litros?|ml)"
ABREVIAR = {"kilo": "kg", "kilos": "kg", "gr": "g", "gramo": "g", "gramos": "g", "lt": "l", "litro": "l", "litros": "l"}


def palabras(texto: str) -> list[str]:
    """Minúsculas, sin tildes, con las medidas pegadas: 'Arroz 5 Kilos' -> ['arroz', '5kg']."""
    plano = unicodedata.normalize("NFKD", texto.lower())
    plano = "".join(c for c in plano if not unicodedata.combining(c))
    plano = re.sub(rf"(\d+)\s*{UNIDADES}\b", lambda m: m[1] + ABREVIAR.get(m[2], m[2]), plano)
    return re.findall(r"[a-z0-9]+", plano)


def raiz(palabra: str) -> str:
    """Quita el plural de forma sencilla: arroces -> arroz, aceites -> aceit (se busca por prefijo)."""
    if any(c.isdigit() for c in palabra) or len(palabra) < 4:
        return palabra
    if palabra.endswith("ces"):
        return palabra[:-3] + "z"
    if palabra.endswith("es"):
        return palabra[:-2]
    return palabra.removesuffix("s")


def terminos(texto: str) -> list[str]:
    """Raíces de las palabras que importan para buscar, sin repetir."""
    return list(dict.fromkeys(raiz(p) for p in palabras(texto) if p not in VACIAS))
