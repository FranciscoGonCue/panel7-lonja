"""
parse.py — Extrae de un artículo de AgroNews las cotizaciones de cereales
de la Lonja del Ebro y la fecha de la sesión.

Está pensado para no romperse si cambia el formato:
  * Prueba varias estrategias (tablas y texto) y cada una aporta "votos".
  * Reconoce los productos por patrones flexibles (sin acentos, mayúsculas
    ni espacios) en vez de por posiciones fijas.
  * Descarta las secciones de ecológico y los precios fuera de rango.
  * Si algo no se encuentra, simplemente no devuelve ese producto: nunca
    se inventa un dato.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from bs4 import BeautifulSoup

MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def norm(s: str) -> str:
    """minúsculas, sin acentos y con espacios simples."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("≥", ">=").replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip().lower()


# ---------------------------------------------------------------------------
# Productos: patrones para filas de tabla y para texto, y rango razonable
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Producto:
    key: str
    row: tuple[str, ...]          # regex sobre el nombre de la fila (normalizado)
    text: tuple[str, ...]         # regex sobre frases (normalizadas) con un grupo de precio
    lo: int                       # rango plausible €/t
    hi: int
    excl: str = r"$^"             # si aparece entre el nombre y el precio, no vale


P = r"(\d{3})(?:[.,]\d{1,2})?\s*(?:€|euros|eur)"   # precio de 3 cifras seguido de unidad
GAP = r"[^.;]{0,70}?"                             # hueco corto dentro de la misma frase

PRODUCTOS = (
    Producto("trigo_pienso",
             (r"^trigo (pienso|forrajero)\b",),
             (rf"trigo (?:pienso|forrajero)(?: o forrajero)?{GAP}{P}",),
             120, 500, r"ecolog"),
    Producto("cebada",
             (r"^cebada\b.*(>|>=|mas de|\+|superior a)\s*64", r"^cebada (pienso )?\+?64"),
             (rf"cebada (?:de )?(?:mas de |\+|>)\s*64{GAP}{P}", rf"\bla cebada{GAP}{P}"),
             100, 450, r"60\s*/\s*64|malter|cervec"),
    Producto("maiz",
             (r"^maiz( nacional| grano| grano nacional)?$", r"^maiz nacional\b"),
             (rf"maiz(?: nacional)?{GAP}{P}",),
             120, 500, r"importac|ecolog"),
    Producto("trigo_duro",
             (r"^trigo duro (tipo )?1\b", r"^(trigo duro )?tipo 1\b"),
             (rf"trigo duro(?: tipo 1)?{GAP}{P}", r"trigo duro[^.]{0,250}?tipo 1:?\s*" + P),
             150, 700, r"tipo [2-4]|ecolog|\b(2|3|4)\b"),
    Producto("girasol",
             (r"^girasol alto oleico\b",),
             (rf"girasol alto oleico{GAP}{P}",),
             250, 1100, r"linoleic|convencional"),
    Producto("colza",
             (r"^colza( grano)?$",),
             (rf"\bcolza{GAP}{P}",),
             250, 1000, r"harina|importac|girasol"),
)
POR_KEY = {p.key: p for p in PRODUCTOS}


@dataclass
class Resultado:
    fecha: date | None = None
    precios: dict[str, int] = field(default_factory=dict)
    metodo: dict[str, str] = field(default_factory=dict)       # "tabla" / "texto" / "tabla+texto"
    proxima: str | None = None                                  # "miércoles 9/12"
    avisos: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Fecha de la sesión
# ---------------------------------------------------------------------------
def _publicado(soup: BeautifulSoup) -> date | None:
    for attrs in ({"property": "article:published_time"}, {"itemprop": "datePublished"},
                  {"name": "date"}, {"property": "og:updated_time"}):
        m = soup.find("meta", attrs=attrs)
        if m and m.get("content"):
            try:
                return datetime.fromisoformat(m["content"].replace("Z", "+00:00")).date()
            except ValueError:
                pass
    t = soup.find("time")
    if t and t.get("datetime"):
        try:
            return datetime.fromisoformat(t["datetime"].replace("Z", "+00:00")).date()
        except ValueError:
            pass
    return None


def _fechas_en(texto: str, anio_def: int) -> list[date]:
    out = []
    pat = r"(\d{1,2}) de (" + "|".join(MESES) + r")(?: de(?:l)? (\d{4}))?"
    for m in re.finditer(r"sesion(?:es)?[^.]{0,40}?" + pat, texto):
        d, mes, a = int(m.group(1)), MESES[m.group(2)], int(m.group(3) or anio_def)
        try:
            out.append(date(a, mes, d))
        except ValueError:
            pass
    return out


