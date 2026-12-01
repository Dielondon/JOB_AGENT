import sys

from playwright.sync_api import sync_playwright

# Abre el navegador del agente (mismo perfil que usa llenar_formulario.py) para que Diego
# inicie sesión a mano. La sesión queda guardada en perfil_navegador/; la contraseña no.
url = sys.argv[1] if len(sys.argv) > 1 else "https://www.linkedin.com/login"

with sync_playwright() as p:
    contexto = p.chromium.launch_persistent_context("perfil_navegador", headless=False,
                                                    viewport={"width": 1280, "height": 900})
    pagina = contexto.pages[0] if contexto.pages else contexto.new_page()
    pagina.goto(url)
    input("Inicia sesión en el navegador (marca 'recordarme' si aparece). Cuando termines, presiona Enter aquí...")
    contexto.close()
print("Listo: la sesión quedó guardada en perfil_navegador/")
