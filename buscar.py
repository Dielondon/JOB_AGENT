import os
import re
import json
import requests
from dotenv import load_dotenv

MAX_DIAS = 7


def clave(job):
    # Identifica la vacante entre búsquedas distintas (el job_id de Google cambia)
    return f"{job['company_name']} | {job['title']}".strip().lower()


def dias_publicada(job):
    # Lee "hace 3 días", "hace 5 horas", "hace 2 semanas"... None si no viene
    for ext in job.get("extensions", []):
        m = re.search(r"hace (\d+) (hora|día|semana|mes)", ext)
        if m:
            n, unidad = int(m.group(1)), m.group(2)
            return {"hora": 0, "día": n, "semana": 7 * n, "mes": 30 * n}[unidad]
    return None


if __name__ == "__main__":
    load_dotenv()
    API_KEY = os.getenv("SERPAPI_KEY")
    if not API_KEY:
        raise SystemExit("No encontré SERPAPI_KEY en el archivo .env")

    params = {
        "engine": "google_jobs",
        "q": "data scientist Bogotá",
        "gl": "co",
        "hl": "es",
        "api_key": API_KEY,
    }

    r = requests.get("https://serpapi.com/search.json", params=params, timeout=60)
    r.raise_for_status()
    data = r.json()

    ya_vistas = set()
    if os.path.exists("evaluaciones.json"):
        with open("evaluaciones.json", encoding="utf-8") as f:
            ya_vistas = set(json.load(f))

    nuevas = []
    for job in data.get("jobs_results", []):
        dias = dias_publicada(job)
        nombre = f"{job.get('title')} — {job.get('company_name')}"
        if clave(job) in ya_vistas:
            print(f"Ya evaluada:      {nombre}")
        elif dias is not None and dias > MAX_DIAS:
            print(f"Vieja ({dias} días): {nombre}")
        else:
            print(f"NUEVA ({'sin fecha' if dias is None else f'{dias} días'}): {nombre}")
            nuevas.append(job)

    data["jobs_results"] = nuevas
    with open("resultado_busqueda.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"\n{len(nuevas)} vacantes nuevas guardadas en resultado_busqueda.json")
