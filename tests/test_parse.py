"""
Pruebas con artículos reales guardados. Si AgroNews cambia el formato y el
lector deja de entenderlo, estas pruebas siguen pasando (son copias fijas),
pero la ejecución semanal avisará; entonces se guarda el artículo nuevo aquí
como fixture, se ajusta parse.py y se añade su resultado esperado abajo.
"""
from pathlib import Path
import sys
from datetime import date

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scraper.parse import _num, enlaces_busqueda, norm, parse_articulo  # noqa: E402
from scraper.run import fusionar, validar  # noqa: E402

FX = Path(__file__).parent / "fixtures"

ESPERADO = {
    "lonja-ebro-precios-semana-49-2026.html":
        (date(2026, 11, 30), dict(trigo_pienso=261, cebada=243, maiz=254, trigo_duro=299, girasol=570, colza=519)),
    "lonja-ebro-16-noviembre-2026-precios.html":
        (date(2026, 11, 16), dict(trigo_pienso=255, cebada=238, maiz=252, trigo_duro=299, girasol=570, colza=519)),
    "lonja-ebro-3-noviembre-2026-precios-cereales-porcino-ovino.html":
        (date(2026, 11, 3), dict(trigo_pienso=257, cebada=240, maiz=256, trigo_duro=299, girasol=575, colza=519)),
    "lonja-ebro-19-octubre-2026-precios-cebada-trigo-girasol-porcino.html":
        (date(2026, 10, 19), dict(trigo_pienso=260, cebada=242, maiz=260, trigo_duro=299, girasol=575, colza=514)),
    "lonja-ebro-31-agosto-2026-maiz-trigo-cebada.html":
        (date(2026, 8, 31), dict(trigo_pienso=248, cebada=227, maiz=258, trigo_duro=287, girasol=577, colza=478)),
    "lonja-ebro-precios-trigo-cebada-vacuno-porcino-20-julio-2026.html":
        (date(2026, 7, 20), dict(trigo_pienso=234, cebada=212, maiz=239, trigo_duro=281, girasol=573, colza=465)),
}


@pytest.mark.parametrize("fichero", sorted(ESPERADO))
def test_articulos_reales(fichero):
    fecha, precios = ESPERADO[fichero]
    r = parse_articulo((FX / fichero).read_text(encoding="utf-8"), "https://x/" + fichero)
    assert r.fecha == fecha
    assert r.precios == precios


def test_ecologico_no_contamina():
    html = """<article><h2>Cereales ecológicos</h2><table><tr><th>Producto ecológico</th><th>Precio €/t</th></tr>
    <tr><td>Trigo pienso</td><td>273</td></tr></table>
    <p>Lonja del Ebro, sesión del 30 de noviembre de 2026. El trigo pienso cotiza a 261 €/t.</p></article>"""
    r = parse_articulo(html)
    assert r.precios == {"trigo_pienso": 261}


def test_formato_desconocido_no_inventa():
    r = parse_articulo("<article><p>Lonja del Ebro: hoy no hubo sesión.</p></article>")
    assert r.precios == {}


def test_tabla_con_columnas_cambiadas():
    html = """<article><p>Lonja del Ebro, sesión del 7 de diciembre de 2026</p><table>
    <tr><td>Diferencia</td><td>Producto</td></tr></table>
    <table><tr><th>Producto</th><th>Hoy €/t</th><th>Semana pasada</th></tr>
    <tr><td>Maíz nacional</td><td>256</td><td>254</td></tr>
    <tr><td>Colza grano</td><td>1.000,00</td><td>-</td></tr></table></article>"""
    r = parse_articulo(html)
    assert r.precios["maiz"] == 256
    assert "colza" not in r.precios or r.precios["colza"] <= 1000


def test_numeros():
    assert _num("243") == 243 and _num("1.050,5 €") == 1050.5 and _num("Sin existencias") is None
    assert _num("240-250") == 245 and norm("Maíz  Nacional") == "maiz nacional"


def test_busqueda():
    enl = enlaces_busqueda((FX / "search_lonja_ebro.html").read_text(encoding="utf-8"),
                           "https://www.agronewscastillayleon.com")
    assert any("semana-49-2026" in e for e in enl)
    assert not any("/feed" in e or "?s=" in e for e in enl)


def test_fusion_rechaza_saltos_y_no_borra():
    d = {"products": []}
    av = []
    fusionar(d, date(2026, 11, 23), {"maiz": 253}, {"maiz": "texto"}, "u", av)
    fusionar(d, date(2026, 11, 30), {"maiz": 254}, {"maiz": "texto"}, "u", av)
    fusionar(d, date(2026, 12, 7), {"maiz": 354}, {"maiz": "texto"}, "u", av)   # salto absurdo
    h = d["products"][0]["history"]
    assert h == [["2026-11-23", 253], ["2026-11-30", 254]] and av
    assert validar(d) == []
