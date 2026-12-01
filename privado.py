import os
import re
import json

# Datos personales que no van al repositorio. Viven en config_privada.json (ignorado por git);
# config_privada.ejemplo.json muestra el formato.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_privada.json"), encoding="utf-8") as f:
    _c = json.load(f)

EMAIL = _c["email"]
CONTACTO = _c["contacto"]
SALARIO_MINIMO = _c["salario_minimo"]
SALARIO_OBJETIVO = _c["salario_objetivo"]
CLIENTES = _c["clientes_confidenciales"]
CLIENTES_TEXTO = ", ".join(CLIENTES)  # para los prompts: "(Cliente A, Cliente B)"
CLIENTES_RE = re.compile(r"\b(" + "|".join(re.escape(c) for c in CLIENTES) + r")\b", re.I)
