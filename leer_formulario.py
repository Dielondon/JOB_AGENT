import sys
import json

from playwright.sync_api import sync_playwright

# Corre dentro de la página: encuentra los campos visibles, les pone una marca
# (data-agente) para encontrarlos después, y saca etiqueta, tipo y opciones.
JS_LEER = """
() => {
  const visible = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return (r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none')
           || el.type === 'file';  // los input file suelen estar ocultos detrás de un botón
  };
  const texto = el => (el ? el.innerText || el.textContent || '' : '').replace(/\\s+/g, ' ').trim();
  // Etiqueta "de verdad" (label, aria...); sin caer en el placeholder ("Start typing...")
  const etiquetaDirecta = el => {
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return texto(l); }
    const ids = el.getAttribute('aria-labelledby');
    if (ids) return ids.split(' ').map(i => texto(document.getElementById(i))).join(' ');
    const l = el.closest('label');
    if (l) {  // label que envuelve al campo: sin el texto del campo (si no, un select trae todas sus opciones)
      const copia = l.cloneNode(true);
      copia.querySelectorAll('select, textarea, input').forEach(x => x.remove());
      return texto(copia);
    }
    // El legend del grupo antes que el aria-label (Workday: la pregunta va en el legend y el botón dice " Select One Required")
    const fs = el.closest('fieldset'); if (fs && fs.querySelector('legend') && texto(fs.querySelector('legend'))) return texto(fs.querySelector('legend'));
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    return '';
  };
  const etiqueta = el => etiquetaDirecta(el) || el.placeholder || el.name || '';
  // Si la etiqueta es genérica ("Attach", vacía...), sube por los contenedores hasta encontrar un título,
  // sin pasar a un contenedor que ya tenga otros campos (si no, tomaría la etiqueta de otra pregunta)
  const GENERICAS = /^(attach|upload|adjuntar|subir|browse|choose file|seleccionar archivo)?\\*?$/i;
  const otrosCampos = (padre, el) => [...padre.querySelectorAll('input, textarea, select')].filter(o =>
      !el.contains(o) && o !== el && o.type !== 'hidden' && o.tabIndex !== -1 && !(o.name && o.name === el.name)).length;
  const etiquetaCompleta = el => {
    let lab = etiquetaDirecta(el);
    let padre = el.parentElement;
    for (let i = 0; i < 6 && GENERICAS.test(lab) && padre && !otrosCampos(padre, el); i++, padre = padre.parentElement) {
      const t = padre.querySelector('label, legend, h3, h4, [class*=label], [id*=label]');
      if (t && !GENERICAS.test(texto(t))) lab = texto(t);
    }
    return lab || el.placeholder || el.name || '';
  };
  // Grupo de radios / checkboxes: la pregunta está en el fieldset/grupo, no en la etiqueta de cada opción
  const grupoDe = el => el.closest('fieldset, [role=radiogroup], [role=group]');
  const preguntaGrupo = (g, opciones, hermanos) => {
    // Sube desde el grupo hasta encontrar texto que no sea de las opciones (Lever no usa fieldset),
    // sin pasar a un contenedor con campos de otra pregunta
    for (let c = g, i = 0; c && i < 5; c = c.parentElement, i++) {
      if ([...c.querySelectorAll('input, textarea, select')].some(o => !hermanos.includes(o) && o.type !== 'hidden' && o.tabIndex !== -1)) break;
      if (c.querySelector('legend') && texto(c.querySelector('legend'))) return texto(c.querySelector('legend'));
      const ids = c.getAttribute('aria-labelledby');
      if (ids) return ids.split(' ').map(i => texto(document.getElementById(i))).join(' ');
      if (c.getAttribute('aria-label')) return c.getAttribute('aria-label');
      let t = texto(c);
      for (const o of opciones) t = t.replace(o, '');
      if (t.trim()) return t.trim();
    }
    return '';
  };
  const ancestroComun = els => {
    let c = els[0].parentElement;
    while (c && !els.every(e => c.contains(e))) c = c.parentElement;
    return c;
  };
  // Obligatorio: required, aria-required, "*"/"✱" en el texto, o un título con clase "required" (Ashby pone el * con CSS)
  const esObligatorio = (el, lab) => {
    if (el.required || el.getAttribute('aria-required') === 'true' || /[*✱]/.test(lab)) return true;
    const l = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    if (l) return /required/i.test(l.className.toString());
    for (let p = el, i = 0; i < 4 && p; i++, p = p.parentElement) {
      const t = p.querySelector(':scope > label, :scope > legend');
      if (t) return /required/i.test(t.className.toString());
    }
    return false;
  };

  const encontrados = [];  // [elemento, campo], para ordenarlos como aparecen en la página
  const gruposVistos = new Set();
  // Listas que son botones: abren una lista (Workday) o una ventanita de opciones o un calendario (Rappi: País,
  // Nacionalidad, Fecha de nacimiento; aria-haspopup=dialog). Esas solo dentro de un formulario o con su <label for>,
  // para no confundirlas con botones de ayuda/compartir
  // [role=checkbox] / [role=switch] que no son input: casillas e interruptores "dibujados" (Rappi: aceptación legal,
  // "¿Tienes bono?"). Son una pregunta Sí/No cada uno: no se agrupan con otras casillas
  for (const el of document.querySelectorAll('input, textarea, select, [role=combobox], button[aria-haspopup=listbox], button[aria-haspopup=dialog], [role=checkbox]:not(input), [role=switch]:not(input)')) {
    const dibujada = /^(checkbox|switch)$/.test(el.getAttribute('role')) && el.tagName !== 'INPUT';
    if (el.getAttribute('aria-haspopup') === 'dialog' && !el.closest('form') &&
        !(el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`))) continue;
    // lista_boton: botón que abre una lista (Workday: Country). buscador: caja que busca y deja etiquetas (Workday: selectinput)
    let tipo = dibujada ? 'checkbox'
             : el.tagName === 'BUTTON' ? 'lista_boton'
             : el.getAttribute('data-uxi-widget-type') === 'selectinput' ? 'buscador'
             : el.getAttribute('role') === 'combobox' && el.tagName !== 'SELECT' ? 'combobox'
             : el.tagName === 'INPUT' ? (el.type || 'text') : el.tagName.toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search'].includes(tipo) || !visible(el)) continue;
    // Menús del encabezado (Workday: "Settings") no son campos del formulario
    if (tipo === 'lista_boton' && (el.closest('header, nav, [data-automation-id=header]') || !etiquetaDirecta(el))) continue;
    // Input de búsqueda metido dentro de otro combobox (el de afuera es el campo)
    if (el.tagName === 'INPUT' && el.getAttribute('role') === 'combobox' && el.parentElement.closest('[role=combobox]')) continue;
    // Inputs ocultos que algunas librerías usan solo para validar (no son campos reales)
    if (tipo !== 'file' && (el.getAttribute('aria-hidden') === 'true' || el.tabIndex === -1)) continue;
    // Trampas anti-bots ("honeypot"): campos que una persona no ve; si se llenan, el portal marca al candidato como bot
    if (/beecatcher|honeypot/i.test(el.getAttribute('data-automation-id') || el.name || el.id || '')) continue;

    let opciones = [], lab = null, valor = el.value || '', marca = el, hermanos = [];
    if (tipo === 'select') opciones = [...el.options].map(o => o.text.trim()).filter(Boolean);
    if (dibujada) valor = el.getAttribute('aria-checked') === 'true' ? 'marcado' : '';
    else if (tipo === 'radio' || tipo === 'checkbox') {
      // Las opciones de una pregunta: mismo name (Lever, HTML normal) o mismo fieldset/grupo (Ashby)
      const mismoNombre = el.name ? [...document.querySelectorAll(`input[type=${tipo}][name="${CSS.escape(el.name)}"]`)] : [];
      const g = grupoDe(el);
      hermanos = mismoNombre.length > 1 ? mismoNombre
               : g && g.querySelectorAll(`input[type=${tipo}]`).length > 1 ? [...g.querySelectorAll(`input[type=${tipo}]`)]
               : [el];
      if (tipo === 'radio' || hermanos.length > 1) {
        if (hermanos.some(h => gruposVistos.has(h))) continue;
        hermanos.forEach(h => gruposVistos.add(h));
        if (tipo === 'checkbox') tipo = 'checkboxes';  // varias casillas = una pregunta de selección múltiple
        opciones = hermanos.map(etiqueta);
        const cont = hermanos.length > 1 ? ancestroComun(hermanos) : (g || el.parentElement);
        lab = preguntaGrupo(cont, opciones, hermanos);
        marca = g || cont;
        // El "value" de un radio/checkbox es "on" y no dice nada: lo que importa es qué está marcado
        valor = hermanos.filter(h => h.checked).map(etiqueta).join(' | ');
      } else { valor = el.checked ? 'marcado' : ''; hermanos = []; }
    }
    if (tipo === 'lista_boton') valor = /^(select one|seleccion)/i.test(texto(el)) ? '' : texto(el);
    if (tipo === 'buscador') {  // lo ya elegido son las etiquetas ("Colombia (+57)") de su contenedor
      const cont = el.closest('[data-automation-id=multiSelectContainer]') || el.parentElement;
      valor = [...cont.querySelectorAll('[data-automation-id=selectedItem]')].map(texto).join(' | ');
    }
    lab = lab || etiquetaCompleta(el);
    // "Autofill from resume" (Ashby): si se le sube el CV, el portal re-llena el formulario y pisa lo puesto
    if (tipo === 'file' && /autofill|autocompletar|rellenar autom/i.test(lab)) continue;
    // Texto de ayuda del campo (McKinsey: "Please avoid using special characters or accents")
    const ayuda = (el.getAttribute('aria-describedby') || '').split(' ').filter(Boolean)
        .map(i => texto(document.getElementById(i))).join(' ').slice(0, 300);
    encontrados.push([el, {tipo, etiqueta: lab, nombre: el.name || el.id || '', ayuda,
      obligatorio: esObligatorio(marca, lab) || hermanos.some(h => h.required), opciones,
      valor_actual: tipo === 'file' ? '' : valor}, hermanos]);
  }

  // Preguntas Sí/No hechas con botones (Ashby: aria-pressed), sin input visible
  const contenedores = new Set([...document.querySelectorAll('button[aria-pressed]')].map(b => b.parentElement));
  for (const cont of contenedores) {
    const botones = [...cont.querySelectorAll(':scope > button[aria-pressed]')];
    if (botones.length < 2 || !visible(cont) || botones.some(b => texto(b).length > 40)) continue;
    const lab = etiquetaCompleta(cont);
    encontrados.push([cont, {tipo: 'botones', etiqueta: lab, nombre: '', obligatorio: esObligatorio(cont, lab),
      opciones: botones.map(texto), valor_actual: botones.filter(b => b.getAttribute('aria-pressed') === 'true').map(texto).join('')}]);
  }

  encontrados.sort((a, b) => a[0].compareDocumentPosition(b[0]) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
  return encontrados.map(([el, c, hermanos], i) => {
    // Radios y casillas: la marca va en el primer input del grupo; botones Sí/No: en su contenedor
    el.setAttribute('data-agente', 'c' + i);
    // Cada opción de un grupo lleva su propia marca (cN-k), para darle clic exacto a la opción k
    (hermanos || []).forEach((h, k) => h.setAttribute('data-agente-op', `c${i}-${k}`));
    return {id: 'c' + i, ...c};
  });
}
"""


