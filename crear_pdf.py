import os
import re
import sys
import json
import unicodedata
from html import escape as e

from playwright.sync_api import sync_playwright

# Datos de contacto (salen de la base, no los decide Claude)
NOMBRE = "Diego Alejandro Londoño Bonilla"
from privado import CONTACTO
LINKEDIN = "https://www.linkedin.com/in/diego-londoño-99a052206/"

TITULOS = {
    "es": {"resumen": "Perfil profesional", "habilidades": "Habilidades técnicas",
           "experiencia": "Experiencia profesional", "proyectos": "Proyectos",
           "educacion": "Educación", "investigacion": "Investigación", "idiomas": "Idiomas"},
    "en": {"resumen": "Professional summary", "habilidades": "Technical skills",
           "experiencia": "Professional experience", "proyectos": "Projects",
           "educacion": "Education", "investigacion": "Research", "idiomas": "Languages"},
}

ESTILO = """
:root { --tinta: #1b2a41; --acento: #2b5797; --gris: #5f6b7a; --linea: #c7d0dc; }
body { font-family: Calibri, Carlito, "Segoe UI", Arial, sans-serif; font-size: 10pt; color: #222;
       line-height: 1.32; margin: 0;
       font-variant-ligatures: none; font-feature-settings: "liga" 0; }  /* sin ligaduras: el ATS debe leer "fi", no "ﬁ" */
p { margin: 0; }
a { color: var(--acento); text-decoration: none; }

header { border-bottom: 1.2pt solid var(--tinta); padding-bottom: 7pt; }
h1 { color: var(--tinta); font-size: 25pt; font-weight: 700; letter-spacing: 0.3pt; margin: 0; line-height: 1.1; }
.titular { color: var(--acento); font-size: 11.5pt; font-weight: 600; margin: 3pt 0 4pt; }
.contacto { color: var(--gris); font-size: 9.3pt; }
.sep { color: var(--acento); padding: 0 5pt; }

h2 { display: flex; align-items: center; gap: 8pt; color: var(--tinta); font-size: 10pt; font-weight: 700;
     text-transform: uppercase; letter-spacing: 0.6pt; margin: 12pt 0 5pt; break-after: avoid; }
/* letter-spacing alto hace que el ATS lea "P E R F I L"; 0.6pt es el máximo seguro probado */
h2::after { content: ""; flex: 1; border-bottom: 0.8pt solid var(--linea); }

.skills { display: grid; grid-template-columns: 1.8in 1fr; row-gap: 2.5pt; column-gap: 10pt; }
.skills .cat { color: var(--tinta); font-weight: 700; }

.fila { display: flex; justify-content: space-between; align-items: baseline; margin-top: 7pt; }
.cargo { font-weight: 700; font-size: 10.6pt; color: #111; }
.donde { color: var(--acento); font-weight: 600; }
.fecha { color: var(--gris); font-size: 9.3pt; white-space: nowrap; padding-left: 10pt; }
.contexto { color: var(--gris); font-style: italic; font-size: 9.3pt; }
.detalle { color: #444; font-size: 9.5pt; }
.tec { color: var(--gris); font-size: 9.3pt; margin-top: 1pt; }
ul { margin: 2.5pt 0 0; padding-left: 13pt; }
li { margin-bottom: 2pt; padding-left: 2pt; }
li::marker { color: var(--acento); font-size: 8pt; }
.bloque, .cabeza { break-inside: avoid; }
.cabeza { break-after: avoid; }
"""


def cabecera(titulo, donde, fechas):
    return (f"<div class='fila'><span><span class='cargo'>{e(titulo)}</span><span class='sep'>|</span>"
            f"<span class='donde'>{e(donde)}</span></span><span class='fecha'>{e(fechas)}</span></div>")


