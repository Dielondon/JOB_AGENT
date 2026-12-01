import re
import time

# Envío automático (decisión de Diego 2026-10-27), con candados:
# solo se llama si todo quedó verificado; CAPTCHA o algo raro -> no se da por enviada y queda alerta.

BOTON_ENVIAR = re.compile(r"^\s*(submit( your)?( application)?|send( application)?|enviar( mi)?( solicitud| postulaci[oó]n| aplicaci[oó]n| candidatura)?|"
                          r"postular(me)?|apply|apply now|complete application|finalizar( postulaci[oó]n)?)\s*$", re.I)
CONFIRMACION = re.compile(r"thank(s| you) for (applying|your (application|interest))|application (has been |was )?(submitted|received)|"
                          r"we('ve| have) received your application|successfully (submitted|applied)|congratulations|"
                          r"gracias por (postularte|aplicar|tu (postulaci[oó]n|inter[eé]s|solicitud))|hemos recibido tu|"
                          r"(postulaci[oó]n|solicitud|aplicaci[oó]n) (fue |ha sido )?(enviada|recibida|registrada|completada)|"
                          r"registramos tu (aplicaci[oó]n|postulaci[oó]n)|thanks for (applying|your application)|"
                          r"application (complete|completed|sent)|your application has been (sent|submitted|received)", re.I)
PIDE_CODIGO = re.compile(r"security code|verification code|c[oó]digo de (seguridad|verificaci[oó]n)", re.I)


def captcha_visible(pagina):
    # Los reCAPTCHA invisibles siempre están; lo que bloquea es el desafío visible (imágenes, "no soy un robot")
    # (Ashby y Lever cargan los marcos del CAPTCHA de antemano, ocultos con visibility:hidden o en y=-9999)
    for marco in pagina.frames[1:]:
        if re.search(r"recaptcha/.*/bframe|hcaptcha\.com|arkoselabs|funcaptcha|challenges\.cloudflare\.com|captcha-delivery|datadome",
                     marco.url, re.I):
            try:
                el = marco.frame_element()
                caja = el.bounding_box()
                # (el de Cloudflare es bajito: ~300x65)
                if el.is_visible() and caja and caja["width"] > 100 and caja["height"] > 50 and caja["y"] >= 0:
                    return True
            except Exception:
                pass
    return False


# Páginas enteras de "demuestra que no eres un robot" (Cloudflare en Indeed/BairesDev, DataDome en SmartRecruiters)
TEXTO_CAPTCHA = re.compile(r"verifi\w+ que es un ser humano|verify you are human|are you a robot|no a un robot|not a robot|"
                           r"desliza hacia la derecha|slide (right|to verify)|comprobando si (eres|es) humano|"
                           r"the captcha is required|el captcha es obligatorio|complete the captcha", re.I)


def pide_captcha(pagina):
    try:
        return captcha_visible(pagina) or bool(TEXTO_CAPTCHA.search(pagina.locator("body").inner_text(timeout=3000)))
    except Exception:
        return captcha_visible(pagina)


def boton_enviar(pagina):
    if pagina.locator("[data-automation-id=progressBarActiveStep]").count():  # Workday: Submit en Review
        b = pagina.locator("[data-automation-id=pageFooterNextButton]")
        return b.first if b.count() and re.search(r"submit|enviar", b.first.inner_text(), re.I) else None
    candidatos = []
    for marco in pagina.frames:
        for el in marco.locator("button, input[type=submit], [role=button]").all():
            try:
                if not el.is_visible():
                    continue
                texto = (el.inner_text(timeout=500) or el.get_attribute("value") or "").strip()
                if not BOTON_ENVIAR.match(texto):
                    # Rappi: el botón trae escondidos "Enviando... / Postulación enviada"; su aria-label es el texto real
                    texto = (el.get_attribute("aria-label") or "").strip()
            except Exception:
                continue
            if BOTON_ENVIAR.match(texto):
                # Primero los que están en el mismo formulario/ventana que los campos llenados (Keyrus: hay otro
                # "Enviar solicitud" en la página de atrás); luego los que dicen enviar/submit; "apply" al final
                junto = el.evaluate("e => !!(e.closest('form, [role=dialog]') || {querySelector: () => null}).querySelector('[data-agente]')")
                fuerte = re.search(r"submit|send|enviar|finalizar|complete", texto, re.I)
                candidatos.append(((0 if junto else 2) + (0 if fuerte else 1), el, texto))
    candidatos.sort(key=lambda c: c[0])
    return candidatos[0][1] if candidatos else None


