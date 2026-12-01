import re
import sys
import json
import random
import unicodedata
from urllib.parse import urlencode, urlparse, parse_qs

from playwright.sync_api import sync_playwright

from buscar import clave

# Reglas (decididas con Diego): solo LEER, a ritmo humano, nunca dar clic en Easy Apply ni tocar el perfil.

# Página de búsqueda nueva de LinkedIn (/jobs/search-results/, 2026-11): cada tarjeta es un
# div[role=button] con componentkey="job-card-component-ref-<ID>" (antes era data-job-id)
JS_TARJETAS = """
() => [...document.querySelectorAll("[role=button][componentkey^='job-card-component-ref-']")].map(e => ({
  id: e.getAttribute('componentkey').replace('job-card-component-ref-', ''),
  // la primera línea es el título; el escudo de verificada se lee como " (Verified job)"
  titulo: (e.innerText || '').trim().split('\\n')[0].replace(/\\s*\\((verified job|empleo verificado)\\)\\s*$/i, '').trim(),
  texto: e.innerText || ''  // toda la tarjeta: empresa, "Bogota, D.C. (Remote)", "Applied"...
})).filter(t => /^\\d+$/.test(t.id))
"""

# El texto "location=" ya no sirve (muestra Colombia siempre): el lugar va con geoId.
# Y no hay filtro de híbrido: solo la pastilla "Remote", que en la URL es este f_SAL.
SOLO_REMOTO = "f_SA_id_225001:272001"

# En la página de la oferta: se busca por textos que no cambian ("About the job", "Easy Apply"...),
# no por clases CSS, porque LinkedIn las ofusca y las cambia seguido.
JS_OFERTA = """
() => {
  // "Título | Empresa | LinkedIn"; el título a veces trae su propio " | ", por eso se cuenta desde el final
  const partes = document.title.split(' | ');
  const empresa = partes.length >= 3 ? partes[partes.length - 2] : '';
  const titulo = partes.length >= 3 ? partes.slice(0, -2).join(' | ') : '';
  const todos = [...document.querySelectorAll('h1, h2, h3, p, span, div')];
  const titulo_about = todos.find(e => /^(About the job|Acerca del empleo)$/i.test((e.innerText || '').trim()));
  let desc = '';
  if (titulo_about) {
    let c = titulo_about.parentElement;
    while (c && c.innerText.length < 200) c = c.parentElement;
    desc = c ? c.innerText : '';
  }
  // Líneas tipo "Colombia · 1 day ago · 30 applicants" en orden de la página (la de la oferta va antes que las de
  // "ofertas similares", que dicen "Promoted · Posted 1 week ago"); solo el elemento más interno de cada una.
  // Python elige la primera que trae un lugar.
  const lineas = [...new Set(todos.filter(e => {
      const t = (e.innerText || '').trim();
      return t.length < 300 && !t.includes('\\n') && /·/.test(t) && /(ago|hace)/i.test(t)  // un solo renglón
             && ![...e.children].some(c => (c.innerText || '').trim() === t);
    }).map(e => e.innerText.trim()))];
  const boton = [...document.querySelectorAll('button, a')];
  // Solo el botón principal ("Easy Apply to this job"); las tarjetas de ofertas similares también dicen "Easy Apply"
  const easy = boton.some(b => b.tagName === 'BUTTON' && /^(easy apply|solicitud sencilla)/i.test(b.getAttribute('aria-label') || ''));
  const externo = boton.find(b => /company website|sitio web de la empresa/i.test(b.getAttribute('aria-label') || '') && b.href);
  // Etiqueta de modalidad que LinkedIn pone arriba de la oferta (Remote / Hybrid / On-site)
  const modalidad = (todos.map(e => (e.innerText || '').trim())
      .find(t => /^(remote|hybrid|on-site|onsite|remoto|híbrido|hibrido|presencial|en remoto|en el sitio)$/i.test(t)) || '');
  return {titulo, empresa, lineas, descripcion: desc, modalidad,
          easy_apply: easy, link_externo: externo ? externo.href : null};
}
"""


