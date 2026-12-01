import os
import sys
import json
import random
import subprocess

from playwright.sync_api import sync_playwright

from llenar_formulario import preparar_cv, postular_vacante, carpeta_de
from registrar_excel import registrar_segun_estado, estados_excel, ARCHIVO

# Flujo de un día (lo lanza JOB_AGENT.bat del escritorio):
# buscar en LinkedIn -> evaluar -> CV + formulario + envío automático de las "aplicar" -> Excel -> abrirlo.
MAX_ENVIOS = 10  # por corrida, por prudencia
PY = sys.executable


def paso(titulo):
    print(f"\n{'=' * 70}\n{titulo}\n{'=' * 70}")


SIN_CREDITO = "credit balance is too low"  # mensaje de la API de Claude cuando se acaba el saldo


def hay_credito():
    # Llamada mínima (fracción de centavo) para no empezar una corrida que se va a caer a la mitad
    import anthropic
    from dotenv import load_dotenv
    load_dotenv()
    try:
        anthropic.Anthropic().messages.create(model="claude-haiku-5-5", max_tokens=16,
                                              messages=[{"role": "user", "content": "ok"}])
        return True
    except anthropic.BadRequestError as error:
        if SIN_CREDITO in str(error):
            return False
        raise


class Copia:
    # Todo lo que sale en la ventana también queda en logs/diario_<fecha>.txt (la ventana se pierde al cerrarla)
    def __init__(self, consola, archivo):
        self.consola, self.archivo = consola, archivo

    def write(self, texto):
        self.consola.write(texto)
        self.archivo.write(texto)
        self.archivo.flush()

    def flush(self):
        self.consola.flush()


