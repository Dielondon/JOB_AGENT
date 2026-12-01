import os
import sys
import json
from datetime import date
from typing import Literal

import anthropic
from dotenv import load_dotenv
from pydantic import BaseModel

from leer_cv import leer_cv
from buscar import clave
from privado import SALARIO_MINIMO, SALARIO_OBJETIVO

load_dotenv()
client = anthropic.Anthropic()


# Molde de la respuesta: Claude siempre devuelve exactamente estos campos
class Evaluacion(BaseModel):
    puntaje_encaje: int  # 1 a 10
    requisitos_cumplidos: list[str]
    requisitos_faltantes: list[str]
    seniority_pedido: str
    ubicacion_modalidad: str
    ubicacion_ok: bool
    salario_mensual_cop: str  # "desconocido" si no aparece
    salario_ok: Literal["si", "no", "desconocido"]
    alertas: list[str]  # p. ej. "pide autorización de trabajo en EE. UU."
    decision: Literal["aplicar", "revisar", "descartar"]
    razon: str


CRITERIOS = """\
Criterios de búsqueda de Diego:
- Cargos: data scientist / científico de datos y afines (ML, IA).
- Ubicación válida: Bogotá solo remoto o híbrido; resto de Colombia solo remoto; remoto desde Colombia/LatAm para empresas de fuera; presencial o reubicación en Europa, EE. UU. o Canadá solo si ofrece sponsorship / visa.
- Diego es ciudadano colombiano: necesita sponsorship o permiso de trabajo en cualquier país distinto de Colombia.
- Descartar si exige 100% presencial en Bogotá, presencialidad en otra ciudad de Colombia, o estar autorizado para trabajar en otro país sin sponsorship.
- Salario: mínimo SALARIO_MINIMO brutos mensuales, objetivo SALARIO_OBJETIVO+. Si viene anual, divídelo entre 12. Si viene en otra moneda, conviértelo aproximado a COP. Si no aparece, marca "desconocido" y NO lo asumas ni lo uses para descartar.
""".replace("SALARIO_MINIMO", SALARIO_MINIMO).replace("SALARIO_OBJETIVO", SALARIO_OBJETIVO)

SISTEMA = f"""\
Eres un evaluador honesto de vacantes para Diego. Compara la vacante contra su perfil real y sus criterios.

Reglas:
- Usa lo que dice el perfil, sin inventar. Pero reconoce la evidencia que SÍ está aunque use otras palabras:
  - Embeddings y clustering de texto (análisis de AHT), NLP, speech-to-text (Whisper / Hugging Face).
  - LLMs: integración vía API, salidas estructuradas y agentes de IA (proyecto personal del agente; es experiencia real).
  - Deep learning: Transformers propios, PyTorch, TensorFlow, Keras, redes neuronales.
  - ML clásico: scikit-learn, XGBoost, LightGBM, CatBoost, ensambles; modelos de propensión, clasificación, segmentación, forecasting, series de tiempo, riesgo crediticio.
  - Feature engineering y MLOps (puesta en producción y automatización de modelos), ETLs, SQL, calidad de datos, dashboards.
  - Industrias: telecomunicaciones, tecnología/redes sociales, seguros, banca (clientes de TP y de Management Solutions).
- Calcula los años de experiencia profesional en datos a partir de las fechas del perfil (hoy es {date.today().isoformat()}). La tutoría y los grupos de investigación no cuentan igual que experiencia laboral en ciencia de datos.
- Requisitos BLANDOS (bajan el puntaje, nunca bastan para "revisar" ni "descartar"):
  - Años de experiencia o seniority: Diego ha conseguido cargos que pedían bastante más. Baja máximo 1-2 puntos.
  - Herramientas puntuales que se aprenden rápido: un cloud concreto (AWS, GCP, Azure), Databricks, Spark, LangChain/LangGraph, dbt, PyCaret, Airflow, Docker, un framework específico. Baja máximo 0,5-1 punto en total.
  - Experiencia en el dominio exacto (churn B2B, fraude, retail…) si el tipo de modelado es el que Diego hace.
- En requisitos_faltantes, marca con "(deseable)" los que la oferta pone como preferibles, plus o ventaja.
- puntaje_encaje (pondera los requisitos obligatorios, no los deseables):
  - 8-10: cumple casi todo lo obligatorio.
  - 6-7: el núcleo del cargo es lo que Diego hace (ciencia de datos, ML, NLP, IA aplicada), con brechas blandas.
  - 4-5: cubre solo parte del núcleo (p. ej. el cargo gira alrededor de algo que Diego no ha hecho, como fine-tuning de LLMs).
  - 1-3: otra disciplina.
- decision:
  - "aplicar": pasa los filtros duros y puntaje >= 6.
  - "descartar": falla un filtro duro (ubicación/modalidad, sponsorship, salario publicado por debajo del mínimo), es otra disciplina (ingeniería de datos o analytics engineering puros, BI, consultoría organizacional o de negocio, desarrollo de software sin ML, gerencia sin componente técnico), es práctica/pasantía, o puntaje <= 3.
  - "revisar": SOLO si hay una duda real sobre un filtro duro (p. ej. no se sabe en qué país o ciudad es, o si exige permiso de trabajo sin sponsorship), o puntaje 4-5.
  - Cargo en Bogotá cuya modalidad no se especifica: NO es motivo para revisar (decisión de Diego: "no especificada" no es "100% presencial"; se aclara en la entrevista). Decide por el encaje y pon la duda en alertas.
- Escribe en español, frases cortas.

{CRITERIOS}
Perfil de Diego (base de su CV):
<perfil>
{leer_cv()}
</perfil>
"""