def dias(linea):
    # "Colombia · 16 minutes ago", "Reposted 2 weeks ago", "hace 3 días" -> días (aprox.)
    m = re.search(r"(\d+)\s*(minute|hour|day|week|month|minuto|hora|día|dia|semana|mes)", linea, re.I)
    if not m:
        return None
    n, u = int(m.group(1)), m.group(2).lower()
    return 0 if u.startswith(("minut", "hour", "hora")) else n * {"d": 1, "w": 7, "s": 7, "m": 30}[u[0]]


def ubicacion(linea):
    # "Promoted · Colombia · 1 day ago" -> "Colombia": el primer pedazo que no es una etiqueta de LinkedIn
    ruido = re.compile(r"promoted|promocionad|reposted|posted|publicad|ago|hace|people|personas|person|clicked|"
                       r"applicant|solicit|easy apply|responses managed|actively", re.I)
    return next((p.strip() for p in linea.split("·") if p.strip() and not ruido.search(p)), "")


def link_real(href):
    # LinkedIn envuelve el link: linkedin.com/safety/go/?url=<link de la empresa>
    if href and "/safety/go" in href:
        return parse_qs(urlparse(href).query).get("url", [href])[0]
    return href


def normalizar(texto):
    # "Mercado Libre" / "MercadoLibre", "Postobón" / "Postobon", "Coca-Cola" / "Coca Cola" -> lo mismo
    sin_tildes = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", sin_tildes)


# LinkedIn solo dibuja las tarjetas que están en pantalla (las demás llegan vacías, sin título):
# hay que hacer scroll dentro de la lista de resultados para que se llenen todas
JS_SCROLL_LISTA = """
() => {
  const t = document.querySelector("[componentkey^='job-card-component-ref-']");
  let c = t && t.parentElement;
  while (c && c.scrollHeight <= c.clientHeight + 5) c = c.parentElement;
  if (c) c.scrollBy(0, 700);
}
"""


def tarjetas(pagina):
    for _ in range(8):
        pagina.evaluate(JS_SCROLL_LISTA)
        pagina.wait_for_timeout(random.uniform(500, 900))
    return pagina.evaluate(JS_TARJETAS)


def pausa(pagina, minimo=4, maximo=9):
    pagina.wait_for_timeout(random.uniform(minimo, maximo) * 1000)


