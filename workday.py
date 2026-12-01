import re
import sys
import time
from urllib.parse import urlparse

import keyring
from pydantic import BaseModel
from playwright.sync_api import sync_playwright

from cuentas import SERVICIO, EMAIL, contrasena, crear_contrasena
from llenar_formulario import plano, CONFIDENCIALES
from privado import CLIENTES_TEXTO

# Adaptador de Workday. Workday usa atributos fijos data-automation-id: se buscan por ahí.
# Reglas: nunca da clic en Submit (paso Review); CAPTCHA o algo raro -> parar y avisar.


def auto(pagina, auto_id):
    return pagina.locator(f"[data-automation-id='{auto_id}']").first


def clic(pagina, auto_id):
    # Workday tapa sus botones con un div transparente ("click_filter"): clic por coordenadas
    auto(pagina, auto_id).click(force=True)


def paso_actual(pagina):
    p = pagina.locator("[data-automation-id=progressBarActiveStep]")
    return p.first.inner_text().split("\n")[-1].strip() if p.count() else ""


ERROR_WORKDAY = re.compile(r"Something went wrong|Se ha producido un error")  # inglés y español (BBVA)


def esperar_paso(pagina):
    # Cada paso carga sus campos por partes, después de la barra de progreso: se espera el botón
    # "Save and Continue" y luego a que el número de campos deje de cambiar (~2 s quieto)
    # Al retomar un borrador Workday a veces muestra "Something went wrong... refresh" (incluso después
    # de que la página parecía cargada): se revisa al final y, si salió, se recarga y se espera de nuevo
    for intento in range(3):
        for _ in range(60):
            if pagina.get_by_text(ERROR_WORKDAY).count():
                break
            if auto(pagina, "pageFooterNextButton").count() and auto(pagina, "pageFooterNextButton").is_visible():
                break
            pagina.wait_for_timeout(500)
        anterior, quieto = -1, 0
        for _ in range(40):
            pagina.wait_for_timeout(700)
            n = pagina.locator("[data-automation-id^='formField-']").count()
            quieto = quieto + 1 if n == anterior else 0
            anterior = n
            if quieto >= 3 and n > 0:
                break
        pagina.wait_for_timeout(800)
        if not pagina.get_by_text(ERROR_WORKDAY).count():
            return
        print("  (Workday mostró 'Something went wrong': recargo la página)")
        pagina.reload(wait_until="networkidle")
    raise RuntimeError("Workday sigue mostrando 'Something went wrong' después de recargar 3 veces")


def hay_captcha(pagina):
    return any(re.search(r"captcha|recaptcha|hcaptcha|arkoselabs", f.url, re.I) for f in pagina.frames[1:])


def esperar_resultado(pagina, segundos=20):
    # Tras crear cuenta / iniciar sesión: ¿entró, hubo error, CAPTCHA o pide verificar el correo?
    for _ in range(segundos * 2):
        pagina.wait_for_timeout(500)
        if hay_captcha(pagina):
            return "captcha"
        paso = paso_actual(pagina)
        if paso and not PASO_CUENTA.search(paso):
            return "dentro"
        errores = [e.strip() for e in pagina.locator("[data-automation-id=errorMessage], [role=alert]").all_inner_texts() if e.strip()]
        if errores:
            # Workday también muestra los avisos de éxito como alerta ("Password has been reset")
            exito = re.search(r"has been reset|successfully|exitosamente", " ".join(errores), re.I)
            return ("ok: " if exito else "error: ") + " / ".join(errores)
        if re.search(r"verify your (email|account)|verification email|check your email|verifica tu correo",
                     pagina.locator("body").inner_text(), re.I):
            return "verificar correo"
    return "sin respuesta"


PASO_CUENTA = re.compile(r"sign in|create account|crear cuenta|conectar|iniciar sesi", re.I)  # inglés y español (BBVA)


def mostrar_formulario_correo(pagina):
    # Algunos Workday (BBVA) primero preguntan cómo entrar: "Conexión con Google" / "Conexión con correo electrónico"
    if auto(pagina, "email").count() and auto(pagina, "email").is_visible():
        return
    boton = pagina.locator("button, [role=button], a").filter(
        has_text=re.compile(r"correo electr[oó]nico|with email|using email|email address", re.I))
    if boton.count():
        boton.first.click(force=True)
        pagina.wait_for_timeout(2000)


def iniciar_sesion(pagina, clave):
    mostrar_formulario_correo(pagina)
    if auto(pagina, "signInLink").count() and auto(pagina, "signInLink").is_visible():
        clic(pagina, "signInLink")
        pagina.wait_for_timeout(1500)
    auto(pagina, "email").fill(EMAIL)
    auto(pagina, "password").fill(clave)
    clic(pagina, "signInSubmitButton")
    return esperar_resultado(pagina)


