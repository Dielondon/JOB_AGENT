import json
from urllib.parse import urlparse, urlencode, parse_qsl, urlunparse

def limpiar(url):
    p = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(p.query) if not k.startswith("utm_")]
    return urlunparse(p._replace(query=urlencode(q)))

PORTALES_EMPRESA = ["greenhouse.io", "lever.co", "myworkdayjobs.com", "smartrecruiters.com",
                    "ashbyhq.com", "workable.com", "teamtailor.com", "bamboohr.com",
                    "recruitee.com", "jobvite.com", "icims.com"]
PORTALES_EMPLEO = ["computrabajo.com", "elempleo.com", "magneto365.com", "indeed.com"]

def tipo_link(url):
    dominio = urlparse(url).netloc.lower()
    if any(d in dominio for d in PORTALES_EMPRESA):
        return 1, "portal de la empresa"
    if any(d in dominio for d in PORTALES_EMPLEO):
        return 2, "portal de empleo"
    if "linkedin.com" in dominio:
        return 3, "LinkedIn"
    return 9, "republicador"

def mejor_link(job):
    opciones = [(tipo_link(o["link"]), o["link"]) for o in job.get("apply_options", [])]
    opciones.sort(key=lambda x: x[0][0])
    if opciones and opciones[0][0][0] < 9:
        (prioridad, tipo), link = opciones[0]
        return prioridad, tipo, limpiar(link)
    return 9, "republicador", None


if __name__ == "__main__":
    with open("resultado_busqueda.json", encoding="utf-8") as f:
        data = json.load(f)

    for i, job in enumerate(data.get("jobs_results", []), 1):
        prioridad, tipo, link = mejor_link(job)
        print(f"{i}. {job['title']} — {job['company_name']}")
        if link:
            print(f"   Mejor link ({tipo}): {link}")
        else:
            print("   Solo republicadores -> hay que buscar el link real de la empresa")
        print()