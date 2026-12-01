import re
import sys
import json
import time
import unicodedata
from datetime import date

import anthropic
from dotenv import load_dotenv
from pydantic import BaseModel
from playwright.sync_api import sync_playwright

from leer_cv import leer_cv
from evaluar import texto_vacante
from leer_formulario import leer_campos, llave, JS_LEER
from privado import CLIENTES_RE, CLIENTES_TEXTO

load_dotenv()
client = anthropic.Anthropic()


class ValorCampo(BaseModel):
    id: str
    valor: str
    fuente: str  # respuestas / base / oferta / generado / vacío
    nota: str


class Decision(BaseModel):
    campos: list[ValorCampo]
    carta_presentacion: str  # vacía si ningún campo obligatorio la pide
    preguntas_para_diego: list[str]


SISTEMA = """\
Llenas formularios de postulación a nombre de Diego. Para cada campo decides el valor exacto a escribir.

Reglas:
- Fuentes, en este orden: respuestas fijas de Diego > base de su CV > la oferta. Nunca inventes datos.
- Los clientes de TP (CLIENTES_TP) son confidenciales: en cualquier texto descríbelos de forma genérica (p. ej. "plataforma tecnológica global", "operador de telecomunicaciones", "aseguradora"). Nunca escribas sus nombres.
- Campos de selección (select, combobox, radio, botones): el valor debe ser EXACTAMENTE uno de los textos de "opciones". Para checkbox: "Sí" o "No". Para checkboxes (selección múltiple): las opciones elegidas, exactas, separadas por " | ".
- combobox SIN opciones (autocompletar, p. ej. ubicación): escribe el texto a buscar, corto (p. ej. "Bogotá").
- lista_boton: una opción exacta. buscador: una opción exacta; si la respuesta correcta no está entre las opciones (pueden ser categorías con sub-opciones), escribe la respuesta exacta para buscarla (p. ej. "LinkedIn"), NO elijas una categoría que la contenga.
- fecha (calendario): la fecha en formato AAAA-MM-DD.
- Si un campo ya tiene valor_actual y es correcto, devuelve ese mismo valor.
- Campos de archivo: "CV" para hoja de vida/resume; "CARTA" para cover letter solo si el campo es obligatorio; si no, "".
- Si un campo es opcional y no aplica o no hay dato, valor "". Datos personales opcionales que no estén en las respuestas fijas (p. ej. pronombres): "", no los deduzcas de otros datos. Si es obligatorio y no puedes responderlo con las fuentes, valor "PREGUNTAR" y agrega la pregunta a preguntas_para_diego.
- Preguntas abiertas (por qué esta empresa, motivación, etc.): redáctalas tú a partir de la base y la oferta, breves y concretas, en el idioma de la pregunta; fuente "generado".
- Teléfono: si hay un selector de país aparte, pon el número sin el indicativo.
- Usuario / username / login / "user ID" de un portal: el correo de Diego. Las contraseñas no te llegan (las pone el agente).
- Escribe cada valor en el idioma de la etiqueta del campo.
- Si la etiqueta o la "ayuda" del campo dan instrucciones de formato (p. ej. "avoid special characters or accents", "solo números"), cúmplelas: "Londoño" -> "Londono".
- carta_presentacion: solo si algún campo obligatorio la pide (archivo o texto). 3 párrafos cortos, en el idioma de la oferta, sin inventar nada.
- nota: una frase corta EN ESPAÑOL (es para Diego) solo si algo merece revisión; si no, "".
- Salario: sigue las reglas de respuestas_fijas (remoto desde Colombia vs. reubicación por país; si la oferta publica un rango cuyo mínimo supera la cifra de Diego, un valor en la parte baja-media del rango).
""".replace("CLIENTES_TP", CLIENTES_TEXTO)