def entrar(pagina, tenant):
    # Crea la cuenta de Diego en esta empresa, o inicia sesión si ya existe
    portal = f"workday:{tenant}"
    clave = contrasena(portal)
    if not clave:
        clave = crear_contrasena(portal)  # se guarda ANTES de usarla, para no perderla
        print(f"Creando cuenta en Workday de {tenant} con {EMAIL}...")
        mostrar_formulario_correo(pagina)
        if not auto(pagina, "verifyPassword").count() and auto(pagina, "createAccountLink").count():
            clic(pagina, "createAccountLink")  # se abrió "iniciar sesión": pasar a "crear cuenta"
            pagina.wait_for_timeout(1500)
        auto(pagina, "email").fill(EMAIL)
        auto(pagina, "password").fill(clave)
        auto(pagina, "verifyPassword").fill(clave)
        casilla = auto(pagina, "createAccountCheckbox")
        if casilla.count() and not casilla.is_checked():
            casilla.check(force=True)
        clic(pagina, "createAccountSubmitButton")
        r = esperar_resultado(pagina)
        print(f"  Crear cuenta: {r}")
        if r in ("dentro", "captcha", "verificar correo"):
            return r
        # Si el correo ya estaba registrado (Diego aplicó antes a esta empresa), Workday no avisa claro:
        # manda a la página de "Sign In". Se intenta iniciar sesión.

    anteriores = (keyring.get_password(SERVICIO, "anteriores") or "").splitlines()
    for i, candidata in enumerate([clave] + [a for a in anteriores if a != clave]):
        r = iniciar_sesion(pagina, candidata)
        print(f"  Iniciar sesión con la contraseña {'guardada' if i == 0 else f'anterior #{i}'}: {r}")
        if r != "dentro" and not r.startswith("error"):
            return r  # CAPTCHA, verificar correo...
        if r == "dentro":
            if candidata != clave:
                keyring.set_password(SERVICIO, portal, candidata)  # queda como la de esta empresa
            return r
    return "no pude entrar"


def recuperar_clave(pagina, tenant):
    # "Forgot your password?": Workday manda un link a Gmail; se abre y se pone una contraseña nueva
    from leer_correo import esperar_link
    from cuentas import generar_contrasena
    portal = f"workday:{tenant}"
    if auto(pagina, "signInLink").count() and auto(pagina, "signInLink").is_visible():
        clic(pagina, "signInLink")
        pagina.wait_for_timeout(1500)
    clic(pagina, "forgotPasswordLink")
    pagina.wait_for_timeout(1500)
    auto(pagina, "email").fill(EMAIL)
    desde = time.time() - 30
    clic(pagina, "resetPasswordButton")
    print("  Pedí restablecer la contraseña. Esperando el correo de Workday (máx. 3 min)...")
    link, correo = esperar_link(desde, "(workday OR myworkday OR " + tenant + ")", "myworkday")
    if not link:
        return "no llegó el correo de restablecer"
    print(f"  Llegó: '{correo['asunto']}' de {correo['de']}")
    pagina.goto(link, wait_until="networkidle")
    pagina.wait_for_timeout(2000)
    claves = pagina.locator("input[type=password]")
    if claves.count() < 1:
        return f"el link no mostró dónde poner la contraseña ({pagina.url[:80]})"
    nueva = generar_contrasena()
    keyring.set_password(SERVICIO, portal, nueva)  # se guarda ANTES de usarla
    for i in range(claves.count()):
        if claves.nth(i).is_visible():
            claves.nth(i).fill(nueva)
    botones = [b for b in pagina.locator("[data-automation-id]").all()
               if b.evaluate("e => e.tagName") == "BUTTON" and b.is_visible()]
    print("  Botones:", [b.get_attribute("data-automation-id") for b in botones])
    boton = next((b for b in botones if re.search(r"reset|submit|change|save", b.get_attribute("data-automation-id"), re.I)), None)
    if not boton:
        return "no encontré el botón para guardar la contraseña nueva"
    boton.click(force=True)
    return esperar_resultado(pagina)


# ---------- Paso "My Experience": trabajos, estudios, CV, sitios web y skills ----------

class Trabajo(BaseModel):
    cargo: str
    empresa: str
    ubicacion: str
    desde: str  # MM/AAAA
    hasta: str  # MM/AAAA, o "" si es el trabajo actual
    actual: bool
    descripcion: str


class Estudio(BaseModel):
    institucion: str
    nivel: str  # Bachelors / Masters / Doctorate / Other
    area: str
    areas_parecidas: list[str]  # por si el portal no tiene el área exacta, de la más a la menos parecida
    desde_anio: str
    hasta_anio: str  # si está en curso: el año esperado de grado