def fecha_sesion(soup: BeautifulSoup, texto_n: str, url: str) -> date | None:
    pub = _publicado(soup)
    anio = pub.year if pub else date.today().year

    def valida(f: date) -> bool:
        return pub is None or (pub - timedelta(days=21) <= f <= pub + timedelta(days=1))

    # 1) "sesión del 30 de noviembre de 2026" en título y texto (la más repetida)
    titulo = norm(soup.title.get_text() if soup.title else "")
    cands = [f for f in _fechas_en(titulo + " . " + texto_n, anio) if valida(f)]
    # ajuste de año en diciembre/enero
    cands += [f.replace(year=f.year - 1) for f in cands if pub and f > pub + timedelta(days=1)]
    if cands:
        return Counter(cands).most_common(1)[0][0]

    # 2) la URL: ...-16-noviembre-2026-... o ...-semana-49-2026
    slug = norm(url)
    m = re.search(r"(\d{1,2})-(" + "|".join(MESES) + r")-(\d{4})", slug)
    if m:
        try:
            f = date(int(m.group(3)), MESES[m.group(2)], int(m.group(1)))
            if valida(f):
                return f
        except ValueError:
            pass
    m = re.search(r"semana-(\d{1,2})-(\d{4})", slug) or re.search(r"semana (\d{1,2}) de (\d{4})", texto_n)
    if m:
        try:
            f = date.fromisocalendar(int(m.group(2)), int(m.group(1)), 1)
            if valida(f):
                return f
        except ValueError:
            pass

    # 3) fechas "d de mes" sueltas cerca de "lonja"
    pat = r"(\d{1,2}) de (" + "|".join(MESES) + r")(?: de (\d{4}))?"
    sueltas = []
    for m in re.finditer(pat, titulo + " . " + texto_n[:1500]):
        try:
            f = date(int(m.group(3) or anio), MESES[m.group(2)], int(m.group(1)))
        except ValueError:
            continue
        if valida(f):
            sueltas.append(f)
    if sueltas:
        return Counter(sueltas).most_common(1)[0][0]
    return None


def proxima_sesion(texto_n: str, ref: date | None) -> str | None:
    pat = (r"proxima sesion[^.]{0,80}?(?:(lunes|martes|miercoles|jueves|viernes)\s+)?(?:dia\s+)?"
           r"(\d{1,2}) de (" + "|".join(MESES) + r")")
    m = re.search(pat, texto_n)
    if not m:
        return None
    d, mes = int(m.group(2)), MESES[m.group(3)]
    anio = ref.year if ref else date.today().year
    try:
        f = date(anio, mes, d)
        if ref and f < ref:
            f = date(anio + 1, mes, d)
    except ValueError:
        return None
    return f"{DIAS[f.weekday()]} {f.day}/{f.month}"


# ---------------------------------------------------------------------------
# Números
# ---------------------------------------------------------------------------
def _num(celda: str) -> float | None:
    """'1.234,5 €/t' -> 1234.5 ; '243' -> 243 ; '240-245' -> 242.5 ; texto -> None"""
    c = norm(celda)
    if not c or "sin" in c or "s/c" in c or c in {"-", "—", "–", "="}:
        return None
    rng = re.match(r"^(\d{2,4})(?:[.,]\d+)?\s*[-–a]\s*(\d{2,4})(?:[.,]\d+)?", c)
    if rng:
        return (float(rng.group(1)) + float(rng.group(2))) / 2
    m = re.search(r"[+-]?\d{1,3}(?:\.\d{3})*(?:,\d+)?|[+-]?\d+(?:\.\d+)?", c)
    if not m:
        return None
    t = m.group(0)
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Estrategia 1: tablas
# ---------------------------------------------------------------------------
def _tabla_ecologica(tabla, encab: list[str]) -> bool:
    previo = tabla.find_previous(["h1", "h2", "h3", "h4", "strong"])
    contexto = " ".join(encab) + " " + norm(previo.get_text(" ")) if previo else " ".join(encab)
    return "ecolog" in contexto or "biolog" in contexto


def _col_actual(encab: list[str]) -> int | None:
    for i, h in enumerate(encab):
        if "actual" in h or "nuevo" in h or "hoy" in h:
            return i
    for i, h in enumerate(encab):
        if ("precio" in h or "cotiz" in h or "€/t" in h) and "anterior" not in h and "dif" not in h \
                and "varia" not in h:
            return i
    return None