def decidir(campos, evaluacion, respuestas):
    campos_prompt = [{k: c.get(k, "") for k in ("id", "tipo", "etiqueta", "ayuda", "obligatorio", "opciones", "valor_actual")}
                     for c in campos]
    contenido = (
        f"<respuestas_fijas>\n{json.dumps(respuestas, ensure_ascii=False, indent=1)}\n</respuestas_fijas>\n\n"
        f"<base_cv>\n{leer_cv()}\n</base_cv>\n\n"
        f"<oferta>\n{texto_vacante(evaluacion['vacante'])}\n</oferta>\n\n"
        f"<campos_del_formulario>\n{json.dumps(campos_prompt, ensure_ascii=False)}\n</campos_del_formulario>"
    )
    respuesta = client.beta.messages.parse(
        model="claude-opus-5-5",
        max_tokens=16000,
        output_config={"effort": "medium"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=SISTEMA,
        messages=[{"role": "user", "content": contenido}],
        output_format=Decision,
    )
    if respuesta.stop_reason == "refusal":
        raise SystemExit("Claude rechazó decidir los valores del formulario")
    uso = respuesta.usage
    print(f"(Claude: ~US${uso.input_tokens * 4 / 1e6 + uso.output_tokens * 20 / 1e6:.3f})")
    return respuesta.parsed_output


CONFIDENCIALES = CLIENTES_RE  # clientes de TP (lista en config_privada.json)


def plano(texto):
    # Para comparar textos: sin tildes, espacios ni puntuación ("Bogotá, D.C." = "Bogota D.C."; "Sí" = "Si")
    sin_tildes = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", sin_tildes.lower())


def marco_de(pagina, campo):
    return pagina.frame(url=campo["marco"]) or pagina.main_frame


def llenar_combobox(pagina, marco, caja, valor):
    for texto in [valor, valor.split(" ")[0]]:  # p. ej. "Colombia +57" -> prueba "Colombia"
        try:
            caja.click(timeout=4000)
        except Exception:
            caja.click(force=True)
        caja.press("Control+a")
        caja.press_sequentially(texto, delay=30)
        pagina.wait_for_timeout(1500)  # los de ubicación consultan un servidor mientras uno escribe
        lista = caja.get_attribute("aria-controls") or caja.get_attribute("aria-owns")
        opciones = marco.locator(f"[id='{lista}'] [role=option]" if lista else "[role=option]")
        textos = [plano(opciones.nth(i).inner_text()) for i in range(opciones.count())]
        # Primero la opción exacta; si no hay (autocompletar: "Bogotá" -> "Bogotá, Bogota, Colombia"), la primera que la contenga
        i = next((i for i, t in enumerate(textos) if t == plano(valor)), None)
        if i is None:
            i = next((i for i, t in enumerate(textos) if plano(texto) in t), None)
        if i is not None:
            opciones.nth(i).click()
            return
    if not textos:
        # Sin opciones visibles, un Enter deja el texto escrito sin elegir nada (y el portal lo rechaza al enviar)
        raise RuntimeError(f"la lista no mostró opciones para '{valor}'")
    caja.press("Enter")  # último recurso: la primera opción filtrada


def llenar_campo(pagina, campo, valor, archivos):
    marco = marco_de(pagina, campo)
    el = marco.locator(f"[data-agente='{campo['id']}']")
    tipo = campo["tipo"]
    if tipo == "file":
        el.set_input_files(archivos[valor])
    elif tipo == "combobox":
        llenar_combobox(pagina, marco, el, valor)
    elif tipo == "select":
        el.select_option(label=valor)
    elif tipo in ("radio", "checkboxes"):
        # Cada opción tiene su marca cN-k (la puso el lector): clic exacto en la opción k
        for opcion in valor.split(" | "):
            k = campo["opciones"].index(opcion.strip())
            marco.locator(f"[data-agente-op='{campo['id']}-{k}']").check()
    elif tipo == "checkbox":
        marcar = valor.lower() in ("sí", "si", "yes", "true")
        try:
            el.set_checked(marcar, timeout=4000)
        except Exception:  # casillas "de mentira": el input real está escondido debajo del dibujo
            el.set_checked(marcar, force=True)
    elif tipo == "botones":
        el.get_by_role("button", name=valor, exact=True).click()
    elif tipo == "lista_boton":
        # Botón que abre una lista (Workday): clic en la opción exacta
        el.click()
        pagina.wait_for_timeout(800)
        opcion = marco.locator("[role=option]").filter(has_text=re.compile(rf"^\s*{re.escape(valor)}\s*$"))
        if opcion.count():
            opcion.first.scroll_into_view_if_needed()
            opcion.first.click()
        else:  # listas largas: se escribe para saltar a la opción
            pagina.keyboard.type(valor, delay=40)
            pagina.keyboard.press("Enter")
    elif tipo == "fecha":
        # Botón que abre un calendario (Rappi, react-day-picker): año y mes en listas, luego clic en el día
        anio, mes, dia = (int(x) for x in valor.strip().split("-"))
        el.click()
        pagina.wait_for_timeout(800)
        cal = marco.locator("[role=dialog]:visible").filter(has=marco.locator("[role=grid]")).last
        cal.locator("select[aria-label*=year i], select[aria-label*=año i]").first.select_option(str(anio))
        pagina.wait_for_timeout(300)
        cal.locator("select[aria-label*=month i], select[aria-label*=mes i]").first.select_option(index=mes - 1)
        pagina.wait_for_timeout(300)
        # (los días del mes anterior/siguiente que se ven en la cuadrícula llevan data-outside)
        cal.locator("[role=grid] td:not([data-outside]) button").filter(
            has_text=re.compile(rf"^\s*{dia}\s*$")).first.click()
        pagina.wait_for_timeout(500)
        if cal.is_visible():
            pagina.keyboard.press("Escape")
    elif tipo == "buscador":
        # Caja que busca y deja etiquetas (Workday). Si tenía otro valor, se quita primero con la X
        contenedor = el.locator("xpath=ancestor::*[@data-automation-id='multiSelectContainer'][1]")
        while contenedor.locator("[data-automation-id=DELETE_charm]").count():
            contenedor.locator("[data-automation-id=DELETE_charm]").first.click(force=True)
            pagina.wait_for_timeout(300)
        el.click()
        el.fill(valor)
        el.press("Enter")  # Workday busca en todas las sub-listas; si hay un solo resultado lo elige solo
        pagina.wait_for_timeout(1500)
        if plano(valor) not in plano(" ".join(contenedor.locator("[data-automation-id=selectedItem]").all_inner_texts())):
            opcion = marco.locator("[data-automation-id=promptOption]").filter(has_text=re.compile(rf"^\s*{re.escape(valor)}\s*$"))
            if opcion.count():
                opcion.first.click()
                pagina.wait_for_timeout(800)
        pagina.keyboard.press("Escape")
    else:
        if (el.get_attribute("inputmode") in ("decimal", "numeric") or el.get_attribute("type") == "number") \
                and re.fullmatch(r"\d{1,3}([.,]\d{3})+", valor.strip()):
            valor = re.sub(r"[.,]", "", valor)  # Rappi: "6.000.000" en un campo decimal quedaba "6.00"
        el.fill(valor)
        if "lever.co" in pagina.url and el.get_attribute("name") == "location":
            # Lever: la ubicación hay que escogerla de sus sugerencias (si no, queda sin "selectedLocation").
            # Las sugerencias solo salen tecleando letra por letra, no pegando el texto
            el.fill("")
            el.press_sequentially(valor, delay=60)
            sugerencias = marco.locator(".dropdown-location")
            sugerencias.first.wait_for(timeout=5000)
            textos = [plano(t) for t in sugerencias.all_inner_texts()]
            sugerencias.nth(next((i for i, t in enumerate(textos) if plano(valor) in t), 0)).click()


JS_RELEER = """
id => {
  const el = document.querySelector(`[data-agente="${id}"]`);
  if (!el) return '(no encontrado)';
  if (/^(checkbox|switch)$/.test(el.getAttribute('role')) && el.tagName !== 'INPUT')  // casilla o interruptor "dibujado" (Rappi)
    return el.getAttribute('aria-checked') === 'true' ? 'marcado' : '';
  if (el.tagName === 'BUTTON') return el.innerText.trim();  // lista_boton / fecha: lo elegido es el texto del botón
  if (el.getAttribute('data-uxi-widget-type') === 'selectinput') {  // buscador: las etiquetas elegidas
    const cont = el.closest('[data-automation-id=multiSelectContainer]') || el.parentElement;
    return [...cont.querySelectorAll('[data-automation-id=selectedItem]')].map(e => e.innerText.trim()).join(' | ');
  }
  if (el.querySelector(':scope > button[aria-pressed]'))  // botones Sí/No
    return [...el.querySelectorAll(':scope > button[aria-pressed="true"]')].map(b => b.innerText.trim()).join('');
  if (el.type === 'file') return el.files.length ? el.files[0].name : '';
  if (el.tagName === 'SELECT') return el.selectedOptions.length ? el.selectedOptions[0].text.trim() : '';  // el texto, no el código ("CO")
  if (el.type === 'checkbox') return el.checked ? 'marcado' : '';
  if (el.getAttribute('role') === 'combobox') {
    if (el.value) return el.value;  // autocompletar (Ashby): lo elegido queda en la caja
    let c = el;  // listas tipo Greenhouse: lo elegido se muestra en un contenedor vecino
    for (let i = 0; i < 4 && c; i++, c = c.parentElement) if (c.innerText && c.innerText.trim()) return c.innerText.trim();
  }
  return el.value || '';
}
"""


def url_formulario(link):
    # Ashby y Lever muestran primero la oferta; el formulario está en otra dirección
    base = link.split("?")[0].rstrip("/")
    if "jobs.ashbyhq.com" in base and not base.endswith("/application"):
        return base + "/application"
    if "jobs.lever.co" in base and not base.endswith("/apply"):
        return base + "/apply"
    # Eightfold "careerhub" pide iniciar sesión; el mismo puesto tiene el formulario abierto en careers/apply?pid=
    m = re.search(r"https://([\w-]+\.eightfold\.ai)/careerhub/explore/jobs/(\d+)", link)
    if m:
        return f"https://{m.group(1)}/careers/apply?pid={m.group(2)}"
    return link


JS_MARCADAS = """
id => [...document.querySelectorAll(`[data-agente-op^="${id}-"]`)].filter(e => e.checked)
        .map(e => +e.getAttribute('data-agente-op').split('-').pop())
"""


# Avisos de cookies que tapan la página (McKinsey: OneTrust "Accept all"). Primero los sistemas conocidos;
# si no, un botón "Aceptar/Accept all" DENTRO de un aviso pequeño que hable de cookies (no uno del formulario)
SELECTORES_COOKIES = ["#onetrust-accept-btn-handler", "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
                      "#truste-consent-button", "[data-testid=uc-accept-all-button]", "#accept-recommended-btn-handler"]
JS_BOTON_COOKIES = r"""
() => {
  const re = /^(accept( all)?( cookies)?|allow( all)?( cookies)?|aceptar( todas?)?( las)?( cookies)?|aceptar y continuar|acepto|agree|i agree|got it|entendido)$/i;
  for (const e of document.querySelectorAll('button, [role=button], a')) {
    const t = (e.innerText || '').trim();
    if (!re.test(t) || !e.getBoundingClientRect().width) continue;
    for (let c = e, i = 0; i < 6 && c; i++, c = c.parentElement) {
      const txt = c.innerText || '';
      if (txt.length < 1500 && /cookie/i.test(txt)) { e.setAttribute('data-agente-cookies', '1'); return t; }
    }
  }
  return null;
}
"""


def aceptar_cookies(pagina):
    # Clic corto: si el botón no responde (McKinsey deja uno tapado por la página cuando el aviso ya no se ve),
    # se ignora: tapado tampoco estorba
    def clic_corto(boton):
        try:
            boton.click(timeout=3000)
            pagina.wait_for_timeout(1000)
            return True
        except Exception:
            return False

    for selector in SELECTORES_COOKIES:
        boton = pagina.locator(selector)
        if boton.count() and boton.first.is_visible() and clic_corto(boton.first):
            print("  (Acepté el aviso de cookies)")
            return True
    texto = pagina.evaluate(JS_BOTON_COOKIES)
    if texto and clic_corto(pagina.locator("[data-agente-cookies]").first):
        print(f"  (Acepté el aviso de cookies con '{texto}')")
        return True
    return False


ACEPTAR = re.compile(r"^\s*(estoy de acuerdo|acepto|aceptar|de acuerdo|agree|i agree|accept|accept all|ok|continuar|continue)\s*$", re.I)


def atender_dialogo(pagina):
    # Ventanas emergentes que tapan el formulario (Eightfold: "Acuerdo de privacidad de datos" al subir el CV).
    # Si es de privacidad/términos se acepta (consentimiento de datos de Diego = Sí). Nunca se toca "enviar".
    if aceptar_cookies(pagina):
        return "aceptada"
    dialogo = pagina.locator("[role=dialog]:visible, [role=alertdialog]:visible, [aria-modal=true]:visible")
    if not dialogo.count() or dialogo.first.locator("[data-agente]").count():
        return None  # sin ventana, o la ventana ES el formulario (Keyrus/Teamtailor)
    texto = dialogo.first.inner_text()
    if re.search(r"privacidad|privacy|datos personales|data|consent|t[eé]rminos|terms|cookies", texto, re.I):
        for b in dialogo.first.locator("button").all():
            t = (b.inner_text() or "").strip()
            if ACEPTAR.match(t) and not ENVIAR.search(t):
                b.click()
                pagina.wait_for_timeout(1000)
                print(f"  (Acepté la ventana '{texto.strip().splitlines()[0][:50]}' con '{t}': consentimiento de datos = Sí)")
                return "aceptada"
    return "otra"


def llenar_y_verificar(pagina, c, v, archivos, reintento=False):
    # Llena un campo con el valor que decidió Claude, lo relee y muestra OK / !!.
    # Devuelve cómo le fue (para la hoja de respuestas y la alerta): estado ok / error / vacio / preguntar
    r = {"etiqueta": c["etiqueta"], "tipo": c["tipo"], "obligatorio": c["obligatorio"], "opciones": c["opciones"],
         "valor": v.valor if v else "", "nota": v.nota if v else ""}
    if not v or v.valor in ("", "PREGUNTAR"):
        marca = "?? PREGUNTAR" if v and v.valor == "PREGUNTAR" else "(vacío)"
        print(f"  {marca:<14} {c['etiqueta'][:60]}")
        return {**r, "estado": "preguntar" if v and v.valor == "PREGUNTAR" else "vacio"}
    actual = c.get("valor_actual", "")
    if c["tipo"] == "checkbox":  # el lector dice "marcado"/""; Claude dice "Sí"/"No"
        actual = "sí" if actual == "marcado" else "no"
        ya_esta = plano(actual) == plano(v.valor.replace("Si", "Sí").replace("si", "sí")) or (actual == "no" and v.valor.lower() in ("no", "false"))
    else:
        ya_esta = actual and plano(actual) == plano(v.valor)
    if ya_esta:  # ya tenía el valor correcto
        print(f"  OK  {c['etiqueta'][:45]:<45} = {v.valor[:40]:<40} (ya estaba)")
        return {**r, "estado": "ok"}
    try:
        atender_dialogo(pagina)  # por si quedó una abierta
        llenar_campo(pagina, c, v.valor, archivos)
        pagina.wait_for_timeout(300)
        if atender_dialogo(pagina) == "otra":
            print("  !! Se abrió una ventana emergente que no sé atender: revísala en el navegador")
        marco = marco_de(pagina, c)
        if c["tipo"] == "file":
            # Muchos portales reemplazan el input por el nombre del archivo: se busca en la página
            nombre = archivos[v.valor].split("/")[-1]
            try:
                marco.get_by_text(nombre).first.wait_for(timeout=5000)  # la subida tarda un momento
                leido = nombre
            except Exception:
                leido = marco.evaluate(JS_RELEER, c["id"])
            ok = "OK " if leido == nombre else "!! "
        elif c["tipo"] == "checkbox":
            leido = marco.evaluate(JS_RELEER, c["id"])
            ok = "OK " if leido == "marcado" or v.valor.lower() in ("no", "false") else "!! "
        elif c["tipo"] in ("radio", "botones", "checkboxes"):
            if c["tipo"] == "botones":
                leido = marco.evaluate(JS_RELEER, c["id"])
            else:  # las opciones marcadas, según sus marcas cN-k
                marcadas = marco.evaluate(JS_MARCADAS, c["id"])
                leido = " | ".join(c["opciones"][k] for k in marcadas)
            ok = "OK " if sorted(plano(x) for x in leido.split(" | ")) == sorted(plano(x) for x in v.valor.split(" | ")) else "!! "
        elif c["tipo"] == "fecha":
            # El botón muestra la fecha en su propio formato ("10/03/1998", "10 mar 1998"...): año y día deben estar
            leido = marco.evaluate(JS_RELEER, c["id"])
            anio, _, dia = v.valor.strip().split("-")
            numeros = re.findall(r"\d+", leido)
            ok = "OK " if anio in numeros and str(int(dia)) in [str(int(n)) for n in numeros] else "!! "
        elif c["tipo"] == "buscador":
            # Exacta: buscar "Social Media" puede dejar "Other Social Media"
            leido = marco.evaluate(JS_RELEER, c["id"])
            ok = "OK " if plano(v.valor) in [plano(x) for x in leido.split(" | ")] else "!! "
        else:
            # Comparación en ambos sentidos: "Colombia +57" puede mostrarse solo como "+57"
            leido = marco.evaluate(JS_RELEER, c["id"])
            ok = "OK " if leido and (plano(v.valor) in plano(leido) or plano(leido) in plano(v.valor)) else "!! "
            if re.fullmatch(r"[\d.,\s]+", v.valor.strip()):
                # Números: los dígitos deben ser iguales ("6.00" no es "6.000.000"; "6,500,000.00" sí es "6500000")
                digitos = lambda t: re.sub(r"\D", "", re.sub(r"[.,]0{1,2}$", "", t.strip()))
                ok = "OK " if digitos(leido) == digitos(v.valor) else "!! "
    except Exception as error:
        ok, leido = "!! ", f"ERROR: {str(error).splitlines()[0][:80]}"
    if ok.startswith("!!") and not reintento and c["tipo"] != "file":
        # Un segundo intento (la página pudo estar ocupada, p. ej. procesando el CV recién subido)
        pagina.wait_for_timeout(1500)
        print(f"  (reintento: {c['etiqueta'][:50]})")
        return llenar_y_verificar(pagina, c, v, archivos, reintento=True)
    if CONFIDENCIALES.search(v.valor):
        ok, v.nota = "!! ", "MENCIONA UN CLIENTE CONFIDENCIAL DE TP: corrígelo antes de enviar"
    nota = f"   <- {v.nota}" if v.nota else ""
    print(f"  {ok} {c['etiqueta'][:45]:<45} = {v.valor[:40]:<40} [{v.fuente}] leído: {leido[:30]}{nota}")
    return {**r, "nota": v.nota, "estado": "ok" if ok.startswith("OK") else "error"}


def llenar_pagina(pagina, ev, respuestas, archivos, carpeta):
    # Llena el formulario que está abierto. Devuelve (preguntas para Diego, cover letter o "", resultado por campo).
    # Rondas: al responder, algunos formularios muestran preguntas nuevas (Spotify: el género aparece
    # después de escoger el país). Se relee y se llenan solo los campos que no estaban.
    hechos, preguntas, carta, resultados = set(), [], "", []
    for ronda in range(3):
        # Ya hecho = misma llave, o mismo tipo + etiqueta (hay portales que le cambian el id al campo al re-dibujarlo)
        campos = [c for c in leer_campos(pagina, saltar=hechos)
                  if llave(c) not in hechos and (c["tipo"], "etiqueta", c["etiqueta"]) not in hechos]
        if not campos:
            break
        hechos |= {llave(c) for c in campos} | {(c["tipo"], "etiqueta", c["etiqueta"]) for c in campos}
        # Las contraseñas las pone el agente (la del portal, guardada en Windows); Claude no las ve
        claves = [c for c in campos if c["tipo"] == "password"]
        campos = [c for c in campos if c["tipo"] != "password"]
        if claves:
            resultados += llenar_contrasenas(pagina, claves)
        if not campos:
            continue
        if ronda == 0:
            print(f"{len(campos)} campos encontrados. Claude decide qué va en cada uno...")
        else:
            print(f"\n{len(campos)} campos nuevos aparecieron al llenar. Claude decide esos...")
        decision = decidir(campos, ev, respuestas)
        valores = {v.id: v for v in decision.campos}

        if decision.carta_presentacion and not carta:
            carta = decision.carta_presentacion
            archivos["CARTA"] = f"{carpeta}/Carta_Diego_Londono.pdf"
            carta_a_pdf(pagina.context, carta, archivos["CARTA"])

        print()
        for c in campos:
            resultados.append(llenar_y_verificar(pagina, c, valores.get(c["id"]), archivos))
        preguntas += decision.preguntas_para_diego
        pagina.wait_for_timeout(1000)
    return preguntas, carta, resultados


def hoja_de_respuestas(ruta, ev, archivos, resultados, preguntas, problemas):
    # Para que Diego aplique a mano si el agente no pudo terminar: todo listo para copiar y pegar.
    # 1) lo que pidió este formulario (si se alcanzó a leer), 2) sus datos estándar, 3) "sobre mí" del CV de la oferta
    import os
    v = ev["vacante"]
    carpeta = os.path.dirname(archivos["CV"])
    lineas = [f"# Hoja de respuestas: {v.get('title', '')} — {v.get('company_name', '')}", "",
              f"- **Postúlate aquí:** {ev['link']}",
              f"- **CV para subir:** {os.path.abspath(archivos['CV'])}"]
    if "CARTA" in archivos:
        lineas.append(f"- **Cover letter:** {os.path.abspath(archivos['CARTA'])}")
    if problemas:
        lineas += ["", "## Por qué te toca a ti"] + [f"- {p}" for p in problemas]
    if preguntas:
        lineas += ["", "## Preguntas que el agente no supo responder"] + [f"- {q}" for q in preguntas]
    if resultados:
        lineas += ["", "## 1. Lo que pide este formulario (pregunta → qué poner)", ""]
        for r in resultados:
            marca = {"ok": "", "error": " — el agente no pudo llenarlo", "vacio": " — (déjalo vacío)",
                     "preguntar": " — ?? decide tú"}[r["estado"]]
            lineas.append(f"**{r['etiqueta']}**{' *' if r['obligatorio'] else ''}{marca}")
            if r["valor"] and r["valor"] != "PREGUNTAR":
                valor = os.path.abspath(archivos[r["valor"]]) if r["tipo"] == "file" and r["valor"] in archivos else r["valor"]
                lineas.append(f"```\n{valor}\n```")
            if r["nota"]:
                lineas.append(f"_Nota: {r['nota']}_")
            lineas.append("")
    lineas += datos_para_copiar(carpeta)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write("\n".join(lineas))


def datos_para_copiar(carpeta):
    # Secciones 2 y 3 de la hoja: datos estándar de Diego y el "sobre mí" del CV de la oferta.
    # Sirven aunque el formulario no se haya podido leer (p. ej. por CAPTCHA)
    import os
    with open("respuestas.json", encoding="utf-8") as f:
        fijas = json.load(f)
    lineas = ["", "## 2. Tus datos (para cualquier otra pregunta)", ""]
    for clave, valor in fijas.items():
        if clave.startswith("_") or clave in ("cover_letter", "aspiracion_salarial_nota"):
            continue
        if isinstance(valor, dict):
            valor = "; ".join(f"{k}: {x}" for k, x in valor.items() if not k.startswith("_"))
        # "12345 (explicación…)" -> se copia solo "12345"; la explicación va como nota
        m = re.match(r"^(.+?)\s*\((.+)\)\s*$", valor)
        dato, nota = (m.group(1), m.group(2)) if m else (valor, "")
        lineas.append(f"**{clave.replace('_', ' ').capitalize()}**\n```\n{dato}\n```" + (f"\n_{nota}_" if nota else ""))
    if os.path.exists(f"{carpeta}/contenido.json"):
        with open(f"{carpeta}/contenido.json", encoding="utf-8") as f:
            cv = json.load(f)
        lineas += ["", "## 3. Sobre mí (resumen del CV de esta oferta, para preguntas abiertas)", "",
                   f"```\n{cv['resumen']}\n```"]
    return lineas


# Botón que lleva de la página de la oferta al formulario. Nunca uno de enviar.
# (Teamtailor —Keyrus— llama "Enviar solicitud" al botón que ABRE el formulario. Solo se sigue en una página
# sin formulario, donde no hay nada que enviar)
BOTON_POSTULAR = re.compile(r"^\s*(postularse|post[uú]late|postular(me)?|aplicar( ahora)?|aplica ahora|apply( now)?|"
                            r"apply for this (job|position)( online)?|apply online|i'?m interested|me interesa|"
                            r"enviar solicitud)\s*$", re.I)
ENVIAR = re.compile(r"submit|enviar|send", re.I)


def es_correo(campo):
    return campo["tipo"] == "email" or bool(re.search(r"e-?mail|correo", campo["etiqueta"] + " " + campo["nombre"], re.I))


def abrir_formulario(pagina, url):
    # Abre el link; si cae en la página de la oferta (no en el formulario), sigue el botón "Postularse/Apply"
    pagina.goto(url, wait_until="domcontentloaded")
    try:
        pagina.wait_for_load_state("networkidle", timeout=10000)  # algunos portales nunca quedan "quietos"
    except Exception:
        pass
    pagina.wait_for_timeout(2000)
    aceptar_cookies(pagina)  # el aviso de cookies tapa la página y bloquea los clics
    campos = []
    for marco in pagina.frames:  # lectura rápida (sin abrir listas) solo para contar
        try:
            campos += marco.evaluate(JS_LEER)
        except Exception:
            pass
    # Un formulario de postulación siempre pide el correo; la página de la oferta (con buscadores, etc.) no
    if any(es_correo(c) for c in campos):
        return
    # (en todos los marcos: iCIMS —Accion— pone la oferta y su botón dentro de un iframe)
    for el in [e for marco in pagina.frames for e in marco.locator("a, button").all()]:
        try:
            texto = (el.inner_text(timeout=500) or "").strip()
        except Exception:
            continue
        # Aquí la página no tiene formulario (no hay campo de correo): ningún botón puede enviar una postulación
        if BOTON_POSTULAR.match(texto) and el.is_visible():
            href = el.get_attribute("href")
            print(f"  La página es la oferta: sigo el botón '{texto}'")
            if href and href.startswith("http"):
                pagina.goto(href, wait_until="domcontentloaded")
            else:
                el.click()
            try:
                pagina.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass
            pagina.wait_for_timeout(2500)
            aceptar_cookies(pagina)  # la página del formulario puede traer otro aviso
            return


def carta_a_pdf(navegador, texto, ruta):
    # Chrome solo hace PDF en modo oculto, y el navegador del formulario es visible: se hace en un proceso aparte
    import subprocess
    import tempfile
    parrafos = "".join(f"<p>{p}</p>" for p in texto.split("\n") if p.strip())
    html = (f"<html><head><meta charset='utf-8'></head><body style='font-family:Calibri,Arial;font-size:11pt;"
            f"line-height:1.4;font-variant-ligatures:none'><p><b>Diego Alejandro Londoño Bonilla</b></p>{parrafos}</body></html>")
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
        f.write(html)
    codigo = ("import sys, pathlib\nfrom playwright.sync_api import sync_playwright\n"
              "with sync_playwright() as p:\n    b = p.chromium.launch(); pg = b.new_page()\n"
              "    pg.goto(pathlib.Path(sys.argv[1]).as_uri())\n"
              "    pg.pdf(path=sys.argv[2], format='Letter', margin={'top': '1in', 'bottom': '1in', 'left': '1in', 'right': '1in'})\n"
              "    b.close()\n")
    subprocess.run([sys.executable, "-c", codigo, f.name, ruta], check=True)


def carpeta_de(clave):
    return "cvs/" + re.sub(r"[^a-z0-9]+", "-", clave).strip("-")


def preparar_cv(clave, ev):
    # Siempre se postula con un CV hecho para ESTA oferta: si no existe, se genera.
    # (Antes de abrir el navegador del formulario: crear_pdf usa su propio navegador oculto)
    import os
    if clave is None:  # modo prueba: cualquier CV ya generado
        import glob
        hechos = sorted(glob.glob("cvs/*/contenido.json"))
        if not hechos:
            raise SystemExit("Modo prueba: no hay ningún CV generado en cvs/ todavía")
        carpeta = os.path.dirname(hechos[0]).replace("\\", "/")
    else:
        carpeta = carpeta_de(clave)
    if not os.path.exists(f"{carpeta}/contenido.json"):
        # Siempre se postula con un CV hecho para ESTA oferta: si no existe, se genera ahora
        from generar_cv import generar
        print("Esta vacante no tiene CV: lo genero con Claude...")
        cv, _ = generar(ev)
        os.makedirs(carpeta, exist_ok=True)
        with open(f"{carpeta}/contenido.json", "w", encoding="utf-8") as f:
            json.dump(cv.model_dump(), f, ensure_ascii=False, indent=2)
        print(f"  Notas del CV: {cv.notas_para_diego}")
    pdfs = [p for p in os.listdir(carpeta) if p.startswith("CV_") and p.endswith(".pdf")]
    if not pdfs:
        from crear_pdf import crear_pdf
        pdfs = [os.path.basename(crear_pdf(carpeta))]
        print(f"  PDF: {carpeta}/{pdfs[0]}")
    return carpeta, {"CV": f"{carpeta}/{pdfs[0]}"}


# ---------- Portales con cuenta y formularios de varios pasos (método genérico) ----------

def dominio_base(url):
    # "careers.rappi.com" -> "rappi.com"; "empleos.empresa.com.co" -> "empresa.com.co"
    from urllib.parse import urlparse
    partes = urlparse(url).netloc.replace("www.", "").split(".")
    corte = 3 if len(partes) >= 3 and len(partes[-1]) == 2 and partes[-2] in ("com", "co", "org", "net", "gov", "edu") else 2
    return ".".join(partes[-corte:])


def portal_de(url):
    # Llave de la cuenta: el dominio, y la empresa si el link la trae (SuccessFactors y otros sistemas los
    # comparten muchas empresas, pero cada una tiene su propia cuenta)
    from urllib.parse import urlparse, parse_qs
    q = parse_qs(urlparse(url).query)
    empresa = (q.get("company") or q.get("companyId") or q.get("company_id") or [""])[0]
    return "web:" + dominio_base(url) + (f"/{empresa}" if empresa else "")


CLAVES_NUEVAS = {}  # portal -> contraseña generada que aún no se guarda (hasta que el registro avance)


def llenar_contrasenas(pagina, campos):
    # Cuentas en portales (decisión de Diego): una contraseña generada POR PORTAL, guardada en el Administrador de
    # credenciales de Windows. Claude no la ve ni la decide. Si ya existe (cuenta creada antes), se usa para entrar.
    # Una nueva solo se guarda cuando el registro avanza (guardar_claves_nuevas): si el registro falla, no queda
    # una contraseña de una cuenta que no existe
    from cuentas import contrasena, generar_contrasena
    portal = portal_de(pagina.url)
    guardada = contrasena(portal)
    clave = guardada or CLAVES_NUEVAS.setdefault(portal, generar_contrasena())
    # (para la hoja: una contraseña nueva NO queda guardada si el registro no se completa; Capgemini confundía)
    texto = ("(la contraseña guardada en Windows: la ves con python ver_contrasenas.py)" if guardada else
             "(contraseña nueva del agente: solo se guarda si la cuenta queda creada; si aplicas a mano, crea la tuya "
             "o, si ya tenías cuenta, usa 'Olvidé mi contraseña')")
    resultados = []
    for c in campos:
        el = marco_de(pagina, c).locator(f"[data-agente='{c['id']}']")
        el.fill(clave)
        ok = el.input_value() == clave
        print(f"  {'OK ' if ok else '!! '} {c['etiqueta'][:45]:<45} = (contraseña de {portal}{', guardada en Windows' if guardada else ', nueva'})")
        resultados.append({"etiqueta": c["etiqueta"], "tipo": "password", "obligatorio": c["obligatorio"], "opciones": [],
                           "valor": texto, "nota": "", "estado": "ok" if ok else "error"})
    return resultados


def guardar_claves_nuevas():
    import keyring
    from cuentas import SERVICIO
    for portal, clave in CLAVES_NUEVAS.items():
        keyring.set_password(SERVICIO, portal, clave)
        print(f"  (Cuenta creada en {portal}: contraseña guardada en Windows)")
    CLAVES_NUEVAS.clear()


REGISTRO = re.compile(r"^\s*(crear (una |mi )?cuenta|reg[ií]strate|registrarme|registrarse|sign up|create (an )?account|"
                      r"new (user|applicant|candidate)|nuevo (usuario|candidato)|(continue )?without resume)\s*$", re.I)


def preferir_registro(pagina):
    # Página de inicio de sesión (un solo campo de contraseña) de un portal donde Diego aún no tiene cuenta:
    # ir primero a "Crear cuenta / Regístrate"
    from cuentas import contrasena
    if contrasena(portal_de(pagina.url)) or pagina.locator("input[type=password]:visible").count() != 1:
        return False
    for el in pagina.locator("a, button, [role=button]").all():
        try:
            texto = (el.inner_text(timeout=300) or "").strip()
        except Exception:
            continue
        if REGISTRO.match(texto) and el.is_visible():
            print(f"  No hay cuenta en este portal: sigo '{texto}'")
            try:
                el.click(timeout=8000)
            except Exception:
                el.click(force=True)
            pagina.wait_for_load_state("domcontentloaded")
            pagina.wait_for_timeout(2500)
            aceptar_cookies(pagina)
            return True
    return False


SIGUIENTE = re.compile(r"^\s*(next|siguiente|continue|continuar|save and continue|guardar y continuar|"
                       r"create (an )?account|crear (una |mi )?cuenta|registrarme|registrarse|sign up|register|"
                       r"start application|comenzar|empezar)\s*$", re.I)
ENTRAR = re.compile(r"^\s*(sign in|log ?in|iniciar sesi[oó]n|ingresar|entrar)\s*$", re.I)


def boton_siguiente(pagina):
    # Botón para pasar al siguiente paso. "Iniciar sesión" solo si la página tiene contraseña
    # (si no, sería el enlace del encabezado y sacaría al agente de un formulario ya lleno)
    con_clave = any(m.locator("input[type=password]:visible").count() for m in pagina.frames)
    # (en todos los marcos: iCIMS pone el formulario dentro de un iframe)
    for el in [e for m in pagina.frames for e in m.locator("button, input[type=submit], [role=button]").all()]:
        try:
            texto = (el.inner_text(timeout=300) or el.get_attribute("value") or "").strip()
            if el.is_visible() and (SIGUIENTE.match(texto) or (con_clave and ENTRAR.match(texto))):
                return el, texto
        except Exception:
            continue
    return None, None


PIDE_VERIFICAR = re.compile(r"verify your (email|account)|verifica(r)? tu (correo|cuenta|email)|confirm your email|"
                            r"confirma tu correo|check your (email|inbox)|revisa tu (correo|bandeja)|"
                            r"we('ve| have) sent|te (hemos )?enviado|hemos enviado|verification code|"
                            r"c[oó]digo de verificaci[oó]n|\botp\b|one[- ]time (code|password)|\d-digit code", re.I)


def verificar_correo(pagina, desde):
    # Tras crear la cuenta, el portal pide confirmar el correo: con un código (se escribe aquí) o con un link (se abre)
    from leer_correo import esperar_codigo, esperar_link
    from enviar import JS_CAJAS_CODIGO
    nombre = dominio_base(pagina.url).split(".")[0]  # "rappi"
    vacias = pagina.locator("[data-agente-codigo]").all() if pagina.evaluate(JS_CAJAS_CODIGO) else []
    if vacias:
        print(f"  El portal pide un código: lo busco en Gmail (correos de '{nombre}', máx. 3 min)...")
        codigo, _ = esperar_codigo(desde, nombre)
        if not codigo:
            return False
        if len(vacias) > 1 and all(c.get_attribute("maxlength") == "1" for c in vacias[:len(codigo)]):
            for caja, letra in zip(vacias, codigo):
                caja.fill(letra)
        else:
            vacias[0].fill(codigo)
        # Confirmar con el botón del mismo formulario ("Verificar" en Rappi); si no hay, Enter en la caja
        zona = vacias[0].locator("xpath=ancestor::*[self::form or @role='dialog'][1]")
        b = zona.locator("button, input[type=submit]").filter(
            has_text=re.compile(r"verif|confirm|validar|continu|siguiente|next|submit|enviar", re.I)) if zona.count() else None
        if b is not None and b.count():
            b.first.click()
        else:
            vacias[-1].press("Enter")
        pagina.wait_for_load_state("domcontentloaded")
        pagina.wait_for_timeout(3000)
        return True
    print(f"  El portal pide confirmar el correo: busco el link en Gmail (correos de '{nombre}', máx. 3 min)...")
    link, _ = esperar_link(desde, nombre, nombre)
    if not link:
        return False
    pagina.goto(link, wait_until="domcontentloaded")
    pagina.wait_for_timeout(3000)
    return True


def huella(pagina):
    # Qué campos se ven (en todos los marcos): si no cambia tras dar "Siguiente", el paso no avanzó
    # (la URL sola no basta: en micro1 y otros el paso cambia sin cambiar la URL)
    campos = []
    for m in pagina.frames:
        try:
            campos += m.evaluate("() => [...document.querySelectorAll('input, select, textarea')]"
                                 ".filter(e => e.getBoundingClientRect().width > 0).map(e => e.type + ':' + (e.name || e.id))")
        except Exception:
            pass  # marco que se cerró o cambió mientras se leía
    return pagina.url, tuple(campos)


def postular_vacante(contexto, clave, ev, respuestas, carpeta, archivos, modo="manual"):
    # Llena el formulario de una vacante en una pestaña nueva y, según el modo:
    #   "auto": envía SOLO si todo quedó verificado (sin problemas ni preguntas); si no, alerta
    #   "manual": espera a que Diego envíe y diga si lo hizo
    #   "llenar": deja el formulario lleno y sigue (sin enviar)
    #   "prueba": como "llenar", sin guardar nada
    # Devuelve el estado nuevo de la vacante y deja en ev: estado, hoja, problemas (y fecha_aplicacion si se envió)
    from enviar import enviar
    pagina = contexto.new_page()
    preguntas, carta, resultados, problemas = [], "", [], []
    try:
        if "myworkdayjobs.com" in ev["link"]:  # Workday: cuenta + varios pasos, adaptador propio
            from workday import postular_workday
            print(f"Workday: {ev['link']}")
            preguntas, fin = postular_workday(pagina, ev["link"], ev, respuestas, archivos, carpeta)
            if fin != "review":
                problemas.append(f"Workday se detuvo antes de Review ({fin})")
        else:
            # Un campo bloqueado (deshabilitado, tapado) esperaba 30 s por intento, con reintento: varios campos
            # así dejaban la ventana quieta minutos (Lumenalta 2026-11-02: 6 min). Se rinde a los 10 s.
            pagina.set_default_timeout(10000)
            pagina.set_default_navigation_timeout(30000)
            print(f"Abriendo {url_formulario(ev['link'])}")
            abrir_formulario(pagina, url_formulario(ev["link"]))
            from enviar import pide_captcha
            # Pasos: llenar la página; si hay "Siguiente / Crear cuenta / Iniciar sesión", seguir (hasta 8 páginas).
            # Termina en la página final (la del botón de enviar), que se envía más abajo
            pasos_vistos = set()  # (página, botón) ya dados: si se repiten, el portal devolvió al mismo paso
            for paso in range(8):
                if pide_captcha(pagina):
                    raise RuntimeError("el portal pide un CAPTCHA (\"no soy un robot\"): no se puede automatizar")
                preferir_registro(pagina)
                p, c, r = llenar_pagina(pagina, ev, respuestas, archivos, carpeta)
                preguntas, carta, resultados = preguntas + p, carta or c, resultados + r
                if any(x["estado"] in ("error", "preguntar") or (x["estado"] == "vacio" and x["obligatorio"]) for x in r):
                    break  # algo de esta página no quedó: no se sigue
                boton, texto = boton_siguiente(pagina)
                if not boton:
                    break
                if boton.is_disabled():
                    # (Rappi: "Registrarse" queda gris si falta un campo que el agente no vio; Accion: por un CAPTCHA)
                    if pide_captcha(pagina):
                        raise RuntimeError("el portal pide un CAPTCHA (\"no soy un robot\"): no se puede automatizar")
                    raise RuntimeError(f"el botón '{texto}' está deshabilitado: falta llenar algún campo que no detecté")
                print(f"\n  Paso {paso + 1} listo: sigo con '{texto}'")
                desde = time.time() - 30
                url_antes, claves_antes = pagina.url, pagina.locator("input[type=password]:visible").count()
                huella_antes = huella(pagina)
                if (huella_antes, texto) in pasos_vistos:
                    # (Rappi: login -> código -> de vuelta al login, 8 veces, mandando 8 correos)
                    raise RuntimeError(f"el paso '{texto}' se repite: el portal me devuelve a la misma página")
                pasos_vistos.add((huella_antes, texto))
                for intento in range(2):
                    try:
                        boton.click(timeout=8000)
                    except Exception:
                        boton.click(force=True)
                    pagina.wait_for_load_state("domcontentloaded")
                    pagina.wait_for_timeout(3000)
                    aceptar_cookies(pagina)
                    avanzo = pagina.url != url_antes or pagina.locator("input[type=password]:visible").count() < claves_antes
                    if avanzo or huella(pagina) != huella_antes or boton_siguiente(pagina)[1] != texto or intento:
                        break
                    # (Rappi: el clic no hace nada mientras el portal procesa el CV recién subido)
                    print("  (no avanzó: espero a que el portal termine y doy clic otra vez)")
                    pagina.wait_for_timeout(5000)
                    boton = boton_siguiente(pagina)[0]
                # El registro avanzó (cambió la página o desapareció el formulario de contraseña): ahora sí se guarda
                if CLAVES_NUEVAS and avanzo:
                    guardar_claves_nuevas()
                if not avanzo and pide_captcha(pagina):
                    raise RuntimeError("el portal pide un CAPTCHA para seguir (p. ej. al crear la cuenta): "
                                       "crea la cuenta una vez con: python cuenta_manual.py <link>")
                if not avanzo and huella(pagina) == huella_antes and boton_siguiente(pagina)[1] == texto:
                    # Mismo botón y misma página: el portal rechazó algo (antes repetía 8 veces, gastando a Claude)
                    errores = []  # primero las alertas del portal, luego los textos de error junto a los campos
                    for selector in ("[role=alert]:visible", "[aria-invalid=true] ~ *:visible, .error:visible, [class*=error]:visible"):
                        errores += [t.strip()[:120] for t in pagina.locator(selector).all_inner_texts()
                                    if t.strip() and t.strip()[:120] not in errores]
                    errores = errores[:4]
                    raise RuntimeError(f"'{texto}' no avanzó; el portal dice: {' / '.join(errores) or '(sin mensaje visible)'}")
                if PIDE_VERIFICAR.search(pagina.locator("body").inner_text()):
                    if not verificar_correo(pagina, desde):
                        raise RuntimeError("el portal pidió verificar el correo y no encontré el correo en Gmail")
                    if "/apply" not in pagina.url and not any(es_correo(x) for x in leer_campos(pagina)):
                        abrir_formulario(pagina, url_formulario(ev["link"]))  # tras confirmar el link, volver a la oferta
            # Si un campo se reintentó en otra ronda, vale el último intento
            ultimo = {(r["etiqueta"], r["tipo"]): r for r in resultados}
            resultados = list(ultimo.values())
            if not any(es_correo({**r, "nombre": ""}) and r["estado"] == "ok" for r in resultados):
                problemas.append("No encontré (o no pude llenar) el formulario: no hay campo de correo. "
                                 "Puede pedir cuenta, CAPTCHA o ser otro flujo")
            problemas += [f"{r['etiqueta'][:80]}: {'no se pudo llenar' if r['estado'] == 'error' else 'hay que preguntarte'}"
                          for r in resultados if r["estado"] in ("error", "preguntar")]
            problemas += [f"{r['etiqueta'][:80]}: obligatorio y quedó vacío"
                          for r in resultados if r["estado"] == "vacio" and r["obligatorio"]]
    except (Exception, SystemExit) as error:  # una vacante que falla no debe tumbar el flujo del día
        problemas.append(f"El llenado falló: {str(error).splitlines()[0][:150]}")

    for pregunta in preguntas:
        print(f"\n  Pregunta para Diego: {pregunta}")
    if carta:
        print(f"\n  Cover letter generada en {archivos['CARTA']}: revísala.")
        if CONFIDENCIALES.search(carta):
            print("  !! La cover letter menciona un cliente confidencial de TP: corrígela antes de enviar.")

    pantallazo = "prueba_formulario.png" if clave is None else f"{carpeta}/formulario.png"
    pagina.screenshot(path=pantallazo, full_page=True)
    print(f"\nPantallazo: {pantallazo}")
    if preguntas and not problemas:
        problemas.append("Claude dejó preguntas para ti (ver abajo)")
    ev["estado"] = "aplicar_manual_diego" if problemas else "formulario_llenado"

    if modo == "auto" and not problemas:
        # Candados cumplidos: todo verificado, sin preguntas, sin clientes confidenciales, sin CAPTCHA (lo revisa enviar)
        empresa = ev.get("empresa") or ev["vacante"].get("company_name", "")
        try:
            resultado, detalle = enviar(pagina, empresa)
        except Exception as error:  # (Rappi: el clic se quedó esperando un botón tapado por la ventana)
            resultado, detalle = "no_enviada", f"falló el clic de enviar: {str(error).splitlines()[0][:120]}"
        if resultado != "enviada" and "errores" in detalle:
            # El portal marcó campos al enviar (Mercado Libre: "selecciona un Estado"): releer, corregir y reenviar UNA vez
            print(f"  El portal marcó errores al enviar ({detalle[:120]}): corrijo y reenvío")
            p, c, r = llenar_pagina(pagina, ev, respuestas, archivos, carpeta)
            if not p and not any(x["estado"] in ("error", "preguntar") for x in r):
                resultado, detalle = enviar(pagina, empresa)
        if resultado == "enviada":
            ev["estado"], ev["fecha_aplicacion"] = "aplicada", date.today().isoformat()
            print(f"  ENVIADA ✔ (confirmación: '{detalle}')")
            pagina.screenshot(path=pantallazo.replace(".png", "_enviada.png"), full_page=True)
        else:
            problemas.append(f"No se envió: {detalle}")
            ev["estado"] = "aplicar_manual_diego"
            pagina.screenshot(path=pantallazo.replace(".png", "_tras_enviar.png"), full_page=True)  # qué mostró el portal

    hoja = "prueba_hoja_respuestas.md" if clave is None else f"{carpeta}/hoja_respuestas.md"
    hoja_de_respuestas(hoja, ev, archivos, resultados, preguntas, problemas)
    print(f"Hoja de respuestas: {hoja}")
    ev["hoja"], ev["problemas"] = hoja, problemas
    if problemas:
        print("\n>>> ALERTA: el agente no pudo dejar todo listo. Aplica tú con la hoja de respuestas:")
        for pr in problemas:
            print(f"    - {pr}")

    if modo == "manual":
        print("\nEl formulario NO se ha enviado." + (" Faltan cosas (ver ALERTA)." if problemas else " Está lleno."))
        print("Revisa el navegador, corrige lo que haga falta y presiona Enviar tú mismo.")
        if input("¿Lo enviaste? (s/n): ").strip().lower() == "s":
            ev["estado"], ev["fecha_aplicacion"] = "aplicada", date.today().isoformat()
    pagina.close()
    return ev["estado"]


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        raise SystemExit("Uso: python llenar_formulario.py <parte del nombre de la empresa> [--enviar | --no-esperar]\n"
                         "      python llenar_formulario.py prueba <url>   (llena con el CV de Artefact, no guarda nada)")
    modo = "prueba" if args[0] == "prueba" else "auto" if "--enviar" in sys.argv else \
           "llenar" if "--no-esperar" in sys.argv else "manual"

    with open("evaluaciones.json", encoding="utf-8") as f:
        evaluaciones = json.load(f)
    if modo == "prueba":
        clave, ev = None, {"link": args[1], "vacante": {"title": "(prueba de formulario)", "company_name": "", "description": ""}}
    else:
        clave, ev = next(((k, e) for k, e in evaluaciones.items() if args[0].lower() in k), (None, None))
        if not ev or not ev.get("link"):
            raise SystemExit("No encontré esa vacante, o no tiene link resuelto")
    with open("respuestas.json", encoding="utf-8") as f:
        respuestas = json.load(f)

    carpeta, archivos = preparar_cv(clave, ev)
    with sync_playwright() as p:
        # Perfil persistente: guarda sesiones (útil para portales con cuenta)
        contexto = p.chromium.launch_persistent_context("perfil_navegador", headless=False,
                                                        viewport={"width": 1280, "height": 900})
        postular_vacante(contexto, clave, ev, respuestas, carpeta, archivos, modo)
        contexto.close()

    if clave is None:
        print("Prueba terminada (no se guardó nada).")
        sys.exit()
    with open("evaluaciones.json", "w", encoding="utf-8") as f:
        json.dump(evaluaciones, f, ensure_ascii=False, indent=2)
    print(f"Estado de la vacante: {ev['estado']}")
    from registrar_excel import registrar_segun_estado, ARCHIVO
    if registrar_segun_estado(clave, ev):
        print(f"Registrada en {ARCHIVO}")
