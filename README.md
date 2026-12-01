# JOB AGENT

Agente personal que busca vacantes de ciencia de datos, las evalúa contra un perfil, adapta el CV a cada oferta y llena (y, si todo quedó verificado, envía) el formulario de postulación. Python + Claude API + Playwright, corre en Windows.

## Flujo diario (`diario.py`)

```
buscar_linkedin.py  →  evaluar.py  →  generar_cv.py + crear_pdf.py  →  llenar_formulario.py (+ workday.py)  →  enviar.py  →  registrar_excel.py
   (navegador)         (Claude)          (Claude + HTML→PDF)               (navegador + Claude)                 (navegador + Gmail)    (Excel)
```

1. **Buscar** – `buscar_linkedin.py` abre LinkedIn con una sesión iniciada a mano (perfil persistente de Playwright), corre las búsquedas de `busquedas_linkedin.json`, lee las tarjetas y abre solo las ofertas cuyo título pasa el filtro. Solo lee: nunca da clic en Easy Apply ni escribe nada. Detecta si la oferta es Easy Apply o externa y saca el link externo real.
2. **Evaluar** – `evaluar.py` manda la oferta y la base del CV a Claude (modelo barato) con salida estructurada (Pydantic): puntaje 1-10, requisitos cumplidos/faltantes, ubicación, salario y decisión `aplicar / revisar / descartar`. Se guarda en `evaluaciones.json`; lo ya evaluado no se vuelve a pagar.
3. **Link real** – `buscar_ats.py` busca la misma vacante en las APIs públicas de Greenhouse, Lever, Ashby y Workday (y baja la descripción completa); `clasificar_links.py` prioriza portal de la empresa > portales de empleo > LinkedIn y descarta republicadores.
4. **CV por oferta** – `generar_cv.py` le pide a Claude el contenido del CV en JSON (idioma de la oferta, resumen, habilidades, bullets elegidos y ordenados, solo hechos de la base). `crear_pdf.py` lo pone en una plantilla HTML fija de una columna (ATS-friendly) y Chromium la imprime a PDF; se verifica con `pypdf` que el texto se lea en orden.
5. **Formulario** – `leer_formulario.py` recorre el DOM (incluidos iframes) y saca cada campo: etiqueta, tipo, obligatorio y opciones (también dropdowns custom, radios, botones Sí/No, calendarios, archivos). `llenar_formulario.py` le pasa esos campos a Claude junto con `respuestas.json`, la base y la oferta; Claude decide el valor de cada campo (o `PREGUNTAR` si no hay dato). Playwright llena por tipo, relee cada valor para verificarlo y repite si aparecen campos nuevos (máx. 3 rondas). Workday tiene su propio adaptador multi-paso (`workday.py`).
6. **Enviar** – `enviar.py` solo envía si todos los campos quedaron verificados, no hay `PREGUNTAR`, ningún texto menciona información confidencial y no hay CAPTCHA visible. Si el portal pide un código de verificación, lo lee de Gmail (`leer_correo.py`, solo lectura). Si algo falla, la vacante queda para postular a mano con una hoja de respuestas lista.
7. **Registro** – `registrar_excel.py` agrega cada vacante a `aplicaciones.xlsx` sin tocar las filas editadas a mano.

## Scripts sueltos

| Script | Para qué |
|---|---|
| `abrir_navegador.py [url]` | Abre el perfil del navegador para iniciar sesión a mano (LinkedIn por defecto). |
| `cuentas.py` | Genera y guarda contraseñas por portal en el Administrador de credenciales de Windows (`keyring`). |
| `guardar_contrasena.py <link>` / `ver_contrasenas.py` | Guardar una contraseña creada a mano / ver las que creó el agente. |
| `cuenta_manual.py <link>` | Para portales con CAPTCHA al registrarse: el agente llena, la persona resuelve el CAPTCHA. |
| `buscar.py` | Búsqueda en Google Jobs vía SerpApi (y la función `clave()` que usan los demás). |
| `leer_cv.py` | Convierte `base de cv.docx` a texto plano. |

## Archivos locales que no están en el repo

Hay que crearlos para correrlo:

- `.env` – `ANTHROPIC_API_KEY`, `SERPAPI_KEY`.
- `config_privada.json` – correo, contacto, clientes confidenciales y rango salarial (formato en `config_privada.ejemplo.json`).
- `base de cv.docx` – la fuente de verdad del perfil.
- `respuestas.json` – respuestas fijas de formularios.
- `credentials.json` – OAuth de escritorio de Google (Gmail API); la primera corrida crea `token.json`.

## Instalación

```powershell
py -m venv .venv
.venv\Scripts\pip install anthropic pydantic python-dotenv playwright requests python-docx pypdf openpyxl keyring google-auth google-auth-oauthlib google-api-python-client
.venv\Scripts\playwright install chromium
.venv\Scripts\python abrir_navegador.py      # iniciar sesión en LinkedIn una vez
.venv\Scripts\python diario.py
```
