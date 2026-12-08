# panel7-lonja

Precios semanales de la **Lonja del Ebro (Zaragoza)** para la pantalla de 7" (ESP32-S3) y su simulador.

Productos: trigo blando pienso, cebada >64 kg/hl, maíz nacional, trigo duro tipo 1, girasol alto oleico y colza (€/t).

## Cómo funciona

1. Una tarea programada de GitHub Actions se ejecuta todos los días a las 18:17 UTC.
2. Busca en AgroNews (agronewscastillayleon.com) los artículos de las sesiones de la Lonja del Ebro.
   La web oficial de la lonja no responde.
3. `scraper/parse.py` saca la fecha de la sesión y los precios.
4. `scraper/run.py` valida los precios, los añade a `data/lonja.json` y solo hace commit si algo cambió.
5. La pantalla descarga `data/lonja.json` desde
   `https://raw.githubusercontent.com/FranciscoGonCue/panel7-lonja/main/data/lonja.json` cada 15 minutos.

## Cómo se evita que se rompa

- **Dos lectores a la vez.** Uno lee las tablas buscando columnas por su nombre ("actual", "precio") y no por su posición. El otro lee el texto con patrones flexibles, sin depender de acentos ni mayúsculas. Si la tabla y el texto coinciden, el dato se da por confirmado.
- **Se ignoran las secciones de ecológico**, el girasol linoleico, la cebada 60/64 y los tipos 2–4 del trigo duro, además de frases como "se acerca a la barrera de los 580".
- **Validación de precios:**
  - Cada producto tiene un rango de precios posible.
  - Se rechaza un salto de más de 25 €/t o del 8 % respecto a la sesión anterior, salvo que la tabla y el texto lo confirmen.
  - Se quitan los puntos que no encajan con las sesiones de alrededor.
- **El histórico nunca se borra.** Solo se añade o se corrige. Si un artículo trae la sesión con un día de diferencia, se toma como la misma sesión.
- **Si no consigue datos** (web caída o diseño nuevo), no toca el archivo y deja un aviso en Actions. La pantalla sigue con los últimos datos buenos.
- **El archivo se valida antes de guardarse**, y se escribe de forma atómica.
- **Es educado con la web:**
  - Se identifica con su propio nombre.
  - Respeta `robots.txt`.
  - Espera 2 s entre peticiones.
  - No vuelve a pedir los artículos que ya leyó.

## Uso local

```
pip install -r requirements.txt
python -m pytest -q tests            # pruebas con artículos reales guardados
python -m scraper.run                # actualiza data/lonja.json
python -m scraper.run --backfill 4   # reconstruye histórico (4 páginas de búsqueda más)
python -m scraper.run --dry-run      # simula sin escribir
```

## Si un día deja de entender los artículos

En Actions aparecerán avisos como "la última sesión guardada es del …" o "no se pudo obtener la lista".
Para arreglarlo:

1. Guarda el artículo nuevo en `tests/fixtures/`.
2. Añade su resultado esperado en `tests/test_parse.py`.
3. Ajusta los patrones de `scraper/parse.py` hasta que pasen todas las pruebas.

## Futuros

Los futuros de Euronext París (`futures` en el JSON) no se descargan automáticamente.
Se conservan los que haya en el archivo.