class PerfilWorkday(BaseModel):
    trabajos: list[Trabajo]
    estudios: list[Estudio]
    skills: list[str]


SISTEMA_PERFIL = """\
Con la base del CV de Diego armas su historial para los formularios de Workday (sección "My Experience").
Reglas:
- Solo hechos de la base: cargos, empresas, fechas y estudios tal como están. Nunca inventes.
- Los clientes de TP (CLIENTES_TP) son confidenciales: descríbelos de forma genérica, nunca por su nombre.
- trabajos: los empleos reales (no grupos de investigación), del más reciente al más antiguo. desde/hasta en MM/AAAA; el actual con hasta "" y actual true. descripcion: 3-4 frases de IMPACTO, máx. 600 caracteres: qué capacidad aplicó (en términos amplios y valorados: machine learning, deep learning, NLP, forecasting, modelos de propensión, LLMs...) y qué efecto de negocio tuvo (qué decisión habilitó, qué automatizó, para quién). Cifras solo si están en la base. Sin librerías ni técnicas de nicho (XGBoost, SHAP, Lasso, ARIMAX, VAR, VAD...).
- estudios: SOLO títulos formales: pregrado y posgrados (incluye los que están en curso, con el año esperado de grado). Cursos, especializaciones en línea y certificados NO van aquí. nivel: Bachelors, Masters o Doctorate. areas_parecidas: 4-6 nombres estándar de áreas de estudio parecidas a "area", de la más a la menos parecida (p. ej. para Artificial Intelligence: Computer Science, Data Science, Machine Learning, Computer Engineering...), por si el portal no tiene la exacta.
- skills: 10-12 capacidades amplias y valoradas que la base demuestra, con nombres estándar que un reclutador reconozca: primero Machine Learning, Deep Learning, NLP, Time Series Forecasting, Predictive Modeling, LLMs, Data Analysis, Data Visualization, Statistical Analysis; luego Python, SQL, PyTorch. Nada de librerías de nicho (XGBoost, SHAP, Lasso...).
- Escribe en el idioma pedido.
""".replace("CLIENTES_TP", CLIENTES_TEXTO)


def perfil_workday(idioma="en"):
    # Se genera una vez con Claude y se reutiliza; se rehace solo si la base del CV cambió
    import os
    import json
    from llenar_formulario import client
    from leer_cv import leer_cv
    ruta = f"perfil_workday_{idioma}.json"
    if os.path.exists(ruta) and os.path.getmtime(ruta) > os.path.getmtime("base de cv.docx"):
        with open(ruta, encoding="utf-8") as f:
            return PerfilWorkday(**json.load(f))
    print("Armando el historial para Workday desde la base (una sola vez)...")
    r = client.beta.messages.parse(
        model="claude-opus-5-5", max_tokens=8000, output_config={"effort": "medium"},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default", system=SISTEMA_PERFIL,
        messages=[{"role": "user", "content": f"Idioma: {idioma}\n\n<base_cv>\n{leer_cv()}\n</base_cv>"}],
        output_format=PerfilWorkday,
    )
    if r.stop_reason == "refusal":
        raise SystemExit("Claude rechazó armar el historial")
    perfil = r.parsed_output
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(perfil.model_dump(), f, ensure_ascii=False, indent=2)
    return perfil


# Los ids de las secciones salen del título en el idioma del portal: "Work-Experience-section" en inglés,
# otra cosa en un Workday en español (BBVA). Se buscan por el texto del título
TITULOS_SECCION = {"Work-Experience": r"work experience|experiencia (laboral|profesional)|experiencia$",
                   "Education": r"education|educaci[oó]n|formaci[oó]n|estudios",
                   "Websites": r"websites|sitios web|p[aá]ginas web|redes sociales|urls",
                   "Resume/CV": r"resume|^cv|curr[ií]cul|hoja de vida"}  # BBVA: "Estudios", "Currículo", "URLs de redes sociales"


def id_seccion(pagina, seccion):
    pares = pagina.evaluate("""() => [...document.querySelectorAll('[aria-labelledby$="-section"]')].map(e => {
        const id = e.getAttribute('aria-labelledby');
        return [id, ((document.getElementById(id) || {}).innerText || '').trim()]; })""")
    return next((i[:-len("-section")] for i, t in pares if re.search(TITULOS_SECCION[seccion], t, re.I)), seccion)


def panel(pagina, seccion, i):
    # Panel i (desde 1) de una sección: "Work-Experience-1-panel", "Education-2-panel"...
    return pagina.locator(f"[aria-labelledby='{id_seccion(pagina, seccion)}-{i}-panel']").first


