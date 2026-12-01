import re
import subprocess
import sys

from cuentas import SERVICIO, EMAIL, contrasena

# Muestra las contraseñas que el agente creó en los portales (guardadas en el Administrador de credenciales de
# Windows, que no deja verlas). Es para que Diego entre a mano a un portal. Solo lo corre Diego, nunca el agente.
#   python ver_contrasenas.py          -> todas
#   python ver_contrasenas.py rappi    -> solo las que contengan "rappi"


def portales():
    # Los nombres guardados por el agente, leídos de la lista de credenciales de Windows
    salida = subprocess.run(["cmdkey", "/list"], capture_output=True, text=True, errors="ignore").stdout
    nombres, del_agente = set(), False
    for linea in salida.splitlines():
        if re.search(r"(Destino|Target):", linea):  # empieza otra credencial
            del_agente = SERVICIO in linea
        m = re.search(r"(?:Usuario|User):\s*(.+)", linea)
        if m and del_agente:
            nombres.add(m.group(1).strip())
    return sorted(nombres - {"anteriores"})


if __name__ == "__main__":
    filtro = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    elegidos = [p for p in portales() if filtro in p.lower()]
    if not elegidos:
        raise SystemExit("No hay contraseñas guardadas" + (f" que contengan '{filtro}'" if filtro else ""))
    print(f"Usuario en todos los portales: {EMAIL}\n")
    for p in elegidos:
        print(f"  {p:<25} {contrasena(p)}")
