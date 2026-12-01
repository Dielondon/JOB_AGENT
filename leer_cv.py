from docx import Document


def leer_cv(ruta="base de cv.docx"):
    doc = Document(ruta)
    lineas = [p.text.strip() for p in doc.paragraphs if p.text.strip()]

    # Algunos CVs tienen contenido dentro de tablas; también lo leemos
    for tabla in doc.tables:
        for fila in tabla.rows:
            celdas = [c.text.strip() for c in fila.cells if c.text.strip()]
            if celdas:
                lineas.append(" | ".join(celdas))

    return "\n".join(lineas)


if __name__ == "__main__":
    texto = leer_cv()
    print(texto)
    print(f"\n--- {len(texto)} caracteres, {len(texto.splitlines())} líneas ---")