def abrir_panel(pagina, seccion, i):
    # Si el panel i no existe, da "Add" en la sección hasta que aparezca
    if not panel(pagina, seccion, i).count():
        real = id_seccion(pagina, seccion)  # p. ej. "Experiencia-profesional" en un Workday en español
        pagina.locator(f"[aria-labelledby='{real}-section'] [data-automation-id=add-button]").first.click()
        pagina.locator(f"[aria-labelledby='{real}-{i}-panel']").first.wait_for(timeout=10000)
        pagina.wait_for_timeout(500)
    return panel(pagina, seccion, i)


def escribir_fecha(caja_fecha, texto):
    # Fecha de Workday: cuadritos MM / AAAA tapados por un texto; foco en el primero y teclear los dígitos
    digitos = re.sub(r"\D", "", texto)
    primero = caja_fecha.locator("[data-automation-id=dateSectionMonth-input]")
    if not primero.count():  # fechas de solo año (estudios)
        primero = caja_fecha.locator("[data-automation-id=dateSectionYear-input]")
    primero.first.focus()
    caja_fecha.page.keyboard.type(digitos, delay=60)


GENERICAS = {"degree", "de", "en", "in", "of", "s", "grado", "titulo", "programa", "program", "the", "del", "la", "y", "and"}


def palabras(texto):
    # "Master's Degree" -> {"master"}; "Bachelors" -> {"bachelor"} (sin tildes, sin plural, sin palabras genéricas,
    # sin códigos con números como "COL00262" que algunas listas ponen antes del programa)
    return {w.rstrip("s") if len(w) > 3 else w for w in re.findall(r"[a-z0-9]+", _p_espacios(texto))
            if not re.search(r"\d", w)} - GENERICAS


def _p_espacios(texto):
    import unicodedata
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()


def elegir_de_lista(pagina, boton, valor):
    # valor: un texto o una lista de candidatos. Se abre la lista UNA vez y se prueban todos
    # ([!] abrirla por cada candidato fallaba: Escape no la cierra y el siguiente clic la cerraba)
    valores = [valor] if isinstance(valor, str) else valor
    # lista_boton: una opción que diga lo MISMO que el valor, sin palabras de más ("Master" acepta "Master's Degree"
    # o "Máster", pero NO "MASTER EN MARKETING DIGITAL": BBVA lista programas concretos y elegir uno ajeno es
    # poner un dato falso). Si no hay, se deja sin elegir (y si tenía uno equivocado, se vuelve a "Seleccionar")
    opciones = pagina.locator("[role=option]")
    base = opciones.count()  # (en la página ya hay "opciones" sueltas, p. ej. skills elegidas)
    boton.click()
    anterior = -1  # listas largas (BBVA: 746 títulos) cargan por partes: esperar a que crezca y se quede quieto
    for _ in range(20):
        pagina.wait_for_timeout(400)
        if opciones.count() == anterior and anterior > base + 1:
            break
        anterior = opciones.count()
    textos = opciones.all_inner_texts()
    i = next((i for v in valores for i, t in enumerate(textos) if palabras(t) and palabras(t) <= palabras(v)), None)
    if i is None:
        vacia = next((i for i, t in enumerate(textos) if re.match(r"\s*(select|selecc)", t, re.I)), None)
        if vacia is not None and not re.match(r"\s*(select|selecc)", boton.inner_text(), re.I):
            opciones.nth(vacia).click()  # quitar un valor equivocado de una corrida anterior
        else:
            boton.click()  # cerrar la lista (Escape no la cierra)
        return False
    opciones.nth(i).click()
    return True


def buscar_y_elegir(pagina, caja, valor):
    # buscador de Workday: escribir + Enter; si queda una etiqueta igual al valor, listo
    # Foco (no clic: las etiquetas ya elegidas tapan la caja) y una pausa antes del Enter
    # (si no, Workday busca antes de "leer" el texto y muestra la lista inicial)
    cont = caja.locator("xpath=ancestor::*[@data-automation-id='multiSelectContainer'][1]")
    antes = [plano(t) for t in cont.locator("[data-automation-id=selectedItem]").all_inner_texts()]
    if plano(valor) in antes:
        return True  # ya estaba
    caja.scroll_into_view_if_needed()
    caja.focus()
    caja.fill(valor)
    pagina.wait_for_timeout(1000)
    caja.press("Enter")
    exacta = re.compile(rf"^\s*{re.escape(valor)}\s*$", re.I)
    # Los resultados tardan ~2,5 s; mientras, se ve la lista inicial. Se espera a la opción exacta (o a que se elija sola)
    for _ in range(10):
        pagina.wait_for_timeout(500)
        elegidas = [plano(t) for t in cont.locator("[data-automation-id=selectedItem]").all_inner_texts()]
        if plano(valor) in elegidas:
            break
        # (solo opciones de la lista, no las etiquetas ya elegidas en otro panel, que también son "promptOption")
        op = pagina.locator("[data-automation-id=promptOption]:not([data-automation-id=selectedItem] *)").filter(has_text=exacta)
        if op.count() and op.first.is_visible():
            op.first.click(force=True)
            pagina.wait_for_timeout(800)
            break
    quedo = plano(valor) in [plano(t) for t in cont.locator("[data-automation-id=selectedItem]").all_inner_texts()]
    if not quedo:
        caja.fill("")  # no existe en la lista: borrar lo escrito para que no quede la lista abierta tapando todo
    # Workday a veces elige solo un resultado parecido ("Otro" -> "Otero Junior College"): lo que se agregó en
    # ESTA búsqueda y no es exactamente lo buscado se borra (lo de antes, p. ej. otras skills, no se toca)
    for item in cont.locator("[data-automation-id=selectedItem]").all():
        if plano(item.inner_text()) != plano(valor) and plano(item.inner_text()) not in antes:
            item.locator("[data-automation-id=DELETE_charm]").click(force=True)
            pagina.wait_for_timeout(300)
    pagina.keyboard.press("Escape")
    pagina.mouse.click(5, 5)  # clic afuera: cierra la lista
    pagina.wait_for_timeout(300)
    return quedo