if __name__ == "__main__":
    limite_prueba = int(sys.argv[1]) if len(sys.argv) > 1 else None
    with open("busquedas_linkedin.json", encoding="utf-8") as f:
        cfg = json.load(f)
    # Al inicio de palabra; las cortas ("ia", "ai", "ml") completas: si no, "ia" aparece en "Colombia"
    filtro = re.compile("|".join(rf"\b{p}" + (r"\b" if len(p) <= 3 else "") for p in cfg["titulo_debe_incluir"]), re.I)
    excluir = re.compile("|".join(cfg["titulo_excluir"]), re.I) if cfg.get("titulo_excluir") else None
    maximo = limite_prueba or cfg["max_ofertas_por_corrida"]

    try:
        with open("evaluaciones.json", encoding="utf-8") as f:
            ya_evaluadas = set(json.load(f))
    except FileNotFoundError:
        ya_evaluadas = set()
    try:
        with open("vistos_linkedin.json", encoding="utf-8") as f:
            vistos = set(json.load(f))  # IDs de LinkedIn ya abiertos en corridas anteriores
    except FileNotFoundError:
        vistos = set()

    # Primero las empresas de interés, para que el límite de ofertas por corrida no las deje por fuera
    busquedas = [{"keywords": f"data {e}", "location": "Colombia", "geoId": "100876405", "empresa": e}
                 for e in cfg["empresas"]] + cfg["busquedas"]
    candidatos = {}
    with sync_playwright() as p:
        contexto = p.chromium.launch_persistent_context("perfil_navegador", headless=False,
                                                        viewport={"width": 1280, "height": 900})
        pagina = contexto.pages[0] if contexto.pages else contexto.new_page()

        for b in busquedas:
            # f_WT de la config: "2" = solo remoto; si no incluye "1", se botan las presenciales (por la tarjeta)
            modalidades = (b.get("f_WT") or "1,2,3").split(",")
            params = {"keywords": b["keywords"], "geoId": b.get("geoId"), "f_TPR": "r604800",
                      "f_SAL": SOLO_REMOTO if modalidades == ["2"] else None}
            params = {k: v for k, v in params.items() if v}
            paginas = 1 if b.get("empresa") else cfg.get("paginas_por_busqueda", 2)
            for n in range(paginas):  # 25 ofertas por página
                url = "https://www.linkedin.com/jobs/search-results/?" + urlencode({**params, **({"start": 25 * n} if n else {})})
                pagina.goto(url, wait_until="domcontentloaded")
                pausa(pagina)
                if "/login" in pagina.url or "authwall" in pagina.url:
                    raise SystemExit("La sesión de LinkedIn venció: corre abrir_navegador.py e inicia sesión de nuevo")
                lista = tarjetas(pagina)
                for t in lista:
                    if t["id"] in vistos or not filtro.search(t["titulo"]) or (excluir and excluir.search(t["titulo"])):
                        continue
                    if re.search(r"^(Applied|Postulado|Solicitado)\b", t["texto"], re.M):  # Diego ya aplicó
                        continue
                    modalidad = re.search(r"\((Remote|Hybrid|On-site|En remoto|Híbrido|Presencial)\)", t["texto"])
                    if modalidad:  # sin etiqueta se deja pasar (lo decide el evaluador)
                        m = modalidad.group(1).lower()
                        tipo = "2" if m in ("remote", "en remoto") else "3" if m in ("hybrid", "híbrido") else "1"
                        if tipo not in modalidades:
                            continue
                    # "data Visa" también trae ofertas de otras empresas que mencionan Visa: solo las de esa empresa
                    # (se mira fuera del título: "Generative AI Engineer (Amazon Bedrock)" no es de Amazon)
                    lineas = [l for l in t["texto"].split("\n") if t["titulo"] not in l]
                    if b.get("empresa") and not any(normalizar(b["empresa"]) in normalizar(l) for l in lineas):
                        continue
                    candidatos.setdefault(t["id"], t["titulo"])
                if len(lista) < 20:  # no hay más páginas
                    break
            print(f"Búsqueda '{b['keywords']}' en '{b.get('location') or 'todas'}': {len(candidatos)} candidatos acumulados")

        nuevas = []
        for jid in list(candidatos)[:maximo]:
            pagina.goto(f"https://www.linkedin.com/jobs/view/{jid}/", wait_until="domcontentloaded")
            pausa(pagina)
            o = pagina.evaluate(JS_OFERTA)
            if not o["empresa"] or o["empresa"] == "LinkedIn":  # la página no terminó de cargar
                pausa(pagina)
                o = pagina.evaluate(JS_OFERTA)
            if not o["empresa"] or o["empresa"] == "LinkedIn":
                print(f"  (no cargó la oferta {jid}; se reintenta en la próxima corrida)")
                continue
            vistos.add(jid)
            o["linea"] = next((l for l in o["lineas"] if ubicacion(l)), o["lineas"][0] if o["lineas"] else "")
            job = {
                "title": o["titulo"], "company_name": o["empresa"],
                "location": ubicacion(o["linea"]),
                "extensions": ([f"hace {dias(o['linea'])} días"] if dias(o["linea"]) is not None else []) +
                              ([f"modalidad según LinkedIn: {o['modalidad']}"] if o["modalidad"] else []),
                # El texto viene completo; el "… more" final es solo el botón (si no, el evaluador cree que está cortada)
                "description": re.sub(r"\s*…\s*(more|ver más|mostrar más)\s*$", "", o["descripcion"]), "via": "LinkedIn", "linkedin_id": jid,
                "link_linkedin": f"https://www.linkedin.com/jobs/view/{jid}/",
                "tipo_postulacion": "easy_apply" if o["easy_apply"] else ("externa" if o["link_externo"] else "desconocida"),
                "link_externo": link_real(o["link_externo"]),
            }
            estado = "ya evaluada" if clave(job) in ya_evaluadas else "NUEVA"
            print(f"  {estado:<11} [{job['tipo_postulacion']:<11}] {job['title'][:45]} — {job['company_name']}")
            if estado == "NUEVA" and job["title"]:
                nuevas.append(job)
        contexto.close()

    with open("resultado_linkedin.json", "w", encoding="utf-8") as f:
        json.dump({"jobs_results": nuevas}, f, ensure_ascii=False, indent=2)
    with open("vistos_linkedin.json", "w", encoding="utf-8") as f:
        json.dump(sorted(vistos), f)
    print(f"\n{len(nuevas)} ofertas nuevas guardadas en resultado_linkedin.json")