def correr(args):
    # Corre otro script mostrando (y guardando en el log) lo que imprime, línea por línea
    proceso = subprocess.Popen([PY, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace",
                               env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"})  # en vivo, no al final
    for linea in proceso.stdout:
        print(linea, end="")
    return proceso.wait()


def limpiar_cvs(dias=30):
    # Borra las carpetas de cvs/ que nadie ha tocado en más de un mes (decisión de Diego). La fecha es la del
    # archivo más nuevo de adentro: la de la carpeta en Windows no cambia cuando se edita un archivo.
    import time
    import shutil
    limite = time.time() - dias * 86400
    borradas = []
    for nombre in (os.listdir("cvs") if os.path.isdir("cvs") else []):
        carpeta = os.path.join("cvs", nombre)
        if not os.path.isdir(carpeta):
            continue
        fechas = [os.path.getmtime(os.path.join(raiz, f)) for raiz, _, archivos in os.walk(carpeta) for f in archivos]
        if max(fechas, default=os.path.getmtime(carpeta)) < limite:
            shutil.rmtree(carpeta)
            borradas.append(nombre)
    if borradas:
        print(f"Borré {len(borradas)} carpetas de cvs/ con más de {dias} días sin cambios: {', '.join(borradas)}")


def guardar(evaluaciones):
    # Sin los datos de paso ("_carpeta", "_archivos")
    limpio = {k: {c: v for c, v in e.items() if not c.startswith("_")} for k, e in evaluaciones.items()}
    with open("evaluaciones.json", "w", encoding="utf-8") as f:
        json.dump(limpio, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    from datetime import datetime
    os.makedirs("logs", exist_ok=True)
    log = open(f"logs/diario_{datetime.now():%Y-%m-%d_%H%M}.txt", "w", encoding="utf-8")
    sys.stdout, sys.stderr = Copia(sys.stdout, log), Copia(sys.stderr, log)
    if not hay_credito():
        print("!! Se acabó el crédito de la API de Claude: recárgalo en https://console.anthropic.com "
              "(Settings > Billing) y vuelve a correr. No hice nada en esta corrida.")
        sys.exit(1)
    limpiar_cvs()

    if "--sin-buscar" not in sys.argv:  # --sin-buscar: solo postular lo que ya está evaluado
        paso("1. Buscando ofertas en LinkedIn")
        if correr(["buscar_linkedin.py"]) != 0:
            print("!! La búsqueda en LinkedIn falló (¿sesión vencida? corre abrir_navegador.py). Sigo con lo que ya hay.")

        paso("2. Evaluando las ofertas nuevas con Claude")
        if os.path.exists("resultado_linkedin.json"):
            correr(["evaluar.py", "resultado_linkedin.json"])

    evaluaciones = {}
    if os.path.exists("evaluaciones.json"):  # la primera corrida puede no tener ninguna
        with open("evaluaciones.json", encoding="utf-8") as f:
            evaluaciones = json.load(f)
    with open("respuestas.json", encoding="utf-8") as f:
        respuestas = json.load(f)

    # Links que no son del portal de la empresa (Indeed tiene CAPTCHA de Cloudflare): buscar la misma oferta
    # en Ashby / Greenhouse / Lever. También reintenta las alertas que quedaron por un link así.
    from buscar_ats import link_ats
    from clasificar_links import mejor_link
    por_linkedin = []
    for k, e in evaluaciones.items():
        if e["decision"] != "aplicar" or e["estado"] not in ("evaluada", "aplicar_manual_diego"):
            continue
        if not e.get("link") and e["vacante"].get("apply_options"):
            # Ofertas de Google Jobs: el mejor link de sus opciones (portal de la empresa o portal de empleo real;
            # LinkedIn y republicadores no sirven para postular)
            prioridad, tipo, link = mejor_link(e["vacante"])
            if prioridad <= 2:
                e["link"], e["link_tipo"] = link, tipo
        if e.get("link_tipo") == "portal de la empresa" or e.get("link_tipo", "").startswith("Easy Apply"):
            continue
        link, detalle = link_ats(e["empresa"], e["cargo"], e.get("ubicacion") or "")
        if link:
            print(f"Portal propio encontrado para {e['cargo']} — {e['empresa']}: {detalle}")
            e["link_original"], e["link"], e["link_tipo"], e["estado"] = e.get("link"), link, "portal de la empresa", "evaluada"
        elif not e.get("link"):
            # Si Google Jobs solo trae el link de LinkedIn: con la sesión de Diego se lee el link externo real
            # (o si es Easy Apply), sin dar clic, como en buscar_linkedin
            ops = [o["link"] for o in e["vacante"].get("apply_options", []) if "linkedin.com/jobs/view" in o.get("link", "")]
            if ops:
                por_linkedin.append((e, ops[0]))
    if por_linkedin:
        from buscar_linkedin import JS_OFERTA, link_real, pausa
        with sync_playwright() as p:
            contexto = p.chromium.launch_persistent_context("perfil_navegador", headless=False,
                                                            viewport={"width": 1280, "height": 900})
            pagina = contexto.pages[0] if contexto.pages else contexto.new_page()
            for e, url in por_linkedin:
                pagina.goto(url.split("?")[0], wait_until="domcontentloaded")
                pausa(pagina)
                o = pagina.evaluate(JS_OFERTA)
                if o["easy_apply"]:
                    e["link"], e["link_tipo"], e["estado"] = url, "Easy Apply (aplica Diego)", "easy_apply_diego"
                elif o["link_externo"]:
                    e["link"], e["link_tipo"] = link_real(o["link_externo"]), "externo (vía LinkedIn)"
                print(f"LinkedIn de {e['empresa']}: {e.get('link_tipo') or 'sin link'}")
            contexto.close()

    # Antes de postular: la descripción COMPLETA desde el portal de la empresa (Google Jobs a veces la recorta).
    # Si es más larga que la guardada, se vuelve a evaluar con ella (y el CV se hace con ella)
    from buscar_ats import descripcion_portal
    from evaluar import evaluar
    for k, e in evaluaciones.items():
        if e["decision"] != "aplicar" or e["estado"] != "evaluada" or not e.get("link"):
            continue
        completa = descripcion_portal(e["link"])
        if completa and len(completa) > 1.2 * len(e["vacante"].get("description") or ""):
            e["vacante"]["description"] = completa
            antes = f"{e['puntaje_encaje']}/10"
            nueva, _ = evaluar(e["vacante"])
            e.update(nueva.model_dump())
            print(f"Descripción completa de {e['empresa']}: {antes} -> {e['puntaje_encaje']}/10 {e['decision']}")
            carpeta = carpeta_de(k)  # el CV hecho con la descripción recortada ya no sirve: se rehace
            for viejo in (os.listdir(carpeta) if os.path.isdir(carpeta) else []):
                if viejo == "contenido.json" or (viejo.startswith("CV_") and viejo.endswith(".pdf")):
                    os.remove(os.path.join(carpeta, viejo))

    pendientes = [(k, e) for k, e in evaluaciones.items() if e["decision"] == "aplicar" and e["estado"] == "evaluada"]
    sin_link = [(k, e) for k, e in pendientes if not e.get("link")]
    for k, e in sin_link:  # sin link de postulación: Diego busca dónde aplicar
        e["estado"], e["problemas"] = "aplicar_manual_diego", ["No encontré el link para postular"]
    a_postular = [(k, e) for k, e in pendientes if e.get("link")][:MAX_ENVIOS]

    paso(f"3. Postulando a {len(a_postular)} ofertas")
    sin_credito = False  # si se acaba el saldo de Claude, se para: lo pendiente queda "evaluada" para la próxima
    for k, e in a_postular:  # primero los CV (usan su propio navegador oculto)
        print(f"CV para {e['cargo']} — {e['empresa']}")
        try:
            e["_carpeta"], e["_archivos"] = preparar_cv(k, e)
        except Exception as error:
            if SIN_CREDITO in str(error):
                sin_credito = True
                break
            e["estado"], e["problemas"] = "aplicar_manual_diego", [f"No pude generar el CV: {str(error)[:150]}"]
    # Easy Apply: Diego aplica en LinkedIn, pero con un CV hecho para esa oferta (el Excel lo enlaza).
    # Solo las que siguen pendientes en el Excel (si ya aplicó o la marcó Rechazada, no se gasta)
    en_excel = estados_excel()
    for k, e in evaluaciones.items():
        if sin_credito:
            break
        if e["estado"] == "easy_apply_diego" and not e.get("cv") and en_excel.get(k, "Pendiente: Easy Apply") == "Pendiente: Easy Apply":
            print(f"CV (Easy Apply) para {e['cargo']} — {e['empresa']}")
            try:
                e["cv"] = preparar_cv(k, e)[1]["CV"]
            except Exception as error:
                if SIN_CREDITO in str(error):
                    sin_credito = True
                    break
                print(f"  !! No pude generar el CV: {str(error)[:150]}")
    guardar(evaluaciones)

    if any("_carpeta" in e for _, e in a_postular):
        with sync_playwright() as p:
            contexto = p.chromium.launch_persistent_context("perfil_navegador", headless=False,
                                                            viewport={"width": 1280, "height": 900})
            for k, e in a_postular:
                if "_carpeta" not in e:
                    continue
                print(f"\n----- {e['cargo']} — {e['empresa']} ({e['puntaje_encaje']}/10) -----")
                try:
                    postular_vacante(contexto, k, e, respuestas, e.pop("_carpeta"), e.pop("_archivos"), modo="auto")
                except (Exception, SystemExit) as error:
                    e["estado"], e["problemas"] = "aplicar_manual_diego", [f"Falló el llenado: {str(error)[:150]}"]
                    print(f"!! Falló el llenado: {str(error)[:150]}")  # antes no salía en la ventana ni en el log
                if any(SIN_CREDITO in p for p in e.get("problemas", [])):
                    # No es un problema del formulario: queda pendiente para la próxima corrida, y se para aquí
                    e["estado"] = "evaluada"
                    e.pop("problemas", None), e.pop("hoja", None)
                    sin_credito = True
                    guardar(evaluaciones)
                    break
                guardar(evaluaciones)  # después de cada una: si algo se cae, no se pierde lo hecho
                contexto.pages[0].wait_for_timeout(random.uniform(5, 12) * 1000)  # ritmo humano entre postulaciones
            contexto.close()

    paso("4. Registrando en el Excel")
    try:
        nuevas = [e["empresa"] for k, e in evaluaciones.items() if registrar_segun_estado(k, e)]
        print(f"Filas nuevas o actualizadas: {len(nuevas)}")
    except SystemExit as aviso:
        print(f"!! {aviso}")
    guardar(evaluaciones)

    paso("Resumen")
    hoy = [e for e in evaluaciones.values() if e.get("fecha_aplicacion") == __import__("datetime").date.today().isoformat()]
    print(f"Enviadas hoy: {len(hoy)}")
    for e in hoy:
        print(f"   ✔ {e['cargo']} — {e['empresa']}")
    for titulo, estado in [("Easy Apply (aplica tú en LinkedIn)", "easy_apply_diego"),
                           ("Alertas (aplica tú con la hoja de respuestas)", "aplicar_manual_diego")]:
        lista = [e for e in evaluaciones.values() if e["estado"] == estado]
        print(f"{titulo}: {len(lista)}")
        for e in lista:
            print(f"   - {e['cargo']} — {e['empresa']}: {e.get('link', '')}")
    revisar = [e for e in evaluaciones.values() if e["decision"] == "revisar" and e["estado"] == "evaluada"]
    print(f"Para que decidas tú ('revisar'): {len(revisar)}")
    for e in revisar:
        print(f"   ? {e['puntaje_encaje']}/10 {e['cargo']} — {e['empresa']}: {e['razon'][:120]}")
    if sin_credito:
        print("\n!! Se acabó el crédito de la API de Claude a mitad de la corrida: recárgalo en "
              "https://console.anthropic.com (Settings > Billing). Lo que faltaba se intenta en la próxima corrida.")

    if os.path.exists(ARCHIVO):
        os.startfile(os.path.abspath(ARCHIVO))  # abre el Excel