def quitar_equivocados(pagina, campo, validos):
    # Campos de una sola opción (universidad, área): si quedó un valor que no es ninguno de los válidos
    # (p. ej. "Otero Junior College" de una corrida anterior), se borra antes de volver a buscar
    for item in campo.locator("[data-automation-id=selectedItem]").all():
        if plano(item.inner_text()) not in [plano(v) for v in validos] + ["otro", "other"]:
            item.locator("[data-automation-id=DELETE_charm]").click(force=True)
            pagina.wait_for_timeout(300)


def valor_de(caja, campo):
    loc = caja.locator(f"[data-automation-id=formField-{campo}]")
    if not loc.count():
        return None
    if loc.locator("[data-automation-id=dateInputWrapper]").count():
        return "/".join(i.input_value() for i in loc.locator("input[role=spinbutton]").all())
    if loc.locator("button[aria-haspopup=listbox]").count():
        return loc.locator("button[aria-haspopup=listbox]").inner_text().strip()
    if loc.locator("[data-automation-id=selectedItem]").count():
        return " | ".join(loc.locator("[data-automation-id=selectedItem]").all_inner_texts())
    if loc.locator("input[type=checkbox]").count():
        return "marcado" if loc.locator("input[type=checkbox]").is_checked() else ""
    return loc.locator("input, textarea").first.input_value()


def cv_de_la_oferta(carpeta, idioma):
    # El contenido del CV hecho para ESTA oferta (si existe y está en el idioma del formulario)
    import os
    import json
    if not os.path.exists(f"{carpeta}/contenido.json"):
        return None
    with open(f"{carpeta}/contenido.json", encoding="utf-8") as f:
        contenido = json.load(f)
    return contenido if contenido["idioma"] == idioma else None