def texto_vacante(job):
    return (
        f"Cargo: {job.get('title')}\n"
        f"Empresa: {job.get('company_name')}\n"
        f"Ubicación: {job.get('location')}\n"
        f"Datos extra: {', '.join(job.get('extensions', []))}\n\n"
        f"Descripción:\n{job.get('description', '')}"
    )


MODELOS = {"haiku": ("claude-haiku-5-5", 0.10, 0.50), "sonnet": ("claude-sonnet-5-5", 2.00, 10.00)}  # id, US$/M entrada, salida


def evaluar(job, modelo="haiku"):
    respuesta = client.messages.parse(
        model=MODELOS[modelo][0],
        max_tokens=8000,
        system=SISTEMA,
        messages=[{"role": "user", "content": texto_vacante(job)}],
        output_format=Evaluacion,
    )
    if respuesta.stop_reason == "refusal":
        raise RuntimeError(f"Claude no evaluó la vacante: {job.get('title')}")
    return respuesta.parsed_output, respuesta.usage


def costo(uso, modelo="haiku"):
    return uso.input_tokens * MODELOS[modelo][1] / 1e6 + uso.output_tokens * MODELOS[modelo][2] / 1e6


ARCHIVO = "evaluaciones.json"

def link_desde_linkedin(job):
    # Las ofertas de LinkedIn ya traen cómo se postula: link externo o Easy Apply
    from clasificar_links import tipo_link, limpiar
    if job.get("tipo_postulacion") == "externa" and job.get("link_externo"):
        return limpiar(job["link_externo"]), tipo_link(job["link_externo"])[1]
    if job.get("tipo_postulacion") == "easy_apply":
        return job["link_linkedin"], "Easy Apply (aplica Diego)"
    return None, None


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    modelo = next((a.split("=")[1] for a in sys.argv if a.startswith("--modelo=")), "haiku")
    if os.path.exists(ARCHIVO):
        with open(ARCHIVO, encoding="utf-8") as f:
            evaluaciones = json.load(f)
    else:
        evaluaciones = {}

    if "--reevaluar" in sys.argv:
        # Vuelve a evaluar (con las reglas actuales) las que no se han enviado ni quedado pendientes para Diego
        costo_total = 0
        for k, e in evaluaciones.items():
            if e["estado"] != "evaluada":
                continue
            nueva, uso = evaluar(e["vacante"], modelo)
            costo_total += costo(uso, modelo)
            cambio = "" if nueva.decision == e["decision"] else f"   <- antes {e['puntaje_encaje']}/10 {e['decision']}"
            print(f"{nueva.puntaje_encaje:>2}/10 {nueva.decision:<9} {e['cargo'][:45]:<45} {e['empresa'][:25]}{cambio}")
            if nueva.puntaje_encaje >= 6 and nueva.decision != "aplicar":  # por qué no pasa, si encaja
                print(f"        ubicación: {nueva.ubicacion_modalidad[:70]} | salario: {nueva.salario_mensual_cop[:40]}\n        razón: {nueva.razon[:220]}")
            if "--guardar" in sys.argv:
                e.update(nueva.model_dump())
        if "--guardar" in sys.argv:
            with open(ARCHIVO, "w", encoding="utf-8") as f:
                json.dump(evaluaciones, f, ensure_ascii=False, indent=2)
        print(f"\nCosto: ~US${costo_total:.4f} ({modelo}){'' if '--guardar' in sys.argv else '  (no guardado: agrega --guardar)'}")
        sys.exit()

    archivo_vacantes = args[0] if args else "resultado_busqueda.json"
    with open(archivo_vacantes, encoding="utf-8") as f:
        jobs = json.load(f)["jobs_results"]

    costo_total = 0
    for job in jobs:
        if clave(job) in evaluaciones:
            print(f"Ya evaluada, la salto: {job['title']} — {job['company_name']}")
            continue

        print(f"Evaluando: {job['title']} — {job['company_name']}")
        evaluacion, uso = evaluar(job, modelo)
        costo_total += costo(uso, modelo)

        evaluaciones[clave(job)] = {
            "fecha": date.today().isoformat(),
            "cargo": job["title"],
            "empresa": job["company_name"],
            "ubicacion": job.get("location"),
            "estado": "evaluada",  # luego: aplicada / descartada por Diego
            **evaluacion.model_dump(),
            "vacante": job,  # la oferta completa, para los pasos siguientes
        }
        link, link_tipo = link_desde_linkedin(job)
        if link:
            evaluaciones[clave(job)].update(link=link, link_tipo=link_tipo)
            if job["tipo_postulacion"] == "easy_apply" and evaluacion.decision == "aplicar":
                evaluaciones[clave(job)]["estado"] = "easy_apply_diego"
        # Guardar después de cada una: si algo falla, no se pierde lo ya pagado
        with open(ARCHIVO, "w", encoding="utf-8") as f:
            json.dump(evaluaciones, f, ensure_ascii=False, indent=2)

    print(f"\nCosto de esta corrida: ~US${costo_total:.4f}\n")
    orden = {"aplicar": 0, "revisar": 1, "descartar": 2}
    for e in sorted(evaluaciones.values(), key=lambda e: (orden[e["decision"]], -e["puntaje_encaje"])):
        print(f"{e['puntaje_encaje']:>2}/10  {e['decision']:<9}  {e['cargo'][:45]:<45}  {e['empresa']}")

    easy = [e for e in evaluaciones.values() if e["estado"] == "easy_apply_diego"]
    if easy:
        print("\n>>> ALERTA Easy Apply: estas pasaron el filtro y debes aplicar TÚ en LinkedIn:")
        for e in easy:
            print(f"    {e['puntaje_encaje']}/10  {e['cargo']} — {e['empresa']}: {e['link']}")
