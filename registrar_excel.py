import os
import json
from urllib.parse import urlparse

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

ARCHIVO = "aplicaciones.xlsx"
COLUMNAS = [  # (título, ancho)
    ("Fecha aplicación", 15), ("Empresa", 22), ("Cargo", 34), ("Ubicación", 20), ("Portal", 24),
    ("Link", 14), ("Puntaje", 9), ("Salario publicado", 22), ("Estado", 16), ("Próximo paso", 26),
    ("Notas", 40), ("Clave", 10),
]
ESTADOS = ("Aplicada,Pendiente: Easy Apply,Pendiente: aplicar a mano,En proceso,Entrevista,Prueba técnica,"
           "Oferta,Rechazada,Sin respuesta")
# Estado del agente (evaluaciones.json) -> Estado en el Excel
SEGUN_ESTADO = {"aplicada": "Aplicada", "easy_apply_diego": "Pendiente: Easy Apply",
                "aplicar_manual_diego": "Pendiente: aplicar a mano"}


def crear_libro():
    libro = Workbook()
    hoja = libro.active
    hoja.title = "Aplicaciones"
    hoja.append([c[0] for c in COLUMNAS])
    for i, (_, ancho) in enumerate(COLUMNAS, 1):
        celda = hoja.cell(row=1, column=i)
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="1B2A41")
        hoja.column_dimensions[celda.column_letter].width = ancho
    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = f"A1:{hoja.cell(row=1, column=len(COLUMNAS)).column_letter}1"
    estados = DataValidation(type="list", formula1=f'"{ESTADOS}"', allow_blank=True)
    hoja.add_data_validation(estados)
    estados.add("I2:I1000")
    return libro


def actualizar_validacion(hoja):
    # Libros creados antes no tienen los estados "Pendiente: ...": se rehace la lista desplegable
    hoja.data_validations.dataValidation = []
    estados = DataValidation(type="list", formula1=f'"{ESTADOS}"', allow_blank=True)
    hoja.add_data_validation(estados)
    estados.add("I2:I1000")


def registrar(clave, ev, estado="Aplicada", notas=""):
    # Agrega la vacante al Excel si no está. No toca las filas existentes (Diego las edita a mano),
    # salvo una que el agente dejó "Pendiente" y luego se envió: esa pasa a "Aplicada".
    libro = load_workbook(ARCHIVO) if os.path.exists(ARCHIVO) else crear_libro()
    hoja = libro["Aplicaciones"]
    actualizar_validacion(hoja)
    for fila in hoja.iter_rows(min_row=2):
        if fila[11].value == clave:
            # Las filas "Pendiente" las pone el agente: se actualizan (pasan a Aplicada o cambian de nota);
            # las demás son de Diego y no se tocan
            if str(fila[8].value or "").startswith("Pendiente") and (fila[8].value, fila[10].value) != (estado, notas):
                fila[0].value = ev.get("fecha_aplicacion") or ev.get("fecha")
                fila[8].value, fila[10].value = estado, notas
                enlazar_hoja(fila[10], ev)
                guardar(libro)
                return True
            return False

    link = ev.get("link") or ""
    hoja.append([
        ev.get("fecha_aplicacion") or ev.get("fecha"), ev["empresa"], ev["cargo"], ev.get("ubicacion"),
        urlparse(link).netloc.replace("www.", ""), "Abrir" if link else "", ev.get("puntaje_encaje"),
        ev.get("salario_mensual_cop"), estado, "", notas, clave,
    ])
    fila = hoja.max_row
    if link:
        hoja.cell(row=fila, column=6).hyperlink = link
        hoja.cell(row=fila, column=6).style = "Hyperlink"
    enlazar_hoja(hoja.cell(row=fila, column=11), ev)
    guardar(libro)
    return True


def enlazar_hoja(celda, ev):
    # Pendientes a mano: la celda de Notas abre la hoja de respuestas (con la ruta del CV adentro);
    # Easy Apply: abre el CV hecho para esa oferta
    destino = ev.get("hoja") if ev.get("estado") == "aplicar_manual_diego" else \
              ev.get("cv") if ev.get("estado") == "easy_apply_diego" else None
    if destino:
        celda.hyperlink = os.path.abspath(destino)
        celda.style = "Hyperlink"


def estados_excel():
    # Clave -> estado que tiene la fila en el Excel (Diego cambia a mano las "Pendiente" que ya hizo o descartó)
    if not os.path.exists(ARCHIVO):
        return {}
    hoja = load_workbook(ARCHIVO, read_only=True)["Aplicaciones"]
    return {f[11]: f[8] for f in hoja.iter_rows(min_row=2, values_only=True) if f[11]}


def guardar(libro):
    try:
        libro.save(ARCHIVO)
    except PermissionError:
        raise SystemExit(f"No pude guardar {ARCHIVO}: ciérralo en Excel y vuelve a correr registrar_excel.py")


def registrar_segun_estado(clave, ev):
    # Aplicadas, Easy Apply y alertas van al Excel; el resto (evaluada, descartada...) no
    if ev["estado"] not in SEGUN_ESTADO:
        return False
    notas = ""
    if ev["estado"] == "aplicar_manual_diego":
        notas = f"Clic aquí: hoja de respuestas + CV. Faltó: {'; '.join(ev.get('problemas', []))}"[:500]
    elif ev["estado"] == "easy_apply_diego":
        notas = ("Clic aquí: tu CV para esta oferta. Easy Apply en LinkedIn: aplica tú desde el link" if ev.get("cv")
                 else "Easy Apply en LinkedIn: aplica tú desde el link")
    return registrar(clave, ev, SEGUN_ESTADO[ev["estado"]], notas)


if __name__ == "__main__":
    # Sincroniza: pasa al Excel las aplicadas, las de Easy Apply y las alertas que aún no estén
    with open("evaluaciones.json", encoding="utf-8") as f:
        evaluaciones = json.load(f)
    nuevas = [e["empresa"] for k, e in evaluaciones.items() if registrar_segun_estado(k, e)]
    print(f"Agregadas al Excel: {nuevas or 'ninguna nueva'} -> {ARCHIVO}")