def cerrar_lista(pagina, boton):
    # Solo si quedó algo abierto: un Escape de más cierra la ventana del formulario
    # (Rappi: "País de la vacante" es un botón que no abre nada; el Escape cerraba la postulación entera)
    try:
        expandido = boton.get_attribute("aria-expanded", timeout=1000)
    except Exception:
        expandido = None
    abierto = expandido == "true" or pagina.locator("[role=option]:visible, [role=grid]:visible, "
                                                     "[data-automation-id=promptOption]:visible").count() > 0
    if expandido == "false" and not abierto:
        return
    if abierto or expandido is None:
        pagina.keyboard.press("Escape")
        pagina.wait_for_timeout(200)
        if pagina.locator("[role=option]:visible, [role=grid]:visible, [data-automation-id=promptOption]:visible").count():
            pagina.mouse.click(1, 1)  # clic afuera (en Workday el Escape no cierra la lista)
    pagina.wait_for_timeout(200)


def opciones_combobox(pagina, campo):
    # Las listas desplegables "de mentira" solo muestran sus opciones al abrirlas
    caja = pagina.locator(f"[data-agente='{campo['id']}']")
    try:
        caja.click(timeout=3000)
        pagina.wait_for_timeout(400)
        # Solo las opciones de la lista de ESTE campo (aria-controls), no de otra que quedó abierta
        lista = caja.get_attribute("aria-controls") or caja.get_attribute("aria-owns")
        opciones = pagina.locator(f"[id='{lista}'] [role=option]" if lista else "[role=option]").all_inner_texts()
        return [o.strip() for o in opciones if o.strip()]
    except Exception:
        return []
    finally:
        cerrar_lista(pagina, caja)


