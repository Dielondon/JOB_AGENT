import json
import sys

from playwright.sync_api import sync_playwright

from cuentas import contrasena
from llenar_formulario import (CLAVES_NUEVAS, abrir_formulario, guardar_claves_nuevas, llenar_pagina, portal_de,
                               preferir_registro, preparar_cv, url_formulario)

# Crear UNA vez la cuenta de un portal que pide CAPTCHA al registrarse (McKinsey).
# El agente abre el registro y llena todo, con una contraseña generada; Diego resuelve el CAPTCHA y da
# "Create account". Si la cuenta quedó creada, la contraseña se guarda en Windows y desde ahí el agente
# inicia sesión solo en cada oferta de ese portal. Claude nunca ve la contraseña.

if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Uso: python cuenta_manual.py <link de la oferta o parte del nombre de la empresa>")
    buscado = sys.argv[1]
    with open("evaluaciones.json", encoding="utf-8") as f:
        evaluaciones = json.load(f)
    clave, ev = next(((k, e) for k, e in evaluaciones.items()
                      if buscado.lower() in k or buscado == e.get("link")), (None, None))
    if not ev:
        if not buscado.startswith("http"):
            raise SystemExit("No encontré esa vacante en evaluaciones.json; pásame el link")
        ev = {"link": buscado, "vacante": {"title": "", "company_name": "", "description": ""}}
    with open("respuestas.json", encoding="utf-8") as f:
        respuestas = json.load(f)
    carpeta, archivos = preparar_cv(clave, ev)

    with sync_playwright() as p:
        contexto = p.chromium.launch_persistent_context("perfil_navegador", headless=False,
                                                        viewport={"width": 1280, "height": 900})
        pagina = contexto.new_page()
        abrir_formulario(pagina, url_formulario(ev["link"]))
        portal = portal_de(pagina.url)
        if contrasena(portal):
            print(f"Ya hay una cuenta guardada para {portal}: el agente entra solo, no hace falta crearla.")
        else:
            preferir_registro(pagina)
            llenar_pagina(pagina, ev, respuestas, archivos, carpeta)
            print("\nListo el registro. En la ventana del navegador:\n"
                  "  1. Revisa que todo esté bien y resuelve el CAPTCHA.\n"
                  "  2. Da clic en 'Create account / Crear cuenta' (y si te pide confirmar el correo, hazlo).\n"
                  "  NO cierres el navegador todavía.")
            if input("\n¿Quedó creada la cuenta? (s/n): ").strip().lower() == "s":
                portal = portal_de(pagina.url)  # (por si la página cambió de dominio)
                if CLAVES_NUEVAS and portal not in CLAVES_NUEVAS:
                    CLAVES_NUEVAS[portal] = CLAVES_NUEVAS.pop(next(iter(CLAVES_NUEVAS)))
                guardar_claves_nuevas()
                print("Desde ahora el agente inicia sesión solo en este portal.")
            else:
                CLAVES_NUEVAS.clear()
                print("No guardé nada (la contraseña generada se descartó).")
        contexto.close()

    if clave and ev.get("estado") == "aplicar_manual_diego":
        ev["estado"] = "evaluada"  # se vuelve a intentar en la próxima corrida, ya con cuenta
        with open("evaluaciones.json", "w", encoding="utf-8") as f:
            json.dump(evaluaciones, f, ensure_ascii=False, indent=2)
        print(f"'{clave}' quedó en cola: la próxima corrida del agente postula con la cuenta nueva.")
