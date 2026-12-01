import os
import re
import time
import base64
from html import unescape

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

PERMISOS = ["https://www.googleapis.com/auth/gmail.readonly"]  # solo lectura


def servicio():
    # La primera vez abre el navegador para que Diego autorice; luego usa token.json
    credenciales = None
    if os.path.exists("token.json"):
        credenciales = Credentials.from_authorized_user_file("token.json", PERMISOS)
    if not credenciales or not credenciales.valid:
        if credenciales and credenciales.expired and credenciales.refresh_token:
            try:
                credenciales.refresh(Request())
            except RefreshError:
                # La app está en modo Prueba: Google vence el permiso cada 7 días
                print("El permiso de Gmail venció (pasa cada 7 días). Autoriza de nuevo en el navegador...")
                credenciales = None
        if not credenciales or not credenciales.valid:
            flujo = InstalledAppFlow.from_client_secrets_file("credentials.json", PERMISOS)
            credenciales = flujo.run_local_server(port=0)
        with open("token.json", "w") as f:
            f.write(credenciales.to_json())
    return build("gmail", "v1", credentials=credenciales)


def texto_del_correo(parte):
    # Recorre las partes del correo y devuelve el texto (prefiere text/plain, si no limpia el HTML)
    if parte.get("parts"):
        textos = [texto_del_correo(p) for p in parte["parts"]]
        return next((t for t in textos if t), "")
    datos = parte.get("body", {}).get("data")
    if not datos:
        return ""
    texto = base64.urlsafe_b64decode(datos).decode("utf-8", errors="ignore")
    if parte.get("mimeType") == "text/html":
        texto = unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(style|script).*?</\1>", " ", texto)))
    return re.sub(r"\s+", " ", texto)


def correos(consulta, maximo=5):
    gmail = servicio()
    ids = gmail.users().messages().list(userId="me", q=consulta, maxResults=maximo).execute().get("messages", [])
    resultado = []
    for m in ids:
        msg = gmail.users().messages().get(userId="me", id=m["id"], format="full").execute()
        cab = {h["name"].lower(): h["value"] for h in msg["payload"]["headers"]}
        resultado.append({"de": cab.get("from", ""), "asunto": cab.get("subject", ""),
                          "fecha": int(msg["internalDate"]) // 1000, "texto": texto_del_correo(msg["payload"])})
    return resultado


def extraer_codigo(texto):
    # 1) Lo que viene tras ":" en una frase que habla del código ("...on your application: xNG1IvUp")
    # (Rappi manda el texto pegado: "...Rappi Jobs:157422Este código expira" -> 157422, no "157422Este")
    m = re.search(r"(?:code|c[oó]digo|token)[^:]{0,100}:\s*(\d{4,8}(?=(?-i:[A-ZÁÉÍÓÚ][a-záéíóú]{2}))|[A-Za-z0-9]{4,10}\b)", texto, re.I)
    if m:
        return m.group(1)
    # 2) Una palabra con números pegada a "code"/"código" (revisa todas, no solo la primera)
    for m in re.finditer(r"(?:code|c[oó]digo|token)\b[^A-Za-z0-9]{0,40}([A-Za-z0-9]{4,10})\b", texto, re.I):
        if re.search(r"\d", m.group(1)):
            return m.group(1)
    # 3) Un número suelto de 6-8 dígitos
    m = re.search(r"\b(\d{6,8})\b", texto)
    return m.group(1) if m else None


def esperar_codigo(desde, filtro="", espera_max=180):
    # Espera un correo nuevo (llegado después de `desde`, en segundos epoch) que traiga un código
    limite = time.time() + espera_max
    while time.time() < limite:
        for c in correos(f"after:{int(desde)} {filtro}".strip()):
            codigo = extraer_codigo(c["texto"])
            if codigo:
                return codigo, c
        time.sleep(10)
    return None, None


def esperar_link(desde, filtro="", contiene="", espera_max=180):
    # Como esperar_codigo, pero para correos que traen un link (p. ej. "restablecer contraseña" de Workday)
    limite = time.time() + espera_max
    while time.time() < limite:
        for c in correos(f"in:anywhere after:{int(desde)} {filtro}".strip()):
            links = [l for l in re.findall(r'https?://[^\s"<>]+', c["texto"]) if contiene in l]
            # El de la acción suele traer token/reset/verify; si no, el primero del portal
            accion = [l for l in links if re.search(r"reset|password|token|verif|activat", l, re.I)]
            if accion or links:
                return unescape((accion or links)[0]), c
        time.sleep(10)
    return None, None


if __name__ == "__main__":
    # Prueba: busca el correo de verificación de Greenhouse de los últimos 3 días
    for c in correos("newer_than:3d (from:greenhouse OR subject:(security code OR verification OR código))"):
        print(f"De: {c['de']}\nAsunto: {c['asunto']}\nCódigo encontrado: {extraer_codigo(c['texto'])}\n")