def llenar_experiencia(pagina, archivos, carpeta, idioma="en"):
    perfil = perfil_workday(idioma)
    ok_total = True
    # Las descripciones salen de los bullets del CV de esta oferta (ya orientados a ella); si no hay, del perfil general
    cv = cv_de_la_oferta(carpeta, idioma)
    for t in perfil.trabajos:
        exp = next((e for e in (cv or {}).get("experiencia", [])
                    if plano(e["empresa"]) in plano(t.empresa) or plano(t.empresa) in plano(e["empresa"])), None)
        if exp:
            t.descripcion = " ".join(exp["bullets"])[:2000]

    def revisar(nombre, esperado, leido):
        nonlocal ok_total
        if leido and re.fullmatch(r"[\d/]+", esperado):  # fechas: "07/2025" se muestra como "7/2025"
            esperado, leido = [re.sub(r"\b0+(\d)", r"\1", x) for x in (esperado, leido)]
        bien = leido is not None and (plano(esperado) in plano(leido) or plano(leido) == plano(esperado))
        ok_total &= bien
        print(f"    {'OK ' if bien else '!! '} {nombre:<14} = {esperado[:50]:<50} leído: {str(leido)[:30]}")

    for i, t in enumerate(perfil.trabajos, 1):
        print(f"  Trabajo {i}: {t.cargo} — {t.empresa}")
        p = abrir_panel(pagina, "Work-Experience", i)
        p.locator("[data-automation-id=formField-jobTitle] input").fill(t.cargo)
        p.locator("[data-automation-id=formField-companyName] input").fill(t.empresa)
        if p.locator("[data-automation-id=formField-location] input").count():
            p.locator("[data-automation-id=formField-location] input").fill(t.ubicacion)
        casilla = p.locator("[data-automation-id=formField-currentlyWorkHere] input[type=checkbox]")
        if casilla.count() and casilla.is_checked() != t.actual:
            casilla.click(force=True)
            pagina.wait_for_timeout(500)
        escribir_fecha(p.locator("[data-automation-id=formField-startDate]"), t.desde)
        if not t.actual:
            escribir_fecha(p.locator("[data-automation-id=formField-endDate]"), t.hasta)
        if p.locator("[data-automation-id=formField-roleDescription] textarea").count():
            p.locator("[data-automation-id=formField-roleDescription] textarea").fill(t.descripcion)
        for campo, esperado in [("jobTitle", t.cargo), ("companyName", t.empresa), ("startDate", t.desde)] + \
                               ([] if t.actual else [("endDate", t.hasta)]):
            revisar(campo, esperado, valor_de(p, campo))
        if CONFIDENCIALES.search(t.descripcion):
            ok_total = False
            print("    !! La descripción menciona un cliente confidencial de TP: corrígela")

    for i, e in enumerate(perfil.estudios, 1):
        print(f"  Estudio {i}: {e.nivel} {e.area} — {e.institucion}")
        p = abrir_panel(pagina, "Education", i)
        # "schoolName" (texto, Mastercard) o "school" (buscador, BBVA: si no aparece, elegir "Otro")
        campo_escuela = "schoolName" if p.locator("[data-automation-id=formField-schoolName]").count() else "school"
        escuela = p.locator(f"[data-automation-id=formField-{campo_escuela}]")
        quitar_equivocados(pagina, escuela, [e.institucion])
        if escuela.locator("[data-uxi-widget-type=selectinput]").count():
            # (la universidad dos veces: a veces la búsqueda tarda y la primera no alcanza a mostrarla)
            if not any(buscar_y_elegir(pagina, escuela.locator("input").first, x) for x in [e.institucion, e.institucion, "Otro", "Other"]):
                print(f"    (Centro de estudios: '{e.institucion}' no está en la lista ni hay 'Otro')")
        else:
            escuela.locator("input").first.fill(e.institucion)
        if p.locator("[data-automation-id=formField-degree] button").count():
            # Las opciones cambian por empresa e idioma ("Masters", "Máster", "Maestría"; "Bachelors", "Pregrado"...)
            # "Licenciatura" va de ÚLTIMA: en Colombia es un título de docencia, pero si el portal no tiene nada mejor
            # (BBVA solo tiene "Licenciatura en Física"), Diego decidió usarla (2026-10-28)
            equivalentes = {"bachelor": ["Bachelor", "Pregrado", "Grado", "Profesional", "Universitario", "Licenciatura"],
                            "master": ["Master", "Máster", "Maestría", "Magíster", "Posgrado"],
                            "doctor": ["Doctor", "Doctorado", "PhD"]}
            # Con el área: acepta el título genérico ("Máster") o el programa exacto ("Máster en Inteligencia Artificial")
            opciones = [f"{a} {e.area}" for a in next((v for k, v in equivalentes.items() if k in e.nivel.lower()), [e.nivel])]
            boton = p.locator("[data-automation-id=formField-degree] button")
            if not elegir_de_lista(pagina, boton, opciones):
                print(f"    (Titulación: ninguna opción parecida a '{e.nivel}')")
        estudio = p.locator("[data-automation-id=formField-fieldOfStudy] input")
        quitar_equivocados(pagina, p.locator("[data-automation-id=formField-fieldOfStudy]"), [e.area] + e.areas_parecidas)
        if estudio.count():
            # Si el portal no tiene el área exacta, la más parecida que sí tenga (decisión de Diego)
            area = next((a for a in [e.area] + e.areas_parecidas if buscar_y_elegir(pagina, estudio.first, a)), None)
            if area and area != e.area:
                print(f"    (Field of Study: no existe '{e.area}'; puse la más parecida: '{area}')")
            elif not area:
                print(f"    (Field of Study: ni '{e.area}' ni las parecidas existen en la lista; queda vacío)")
        for campo, anio in [("firstYearAttended", e.desde_anio), ("lastYearAttended", e.hasta_anio)]:
            if p.locator(f"[data-automation-id=formField-{campo}]").count():
                escribir_fecha(p.locator(f"[data-automation-id=formField-{campo}]"), anio)
        leido_escuela = valor_de(p, campo_escuela) or ""
        # Vale tu universidad, o "Otro" si no está en la lista (lo que pide BBVA); nada más
        revisar(campo_escuela, leido_escuela if plano(leido_escuela) in ("otro", "other") else e.institucion, leido_escuela)
        titulo = valor_de(p, "degree") or ""
        valido = any(palabras(titulo) and palabras(titulo) <= palabras(x) for x in opciones) if p.locator(
            "[data-automation-id=formField-degree] button").count() else True
        revisar("degree", titulo if valido else e.nivel, titulo)
        revisar("lastYearAttended", e.hasta_anio, valor_de(p, "lastYearAttended"))

    # CV
    seccion_cv = pagina.locator(f"[aria-labelledby='{id_seccion(pagina, 'Resume/CV')}-section']")
    archivo_cv = seccion_cv.locator("input[type=file]")
    if archivo_cv.count():
        # Quitar los archivos que ya estén (de borradores anteriores): debe quedar un solo CV, el de esta oferta
        borrar = seccion_cv.locator("button[data-automation-id*=delete], button[aria-label*=Delete], button[aria-label*=Remove]")
        while borrar.count():
            borrar.first.click(force=True)
            pagina.wait_for_timeout(800)
        archivo_cv.first.set_input_files(archivos["CV"])
        nombre = archivos["CV"].split("/")[-1]
        try:
            pagina.get_by_text(nombre).first.wait_for(timeout=15000)
            print(f"  OK  CV subido: {nombre}")
        except Exception:
            ok_total = False
            print(f"  !!  No vi el CV subido ({nombre})")

    # Sitios web: LinkedIn
    if pagina.locator(f"[aria-labelledby='{id_seccion(pagina, 'Websites')}-section']").count():
        import json
        with open("respuestas.json", encoding="utf-8") as f:
            linkedin = json.load(f)["linkedin"]
        seccion_web = pagina.locator(f"[aria-labelledby='{id_seccion(pagina, 'Websites')}-section']")
        if seccion_web.locator("[data-automation-id=add-button]").count():
            p = abrir_panel(pagina, "Websites", 1)
        else:
            p = seccion_web  # (BBVA "URLs de redes sociales": la caja ya está, sin "Añadir")
        p.locator("input").first.fill(linkedin)
        print(f"  OK  Website: {linkedin}")

    # Skills (opcional): las del CV de ESTA oferta (ya elegidas según lo que pide); si no hay CV, las generales.
    # Solo quedan las que existan en el catálogo de Workday
    skills = pagina.locator("[data-automation-id=formField-skills] input")
    if skills.count():
        lista = [i for h in cv["habilidades"] for i in h["items"]][:12] if cv else perfil.skills
        borrar = pagina.locator("[data-automation-id=formField-skills] [data-automation-id=DELETE_charm]")
        while borrar.count():  # quitar las de antes: solo deben quedar las de esta oferta
            borrar.first.click(force=True)
            pagina.wait_for_timeout(300)
        puestas = []
        for s in lista:
            try:
                if buscar_y_elegir(pagina, skills.first, s):
                    puestas.append(s)
            except Exception as error:  # opcional: un fallo aquí no debe tumbar el paso
                print(f"    (skill '{s}' falló: {str(error).splitlines()[0][:60]})")
                pagina.keyboard.press("Escape")
        print(f"  Skills puestas: {puestas or 'ninguna (no están en el catálogo)'}")
    return ok_total


