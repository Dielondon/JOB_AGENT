import re
import sys
import unicodedata

import requests

# Busca la misma oferta en el portal propio de la empresa (Ashby, Greenhouse, Lever: tienen API pública sin clave).
# Sirve cuando el link es de Indeed (CAPTCHA de Cloudflare), LinkedIn o un republicador.


def plano(texto):
    t = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9 ]", " ", t)


def variantes(empresa):
    # "Cuesta Partners S.A.S." -> cuesta-partners, cuestapartners, cuesta
    palabras = [p for p in plano(empresa).split() if p not in ("sas", "sa", "inc", "llc", "ltd", "ltda", "s", "a", "co", "corp")]
    return list(dict.fromkeys(["-".join(palabras), "".join(palabras), palabras[0] if palabras else ""]))


def ofertas(slug):
    # (título, link, ubicación) de cada oferta abierta de ese slug en los tres portales
    resultado = []
    try:
        r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=15)
        if r.ok:
            resultado += [(j["title"], j["jobUrl"], j.get("location", "")) for j in r.json().get("jobs", [])]
    except Exception:
        pass
    try:
        r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", timeout=15)
        if r.ok:
            resultado += [(j["title"], j["absolute_url"], j.get("location", {}).get("name", "")) for j in r.json().get("jobs", [])]
    except Exception:
        pass
    try:
        r = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=15)
        if r.ok and isinstance(r.json(), list):
            resultado += [(j["text"], j["hostedUrl"], j.get("categories", {}).get("location", "")) for j in r.json()]
    except Exception:
        pass
    return resultado


def parecido(a, b):
    # Palabras en común entre dos títulos (0 a 1)
    pa, pb = set(plano(a).split()), set(plano(b).split())
    return len(pa & pb) / max(len(pa | pb), 1)


def misma_zona(ubicacion_ats, ubicacion_original):
    # Una empresa puede tener la "misma" oferta en varios países (Artefact: Data Scientist en Utrecht y en Bogotá)
    # "Remote" a secas vale; "United States (remote)" no (exige estar en EE. UU.)
    ats, orig = set(plano(ubicacion_ats).split()) - {"remote", "remoto", "de", "the", "and"}, set(plano(ubicacion_original).split())
    regionales = {"latam", "latin", "americas", "anywhere", "worldwide", "global"}
    return not ats or bool(ats & regionales) or bool(ats & orig)


def link_ats(empresa, cargo, ubicacion=""):
    # El link de la misma oferta en el portal de la empresa, o None
    for slug in variantes(empresa):
        if not slug:
            continue
        candidatas = [o for o in ofertas(slug) if parecido(o[0], cargo) >= 0.6 and misma_zona(o[2], ubicacion)]
        if candidatas:
            titulo, link, lugar = max(candidatas, key=lambda o: parecido(o[0], cargo))
            return link, f"{titulo} ({lugar})"
    return None, None


def sin_html(html):
    from html import unescape
    texto = unescape(re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", unescape(html or ""), flags=re.I))
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"<[^>]+>", " ", texto)).strip()


def descripcion_portal(link):
    # La descripción COMPLETA de la oferta desde el portal de la empresa (las de Google Jobs a veces vienen recortadas)
    from urllib.parse import urlparse
    u = urlparse(link or "")
    partes = [p for p in u.path.split("/") if p]
    try:
        if "ashbyhq.com" in u.netloc and len(partes) >= 2:
            jobs = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{partes[0]}", timeout=20).json()["jobs"]
            job = next((j for j in jobs if partes[1] in j["jobUrl"]), None)
            return job and (job.get("descriptionPlain") or sin_html(job.get("descriptionHtml")))
        if "greenhouse.io" in u.netloc and "jobs" in partes:
            board, jid = partes[partes.index("jobs") - 1], partes[partes.index("jobs") + 1]
            return sin_html(requests.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}", timeout=20).json()["content"])
        if "lever.co" in u.netloc and len(partes) >= 2:
            j = requests.get(f"https://api.lever.co/v0/postings/{partes[0]}/{partes[1]}", timeout=20).json()
            listas = "\n".join(f"{l['text']}\n{sin_html(l['content'])}" for l in j.get("lists", []))
            return "\n".join([j.get("descriptionPlain", ""), listas, j.get("additionalPlain", "")]).strip()
        if "myworkdayjobs.com" in u.netloc and "job" in partes:
            tenant, sitio = u.netloc.split(".")[0], partes[partes.index("job") - 1]
            ruta = "/".join(partes[partes.index("job"):])
            j = requests.get(f"https://{u.netloc}/wday/cxs/{tenant}/{sitio}/{ruta}", timeout=20).json()
            return sin_html(j["jobPostingInfo"]["jobDescription"])
    except Exception:
        return None
    return None


if __name__ == "__main__":
    print(link_ats(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else ""))