def html_cv(cv):
    t = TITULOS[cv["idioma"]]
    sep = "<span class='sep'>•</span>"
    linkedin = LINKEDIN.replace("https://www.", "").rstrip("/")
    contacto = sep.join([e(c) for c in CONTACTO] + [f"<a href='{e(LINKEDIN)}'>{e(linkedin)}</a>"])

    partes = [
        f"<header><h1>{e(NOMBRE)}</h1><p class='titular'>{e(cv['titular'])}</p>"
        f"<p class='contacto'>{contacto}</p></header>",
        f"<h2>{t['resumen']}</h2><p>{e(cv['resumen'])}</p>",
        f"<h2>{t['habilidades']}</h2><div class='skills'>",
    ]
    for h in cv["habilidades"]:
        partes.append(f"<span class='cat'>{e(h['categoria'])}</span><span>{e(' · '.join(h['items']))}</span>")
    partes.append("</div>")

    partes.append(f"<h2>{t['experiencia']}</h2>")
    for x in cv["experiencia"]:
        # El título va pegado al primer bullet; el resto puede pasar a la página siguiente
        primero, *resto = x["bullets"]
        resto = "".join(f"<li>{e(b)}</li>" for b in resto)
        partes.append(
            f"<div class='cabeza'>{cabecera(x['cargo'], x['empresa'], x['fechas'])}"
            f"<p class='contexto'>{e(x['contexto'])}</p><ul><li>{e(primero)}</li></ul></div>"
            f"<ul style='margin-top:0'>{resto}</ul>"
        )

    if cv.get("proyectos"):
        partes.append(f"<h2>{t['proyectos']}</h2>")
        for p in cv["proyectos"]:
            partes.append(
                f"<div class='bloque'><div class='fila'><span class='cargo'>{e(p['nombre'])}</span>"
                f"<span class='fecha'>{e(p['fechas'])}</span></div>"
                f"<p>{e(p['descripcion'])}</p><p class='tec'>{e(' · '.join(p['tecnologias']))}</p></div>"
            )

    for seccion in ["educacion", "investigacion"]:
        if not cv[seccion]:
            continue
        partes.append(f"<h2>{t[seccion]}</h2>")
        for s in cv[seccion]:
            partes.append(f"<div class='bloque'>{cabecera(s['titulo'], s['institucion'], s['fechas'])}"
                          f"<p class='detalle'>{e(s['detalle'])}</p></div>")

    partes.append(f"<h2>{t['idiomas']}</h2><p>{e(' · '.join(cv['idiomas']))}</p>")
    return (f"<!doctype html><html lang='{cv['idioma']}'><head><meta charset='utf-8'>"
            f"<title>CV {e(NOMBRE)}</title><style>{ESTILO}</style></head><body>{''.join(partes)}</body></html>")


def nombre_pdf(cv):
    # Lo que ve la empresa: CV_Diego_Londono_Data_Scientist.pdf (sin tildes ni nombre de la empresa)
    cargo = unicodedata.normalize("NFKD", cv["cargo_objetivo"]).encode("ascii", "ignore").decode()
    cargo = re.sub(r"[^A-Za-z0-9]+", "_", cargo).strip("_")
    return f"CV_Diego_Londono_{cargo}.pdf"


def crear_pdf(carpeta):
    with open(f"{carpeta}/contenido.json", encoding="utf-8") as f:
        cv = json.load(f)
    ruta_pdf = os.path.join(carpeta, nombre_pdf(cv))
    with sync_playwright() as p:
        navegador = p.chromium.launch()
        pagina = navegador.new_page()
        pagina.set_content(html_cv(cv))
        pagina.pdf(path=ruta_pdf, format="Letter", print_background=True,
                   margin={"top": "0.55in", "bottom": "0.55in", "left": "0.65in", "right": "0.65in"})
        navegador.close()
    return ruta_pdf


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Uso: python crear_pdf.py cvs/<carpeta de la vacante>")
    from pypdf import PdfReader

    ruta = crear_pdf(sys.argv[1].rstrip("/\\"))
    paginas = len(PdfReader(ruta).pages)
    print(f"PDF creado: {ruta} ({paginas} páginas)")
    if paginas > 2:
        print("OJO: pasa de 2 páginas, hay que recortar el contenido")