def errores_del_paso(pagina):
    # Workday muestra los problemas al guardar en un banner ("Errors Found") y bajo cada campo
    textos = pagina.locator("[data-automation-id=errorMessage], [data-automation-id=errorBanner] li, "
                            "[data-automation-id=errorHeading]").all_inner_texts()
    return [t.strip() for t in textos if t.strip()]


def guardar_y_continuar(pagina):
    # "Save and Continue": guarda el borrador y pasa al siguiente paso (NO envía la postulación)
    paso = paso_actual(pagina)
    clic(pagina, "pageFooterNextButton")
    for _ in range(30):
        pagina.wait_for_timeout(1000)
        if paso_actual(pagina) != paso:
            return True, []
        errores = errores_del_paso(pagina)
        if errores:
            return False, errores
    return False, ["no cambió de paso"]


def postular(pagina, ev, respuestas, archivos, carpeta, max_pasos=10):
    # Recorre los pasos llenando y guardando. Se detiene en Review: el Submit lo da Diego.
    from llenar_formulario import llenar_pagina
    preguntas = []
    for _ in range(max_pasos):
        esperar_paso(pagina)
        paso = paso_actual(pagina)
        print(f"\n===== Paso: {paso} =====")
        if re.search(r"review|revis", paso, re.I):
            print("Llegué a Review: aquí me detengo. El Submit lo das tú.")
            return preguntas, "review"
        if re.search(r"experience|experiencia", paso, re.I):
            idioma = "es" if (pagina.evaluate("document.documentElement.lang") or "").lower().startswith("es") else "en"
            if not llenar_experiencia(pagina, archivos, carpeta, idioma):
                print("!! Algo de la experiencia no quedó bien (ver arriba); sigo, pero revísalo")
        else:
            p, _, _ = llenar_pagina(pagina, ev, respuestas, archivos, carpeta)
            preguntas += p
        ok, errores = guardar_y_continuar(pagina)
        if not ok:
            print(f"!! Workday no dejó avanzar desde '{paso}': {errores}")
            return preguntas, "error"
    return preguntas, "límite de pasos"


