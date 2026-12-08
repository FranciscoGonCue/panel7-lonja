"""
run.py — Actualiza data/lonja.json con las sesiones de la Lonja del Ebro.

    python -m scraper.run                      # actualización normal (semanal)
    python -m scraper.run --backfill 5         # además recorre 5 páginas de búsqueda (histórico)
    python -m scraper.run --dry-run            # no escribe nada, solo informa

Reglas para que nada "reviente":
  * Nunca borra histórico: solo añade o corrige sesiones.
  * Un precio nuevo solo entra si está en rango y no salta más de lo
    razonable respecto a la sesión anterior (salvo que tabla y texto
    coincidan, que entonces es casi seguro).
  * Si no consigue nada (web caída, cambio de formato), deja el archivo
    como estaba y lo avisa; la pantalla sigue con los últimos datos buenos.
  * El archivo se escribe de forma atómica y se valida antes.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.robotparser
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .parse import DIAS, PRODUCTOS, enlaces_busqueda, parse_articulo

BASE = "https://www.agronewscastillayleon.com"
BUSQUEDAS = ("/?s=lonja+ebro", "/?s=lonja+del+ebro+cereales")
UA = "panel7-lonja/1.0 (precios semanales para una pantalla personal; 1 consulta/semana)"
PAUSA = 2.0                      # segundos entre peticiones (educado con la web)
MAX_ARTICULOS = 12               # por ejecución normal
FUERZA = {"tabla+texto": 3, "tabla": 2, "texto": 1}

# nombre, especificación y color de cada producto en la pantalla
FICHA = {
    "trigo_pienso": ("Trigo blando", "Pienso / forrajero", "E8B04B"),
    "cebada":       ("Cebada", "Pienso >64 kg/hl", "C9D67A"),
    "maiz":         ("Maíz", "Grano nacional", "F2D13D"),
    "trigo_duro":   ("Trigo duro", "Tipo 1", "D9894A"),
    "girasol":      ("Girasol", "Alto oleico", "F5A623"),
    "colza":        ("Colza", "Grano", "8BC34A"),
}


def log(msg: str, nivel: str = "info") -> None:
    if nivel != "info" and os.environ.get("GITHUB_ACTIONS"):
        print(f"::{nivel}::{msg}")
    else:
        print(f"[{nivel}] {msg}")


# --------------------------------------------------------------------------- red
class Web:
    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "es-ES,es;q=0.9"})
        reintentos = Retry(total=3, backoff_factor=3, status_forcelist=(429, 500, 502, 503, 504),
                           allowed_methods=("GET",), respect_retry_after_header=True)
        self.s.mount("https://", HTTPAdapter(max_retries=reintentos))
        self.robots = urllib.robotparser.RobotFileParser()
        try:
            r = self.s.get(BASE + "/robots.txt", timeout=20)
            self.robots.parse(r.text.splitlines() if r.ok else [])
        except requests.RequestException:
            self.robots.parse([])
        self.ultima = 0.0

    def get(self, url: str) -> str | None:
        if not self.robots.can_fetch(UA, url):
            log(f"robots.txt no permite {url}; se omite", "warning")
            return None
        espera = PAUSA - (time.time() - self.ultima)
        if espera > 0:
            time.sleep(espera)
        self.ultima = time.time()
        try:
            r = self.s.get(url, timeout=25)
        except requests.RequestException as e:
            log(f"sin respuesta de {url}: {e}", "warning")
            return None
        if r.status_code != 200:
            log(f"{url} devolvió {r.status_code}", "warning")
            return None
        r.encoding = r.apparent_encoding if not r.encoding or r.encoding.lower() == "iso-8859-1" else r.encoding
        return r.text


# --------------------------------------------------------------------------- datos
def cargar(ruta: Path) -> dict:
    try:
        with open(ruta, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("products"), list):
            return d
    except (OSError, ValueError):
        pass
    log(f"{ruta} no existe o está dañado: se empieza de cero", "warning")
    return {"market": "Lonja del Ebro (Zaragoza)", "unit": "€/t", "next_session": "", "products": []}


def producto_de(d: dict, key: str) -> dict:
    nombre, spec, color = FICHA[key]
    for p in d["products"]:
        if p.get("key") == key or p.get("name") == nombre:
            p["key"] = key
            p.setdefault("spec", spec)
            p.setdefault("color", color)
            p.setdefault("history", [])
            return p
    p = {"key": key, "name": nombre, "spec": spec, "color": color, "history": []}
    d["products"].append(p)
    return p


def _salto_ok(hist: list, f: date, v: int) -> bool:
    """compara con las sesiones más cercanas antes y después (hasta 45 días)."""
    for lado in (-1, 1):
        cerca = [(abs((date.fromisoformat(x[0]) - f).days), x[1]) for x in hist
                 if (date.fromisoformat(x[0]) - f).days * lado > 3]
        if not cerca:
            continue
        dias, w = min(cerca)
        if dias <= 45 and abs(v - w) > max(25, 0.08 * w):
            return False
    return True


def fusionar(d: dict, fecha: date, precios: dict, metodos: dict, url: str, avisos: list) -> int:
    meta = d.setdefault("_meta", {}).setdefault("metodo", {})
    cambios = 0
    for key, v in precios.items():
        p = producto_de(d, key)
        hist = p["history"]
        fs = fecha.isoformat()
        fuerza = FUERZA.get(metodos.get(key, "texto"), 1)
        # la misma sesión puede venir fechada con un día de diferencia según el artículo
        existente = next((x for x in hist if abs((date.fromisoformat(x[0]) - fecha).days) <= 3), None)
        if existente:
            fs = existente[0]
        if existente:
            fuerza_ant = meta.get(key, {}).get(fs, 2)
            if existente[1] == v or fuerza < fuerza_ant:
                continue
        if not _salto_ok(hist, fecha, v) and fuerza < 3:
            avisos.append(f"{key} {fs}: {v} €/t parece un salto raro; no se guarda (revisar {url})")
            continue
        if existente:
            avisos.append(f"{key} {fs}: corregido {existente[1]} → {v}")
            existente[1] = v
        else:
            hist.append([fs, v])
        hist.sort(key=lambda x: x[0])
        meta.setdefault(key, {})[fs] = fuerza
        cambios += 1
    return cambios


VENTANA_DIAS = 730        # se guardan los dos últimos años
MAX_PUNTOS = 150          # lo que cabe en la pantalla (LONJA_MAX_HIST = 160)


def limpiar(d: dict, avisos: list) -> None:
    """quita puntos atípicos (no confirmados por tabla+texto) y recorta el histórico."""
    meta = d.setdefault("_meta", {}).setdefault("metodo", {})
    corte = (date.today() - timedelta(days=VENTANA_DIAS)).isoformat()
    for p in d["products"]:
        h = [x for x in p.get("history", []) if x[0] >= corte]
        fuera = set()
        for i, (fs, v) in enumerate(h):
            if meta.get(p.get("key"), {}).get(fs, 2) >= 3:
                continue
            f = date.fromisoformat(fs)
            vec = sorted(w for gs, w in h if gs != fs and abs((date.fromisoformat(gs) - f).days) <= 35)
            if len(vec) < 2:
                continue
            med = vec[len(vec) // 2] if len(vec) % 2 else (vec[len(vec) // 2 - 1] + vec[len(vec) // 2]) / 2
            if abs(v - med) > max(20, 0.07 * med):
                fuera.add(fs)
                avisos.append(f"{p.get('key')} {fs}: {v} €/t no encaja con las sesiones de alrededor ({med:.0f}); se quita")
        p["history"] = [x for x in h if x[0] not in fuera][-MAX_PUNTOS:]


def validar(d: dict) -> list[str]:
    errores = []
    for p in d["products"]:
        h = p.get("history", [])
        if len(h) < 2:
            errores.append(f"{p.get('name')}: menos de 2 sesiones")
        fechas = [x[0] for x in h]
        if fechas != sorted(fechas) or len(set(fechas)) != len(fechas):
            errores.append(f"{p.get('name')}: fechas desordenadas o repetidas")
        for _, v in h:
            if not isinstance(v, int) or not 50 < v < 2000:
                errores.append(f"{p.get('name')}: precio imposible {v}")
                break
    return errores


def escribir(ruta: Path, d: dict) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=ruta.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
        f.write("\n")
    with open(tmp, encoding="utf-8") as f:
        json.load(f)                         # se puede leer de vuelta
    os.replace(tmp, ruta)


# --------------------------------------------------------------------------- principal
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/lonja.json")
    ap.add_argument("--backfill", type=int, default=0, help="páginas de búsqueda extra para el histórico")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    ruta = Path(a.out)
    d = cargar(ruta)
    vistos: dict = d.setdefault("_meta", {}).setdefault("vistos", {})
    web = Web()

    # 1) lista de artículos (varias búsquedas y la portada como respaldo)
    enlaces: list[str] = []
    paginas = [BASE + q for q in BUSQUEDAS]
    paginas += [f"{BASE}/page/{n}/?s=lonja+ebro" for n in range(2, 2 + a.backfill)]
    for url in paginas:
        html = web.get(url)
        if html:
            enlaces += [e for e in enlaces_busqueda(html, BASE) if e not in enlaces]
    if not enlaces:
        html = web.get(BASE + "/")
        if html:
            enlaces = enlaces_busqueda(html, BASE)
    if not enlaces:
        log("no se pudo obtener la lista de artículos (¿web caída o cambio de diseño?). "
            "Se conservan los datos anteriores.", "warning")
        return 0

    pendientes = [e for e in enlaces if e not in vistos]
    limite = MAX_ARTICULOS if a.backfill == 0 else 10 ** 6
    pendientes = pendientes[:limite]
    log(f"{len(enlaces)} artículos encontrados, {len(pendientes)} nuevos")

    # 2) leer y fusionar
    avisos: list[str] = []
    cambios, leidos = 0, 0
    fuentes: dict = d["_meta"].setdefault("fuente", {})
    proximas: list[tuple[date, str]] = []
    leidos_ok = []
    for url in pendientes:
        html = web.get(url)
        if not html:
            continue
        r = parse_articulo(html, url)
        avisos += [f"{url}: {x}" for x in r.avisos]
        if not r.fecha or not r.precios:
            vistos[url] = None                       # no tiene cotizaciones: no volver a mirarlo
            continue
        vistos[url] = r.fecha.isoformat()
        leidos_ok.append((r.fecha, url, r))
    # se fusiona de la sesión más antigua a la más nueva
    for fecha, url, r in sorted(leidos_ok, key=lambda x: x[0]):
        leidos += 1
        c = fusionar(d, r.fecha, r.precios, r.metodo, url, avisos)
        cambios += c
        for k in r.precios:
            if fuentes.get(k, {}).get("fecha", "") <= r.fecha.isoformat():
                fuentes[k] = {"fecha": r.fecha.isoformat(), "url": url, "metodo": r.metodo[k]}
        if r.proxima:
            proximas.append((r.fecha, r.proxima))
        log(f"{r.fecha} {url.rsplit('/', 2)[-2][:60]}: {r.precios} ({c} cambios)")

    # 3) próxima sesión y estado
    ultimas = [date.fromisoformat(p["history"][-1][0]) for p in d["products"] if p.get("history")]
    ultima = max(ultimas) if ultimas else None
    nueva = None
    if proximas:
        f, txt = max(proximas)
        if ultima and f >= ultima:
            nueva = txt
    if not nueva and ultima:
        sig = ultima + timedelta(days=7)
        if sig >= date.today():
            nueva = f"{DIAS[sig.weekday()]} {sig.day}/{sig.month}"
    if nueva:
        d["next_session"] = nueva
    if ultima and (date.today() - ultima).days > 16:
        avisos.append(f"la última sesión guardada es del {ultima}: puede que la web haya cambiado")

    limpiar(d, avisos)
    for a_ in avisos:
        log(a_, "warning")

    # orden fijo de productos para la pantalla
    orden = list(FICHA)
    d["products"].sort(key=lambda p: orden.index(p["key"]) if p.get("key") in orden else 99)
    d["source"] = "Lonja del Ebro vía AgroNews (agronewscastillayleon.com)"
    d["_meta"]["actualizado"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    d["_meta"]["avisos"] = avisos[-20:]

    errores = validar(d)
    if errores:
        for e in errores:
            log(e, "error")
        log("el resultado no es válido: NO se escribe el archivo", "error")
        return 1
    if a.dry_run:
        log(f"simulación: {cambios} cambios, {leidos} artículos con precios")
        return 0
    # no reescribir (ni hacer commit) si solo cambiaría la hora de actualización
    try:
        with open(ruta, encoding="utf-8") as f:
            antes = json.load(f)
    except (OSError, ValueError):
        antes = None
    def sin_hora(x):
        x = json.loads(json.dumps(x))
        x.get("_meta", {}).pop("actualizado", None)
        return x
    if antes is not None and sin_hora(antes) == sin_hora(d):
        log("sin sesiones nuevas: el archivo no cambia")
        return 0
    escribir(ruta, d)
    log(f"guardado {ruta}: {cambios} cambios de {leidos} artículos con precios")
    return 0


if __name__ == "__main__":
    sys.exit(main())