def desde_tablas(soup: BeautifulSoup) -> dict[str, int]:
    votos: dict[str, list[int]] = {}
    for tabla in soup.find_all("table"):
        filas = [[c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])] for tr in tabla.find_all("tr")]
        filas = [f for f in filas if any(x.strip() for x in f)]
        if len(filas) < 2:
            continue
        encab = [norm(x) for x in filas[0]]
        if _tabla_ecologica(tabla, encab):
            continue
        col = _col_actual(encab)
        for f in filas[1:]:
            if not f:
                continue
            nombre = norm(f[0])
            nums = [_num(x) for x in f[1:]]
            for p in PRODUCTOS:
                if not any(re.search(r, nombre) for r in p.row):
                    continue
                v = None
                if col is not None and 0 < col < len(f):
                    v = _num(f[col])
                if v is None:
                    grandes = [n for n in nums if n is not None and p.lo <= n <= p.hi]
                    if len(grandes) >= 2:
                        v = grandes[1]          # anterior, actual
                    elif grandes:
                        v = grandes[0]
                if v is not None and p.lo <= v <= p.hi:
                    votos.setdefault(p.key, []).append(round(v))
                break
    return {k: Counter(v).most_common(1)[0][0] for k, v in votos.items()}


# ---------------------------------------------------------------------------
# Estrategia 2: texto
# ---------------------------------------------------------------------------
def _frases(texto_n: str) -> list[str]:
    # separa en frases sin romper "1.050" ni "243,5"
    partes = re.split(r"[.!?](?=\s|$)|\n", texto_n)
    return [p.strip() for p in partes if p.strip()]


# palabras que indican que el número no es la cotización de hoy
CONTEXTO_MALO = re.compile(r"barrera|cerca de|acerc|frente a|hace (un|una|\d)|anterior|antes|respecto|diferencia|"
                           r"prima|desde los|lejos|maximo|minimo|record|media|promedio|ano pasado")


def desde_texto(texto_n: str) -> dict[str, int]:
    votos: dict[str, list[int]] = {}
    for fr in _frases(texto_n):
        if "ecolog" in fr or "biolog" in fr or "importacion" in fr:
            continue
        for p in PRODUCTOS:
            for rx in p.text:
                for m in re.finditer(rx, fr):
                    v = int(m.group(1))
                    hueco = fr[m.start():m.start(1)]
                    if re.search(p.excl, hueco) or CONTEXTO_MALO.search(hueco):
                        continue
                    # "producto: 577 €/t" es la forma más fiable: vale doble
                    peso = 2 if re.search(r":\s*$", fr[m.start():m.start(1)]) else 1
                    # descarta "sube 10 €/t" capturado como 3 cifras de otra cosa
                    antes = fr[max(0, m.start(1) - 25):m.start(1)]
                    if re.search(r"(sube|baja|gana|pierde|cae|repunta|avanza|retrocede)\w*\s*(hasta\s*)?$", antes) \
                            and v < 60:
                        continue
                    if p.lo <= v <= p.hi:
                        votos.setdefault(p.key, []).extend([v] * peso)
    return {k: Counter(v).most_common(1)[0][0] for k, v in votos.items()}


# ---------------------------------------------------------------------------
def parse_articulo(html: str, url: str = "") -> Resultado:
    soup = BeautifulSoup(html, "html.parser")
    cuerpo = soup.find("article") or soup.find("main") or soup.body or soup
    for t in cuerpo.find_all(["script", "style", "nav", "aside", "footer", "form"]):
        t.decompose()
    # quita bloques de "noticias relacionadas" que traen precios de otras fechas
    for t in cuerpo.find_all(class_=re.compile(r"related|relacionad|share|comment|widget", re.I)):
        t.decompose()

    texto_n = norm(cuerpo.get_text("\n"))
    r = Resultado()
    r.fecha = fecha_sesion(soup, texto_n, url)
    if "ebro" not in texto_n and "zaragoza" not in texto_n:
        r.avisos.append("el artículo no menciona la Lonja del Ebro")
        return r

    t1 = desde_tablas(cuerpo)
    t2 = desde_texto(texto_n)
    for k in POR_KEY:
        a, b = t1.get(k), t2.get(k)
        if a is not None and b is not None:
            r.precios[k] = a
            r.metodo[k] = "tabla+texto" if a == b else "tabla"
            if a != b:
                r.avisos.append(f"{k}: tabla {a} y texto {b} no coinciden; se usa la tabla")
        elif a is not None:
            r.precios[k], r.metodo[k] = a, "tabla"
        elif b is not None:
            r.precios[k], r.metodo[k] = b, "texto"
    r.proxima = proxima_sesion(texto_n, r.fecha)
    return r


def enlaces_busqueda(html: str, base: str) -> list[str]:
    """Enlaces a artículos de la Lonja del Ebro en una página de resultados o portada."""
    soup = BeautifulSoup(html, "html.parser")
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        h = a["href"].split("#")[0]
        if h.startswith("/"):
            h = base.rstrip("/") + h
        if not h.startswith(base):
            continue
        hn = norm(h + " " + a.get_text(" "))
        if "ebro" not in hn or any(x in hn for x in ("/tag/", "/tags/", "/category/", "/search/", "/feed", "/page/",
                                                     "?s=", "/author/", "/blog/")):
            continue
        if not ("lonja" in hn or "cereal" in hn or "trigo" in hn or "cebada" in hn):
            continue
        if h not in out:
            out.append(h)
    return out