# Opciones visibles de una lista abierta (sin las etiquetas ya elegidas de los buscadores de Workday)
JS_OPCIONES_ABIERTAS = """
() => [...new Set([...document.querySelectorAll('[role=option], [data-automation-id=promptOption]')]
  .filter(e => e.getBoundingClientRect().width > 0 && !e.closest('[data-automation-id=selectedItemList]'))
  .map(e => (e.innerText || '').trim()).filter(Boolean))]
"""


def opciones_lista(pagina, campo):
    # lista_boton / buscador: se abren con clic, se leen las opciones y se cierran
    marco = pagina.frame(url=campo["marco"]) or pagina.main_frame
    boton = marco.locator(f"[data-agente='{campo['id']}']")
    try:
        boton.click(timeout=3000)
        pagina.wait_for_timeout(1000)
        if marco.locator("[role=grid]:visible").count():  # abrió un calendario (Rappi: fecha de nacimiento)
            campo["tipo"] = "fecha"
            return []
        return marco.evaluate(JS_OPCIONES_ABIERTAS)
    except Exception:
        return []
    finally:
        cerrar_lista(pagina, boton)


def llave(campo):
    # Identifica un campo entre lecturas: por su name (no cambia); si no tiene, por la etiqueta.
    # (la etiqueta puede cambiar: "Resume/CV" pasa a mostrar el nombre del archivo subido)
    return campo["tipo"], campo["nombre"] or campo["etiqueta"]