def postular_workday(pagina, url, ev, respuestas, archivos, carpeta):
    # Flujo completo para llenar_formulario.py: oferta -> Apply Manually -> entrar -> pasos -> Review
    tenant = urlparse(url).hostname.split(".")[0]
    abrir_postulacion(pagina, url)
    if PASO_CUENTA.search(paso_actual(pagina)):
        r = entrar(pagina, tenant)
        if r != "dentro":
            raise SystemExit(f"No pude entrar al Workday de {tenant}: {r}. "
                             f"Si la cuenta ya existía con otra clave: python workday.py \"{url}\" --recuperar")
    preguntas, fin = postular(pagina, ev, respuestas, archivos, carpeta)
    if fin != "review":
        print(f"!! El llenado se detuvo antes de Review ({fin}): revisa el navegador")
    return preguntas, fin


def abrir_postulacion(pagina, url):
    # Abre la oferta, guarda sus datos (para que Claude sepa país, etc.) y entra a "Apply Manually".
    # Si el link ya viene en ".../apply" (LinkedIn lo manda así), se entra por la oferta como siempre
    url = re.sub(r"/apply(/.*)?$", "", url.split("?")[0])
    pagina.goto(url, wait_until="networkidle")
    from llenar_formulario import aceptar_cookies
    aceptar_cookies(pagina)  # (BBVA: "Aceptar cookies" encima de todo)
    datos = {k: (auto(pagina, a).inner_text() if auto(pagina, a).count() else "")
             for k, a in [("title", "jobPostingHeader"), ("location", "locations"), ("description", "jobPostingDescription")]}
    clic(pagina, "adventureButton")  # "Apply"
    pagina.wait_for_timeout(2500)
    if auto(pagina, "applyManually").count():
        clic(pagina, "applyManually")
        pagina.wait_for_load_state("networkidle")
        pagina.wait_for_timeout(2000)
    return datos


if __name__ == "__main__":
    url = sys.argv[1]
    tenant = urlparse(url).hostname.split(".")[0]
    with sync_playwright() as p:
        contexto = p.chromium.launch_persistent_context("perfil_navegador", headless=False,
                                                        viewport={"width": 1280, "height": 900})
        pagina = contexto.pages[0] if contexto.pages else contexto.new_page()
        oferta = abrir_postulacion(pagina, url)
        paso = paso_actual(pagina)
        print(f"Paso: {paso or '(sin barra de pasos)'}")
        if PASO_CUENTA.search(paso):
            if "--recuperar" in sys.argv:  # la cuenta ya existía con una contraseña que no tenemos
                r = recuperar_clave(pagina, tenant)
                print(f"Restablecer contraseña: {r}")
                if r.startswith("ok"):
                    abrir_postulacion(pagina, url)
                    print(f"Iniciar sesión con la nueva: {iniciar_sesion(pagina, contrasena(f'workday:{tenant}'))}")
            else:
                print(f"Resultado: {entrar(pagina, tenant)}")
            print(f"Paso ahora: {paso_actual(pagina)}")
        if "--llenar" in sys.argv:  # prueba: llena y guarda N pasos con el CV de Artefact (nunca envía)
            import json
            esperar_paso(pagina)
            ev = {"vacante": {**oferta, "company_name": tenant}}
            with open("respuestas.json", encoding="utf-8") as f:
                respuestas = json.load(f)
            carpeta = "cvs/artefact-data-scientist-colombia"
            archivos = {"CV": f"{carpeta}/CV_Diego_Londono_Data_Scientist.pdf"}
            pasos = next((int(a.split("=")[1]) for a in sys.argv if a.startswith("--pasos=")), 10)
            preguntas, fin = postular(pagina, ev, respuestas, archivos, carpeta, max_pasos=pasos)
            for q in preguntas:
                print(f"\n  Pregunta para Diego: {q}")
        if "--leer" in sys.argv:  # solo lectura: qué campos tiene el paso donde quedó
            from leer_formulario import leer_campos
            esperar_paso(pagina)
            print(f"\n===== Paso: {paso_actual(pagina)} (solo lectura) =====")
            for c in leer_campos(pagina):
                ops = f" -> {c['opciones'][:6]}" if c["opciones"] else ""
                print(f"  {'*' if c['obligatorio'] else ' '} [{c['tipo']:<10}] {c['etiqueta'][:60]} = '{c['valor_actual'][:30]}'{ops}")
        pagina.screenshot(path="prueba_workday.png", full_page=True)
        print("Pantallazo: prueba_workday.png")
        contexto.close()
