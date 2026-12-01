import sys
import secrets
import string

import keyring

# Contraseñas de los portales de empleo (una distinta por portal), guardadas en el
# Administrador de credenciales de Windows, nunca en archivos del proyecto.
SERVICIO = "job_agent"
from privado import EMAIL


def generar_contrasena(largo=16):
    # Cumple las reglas típicas (Workday: mayúscula, minúscula, número y carácter especial)
    especiales = "!@#$%*-_?"
    while True:
        c = "".join(secrets.choice(string.ascii_letters + string.digits + especiales) for _ in range(largo))
        if (any(x.isupper() for x in c) and any(x.islower() for x in c)
                and any(x.isdigit() for x in c) and any(x in especiales for x in c)):
            return c


def contrasena(portal):
    # La del portal si ya existe; None si todavía no hay cuenta
    return keyring.get_password(SERVICIO, portal)


def crear_contrasena(portal):
    # Genera y guarda una nueva (solo para cuando se va a crear la cuenta en el portal)
    if contrasena(portal):
        raise ValueError(f"Ya hay contraseña guardada para {portal}")
    c = generar_contrasena()
    keyring.set_password(SERVICIO, portal, c)
    return c


if __name__ == "__main__":
    # python cuentas.py <portal>  -> dice si hay contraseña guardada (no la muestra)
    portal = sys.argv[1] if len(sys.argv) > 1 else "prueba"
    print(f"{portal}: {'hay contraseña guardada' if contrasena(portal) else 'sin cuenta todavía'}")