def leer_campos(pagina, saltar=()):
    # Lee los campos de una página que ya está abierta (los deja marcados para llenarlos).
    # saltar: llaves de campos ya llenados; a esos no se les abre la lista para leer opciones
    campos = []
    for marco in pagina.frames:  # algunos portales meten el formulario en un iframe
        try:
            campos += [dict(c, marco=marco.url) for c in marco.evaluate(JS_LEER)]
        except Exception:
            pass
    for c in campos:
        if c["tipo"] == "combobox" and not c["opciones"] and llave(c) not in saltar:
            c["opciones"] = opciones_combobox(pagina, c)
        if c["tipo"] in ("lista_boton", "buscador") and llave(c) not in saltar:
            c["opciones"] = opciones_lista(pagina, c)
    return campos


def leer_formulario(url, ver=False):
    with sync_playwright() as p:
        navegador = p.chromium.launch(headless=not ver)
        pagina = navegador.new_page()
        pagina.goto(url, wait_until="networkidle")
        campos = leer_campos(pagina)
        navegador.close()
    return campos


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Uso: python leer_formulario.py <url>")
    campos = leer_formulario(sys.argv[1])
    for c in campos:
        ops = f" -> {c['opciones'][:5]}" if c["opciones"] else ""
        print(f"{'*' if c['obligatorio'] else ' '} [{c['tipo']:<9}] {c['etiqueta'][:70]} ({c['nombre']}){ops}")
    with open("campos_ultimo_formulario.json", "w", encoding="utf-8") as f:
        json.dump(campos, f, ensure_ascii=False, indent=2)
    print(f"\n{len(campos)} campos. Guardados en campos_ultimo_formulario.json")