# Marca las cajas del código. Primero un grupo de cajitas de 1 carácter (Greenhouse: 8); si no, la caja cuya
# etiqueta diga código/OTP. (Buscar "cerca del texto" fallaba: el código terminó en el campo Website de Encora)
JS_CAJAS_CODIGO = r"""
() => {
  const util = i => i.getBoundingClientRect().width && !i.value &&
                    !['hidden', 'checkbox', 'radio', 'file', 'submit', 'email', 'password', 'url'].includes(i.type);
  const ins = [...document.querySelectorAll('input')].filter(util);
  let cajas = ins.filter(i => i.maxLength === 1);
  if (cajas.length < 4) {
    const re = /code|c[oó]digo|otp|one[- ]time|verif/i;
    const etq = i => [i.getAttribute('aria-label'), i.placeholder, i.name, i.id, i.autocomplete,
                      i.id && (document.querySelector(`label[for="${CSS.escape(i.id)}"]`) || {}).innerText].join(' ');
    cajas = ins.filter(i => re.test(etq(i))).slice(0, 1);
  }
  cajas.forEach((c, n) => c.setAttribute('data-agente-codigo', n));
  return cajas.length;
}
"""


def ingresar_codigo(pagina, desde):
    # Greenhouse y otros: tras enviar piden un código que llega al correo
    from leer_correo import esperar_codigo
    print("  El portal pide un código de verificación: lo busco en Gmail (máx. 3 min)...")
    codigo, correo = esperar_codigo(desde, "(code OR código OR verification OR verificación OR security)")
    if not codigo:
        return False
    print(f"  Código encontrado en '{correo['asunto'][:60]}'")
    if not pagina.evaluate(JS_CAJAS_CODIGO):
        return False
    cajas = pagina.locator("[data-agente-codigo]").all()
    if len(cajas) > 1 and all(c.get_attribute("maxlength") == "1" for c in cajas[:len(codigo)]):
        for caja, letra in zip(cajas, codigo):  # una caja por carácter
            caja.fill(letra)
    else:
        cajas[0].fill(codigo)
    # Confirmar con el botón de la misma ventanita del código; si no, Enter en la caja
    zona = cajas[0].locator("xpath=ancestor::*[self::form or @role='dialog'][1]")
    boton = zona.locator("button, input[type=submit]").filter(
        has_text=re.compile(r"submit|verify|verificar|enviar|confirm|continu", re.I)) if zona.count() else None
    if boton is not None and boton.count():
        boton.first.click(force=True)
    else:
        cajas[-1].press("Enter")
    return True


def confirmacion_por_correo(desde, empresa, espera=60):
    # Si la página no muestra un "gracias" reconocible, la prueba es el correo de la empresa
    # (Mercado Libre: "Registramos tu aplicación para Mercado Libre :)")
    from leer_correo import correos
    palabra = re.sub(r"[^a-z0-9 ]", " ", empresa.lower()).split()[0] if empresa else ""
    limite = time.time() + espera
    while time.time() < limite:
        for c in correos(f"in:anywhere after:{int(desde)} {palabra}", 5):
            if re.search(r"aplicaci[oó]n|postulaci[oó]n|solicitud|application|applying|gracias|thank|recibimos|received",
                         c["asunto"] + " " + c["texto"][:500], re.I) and not PIDE_CODIGO.search(c["asunto"]):
                return c["asunto"]
        time.sleep(10)
    return None


def enviar(pagina, empresa=""):
    # Devuelve ("enviada", detalle) o ("no_enviada", motivo)
    if captcha_visible(pagina):
        return "no_enviada", "hay un CAPTCHA visible"
    b = boton_enviar(pagina)
    if not b:
        return "no_enviada", "no encontré el botón de enviar"
    texto = (b.get_attribute("aria-label") or b.inner_text() or "").strip()
    print(f"  Enviando (botón '{texto}')...")
    desde = time.time() - 30
    # Frases de confirmación que YA estaban antes del clic no cuentan (Rappi: el botón trae escondido
    # "Postulación enviada" desde antes de enviar)
    antes = len(list(CONFIRMACION.finditer(pagina.locator("body").inner_text())))
    b.click()
    codigo_ingresado = False
    for _ in range(45):
        pagina.wait_for_timeout(1000)
        cuerpo = pagina.locator("body").inner_text()
        confirmaciones = list(CONFIRMACION.finditer(cuerpo))
        if len(confirmaciones) > antes:
            return "enviada", confirmaciones[-1].group(0)
        if captcha_visible(pagina):
            return "no_enviada", "apareció un CAPTCHA al enviar"
        if PIDE_CODIGO.search(cuerpo) and not codigo_ingresado:
            codigo_ingresado = True
            if not ingresar_codigo(pagina, desde):
                return "no_enviada", "pidió un código de verificación y no lo encontré en Gmail"
    errores = [t.strip() for t in pagina.locator("[role=alert]:visible, .error:visible, [aria-invalid=true]").all_inner_texts() if t.strip()]
    if not errores:
        asunto = confirmacion_por_correo(desde, empresa)
        if asunto:
            return "enviada", f"correo de confirmación: '{asunto}'"
    return "no_enviada", "no vi la confirmación" + (f" (errores: {' / '.join(errores)[:200]})" if errores else "")
