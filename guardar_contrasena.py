import getpass
import sys
from urllib.parse import urlparse

import keyring

from cuentas import SERVICIO, EMAIL, contrasena
from llenar_formulario import portal_de

# Guarda en el Administrador de credenciales de Windows una contraseña que Diego creó a mano en un portal,
# con el mismo nombre que usa el agente: así el agente puede iniciar sesión solo la próxima vez.
# La contraseña se escribe oculta (no se ve en pantalla) y nunca pasa por Claude.
#   python guardar_contrasena.py <link de la página donde pide la contraseña>


def nombre_portal(url):
    if "myworkdayjobs.com" in url:
        return "workday:" + urlparse(url).hostname.split(".")[0]  # igual que workday.py
    return portal_de(url)  # igual que llenar_formulario.py


if __name__ == "__main__":
    if len(sys.argv) < 2 or not sys.argv[1].startswith("http"):
        raise SystemExit("Uso: python guardar_contrasena.py <link de la página donde el portal pide la contraseña>")
    portal = nombre_portal(sys.argv[1])
    print(f"Portal: {portal}   (usuario: {EMAIL})")
    if contrasena(portal) and input("Ya hay una contraseña guardada para este portal. ¿Reemplazarla? (s/n): ").strip().lower() != "s":
        raise SystemExit("No cambié nada.")
    clave = getpass.getpass("Contraseña (no se ve al escribir): ")
    if not clave or clave != getpass.getpass("Repítela: "):
        raise SystemExit("Vacía o no coinciden: no guardé nada.")
    keyring.set_password(SERVICIO, portal, clave)
    print(f"Guardada. La ves con: python ver_contrasenas.py {portal.split(':')[1].split('.')[0]}")
