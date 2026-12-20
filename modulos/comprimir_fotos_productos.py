# -*- coding: utf-8 -*-
"""
Comprime y redimensiona todas las fotos de productos para que la tienda
cargue mas rapido. Corre UNA sola vez en tu máquina (no en el servidor).

Uso:
    pip install pillow
    python comprimir_fotos_productos.py

Por defecto busca en static/img/productos (ajustá CARPETA si tu ruta es
distinta) y sobreescribe cada foto con una version redimensionada a un
maximo de 900px de lado mas largo, calidad JPEG 78 — para una foto de
producto en una tarjeta pequena no se nota la diferencia, pero el peso
baja drasticamente (una foto de celular de 3-5 MB suele quedar en
150-300 KB).

Hace un respaldo de los originales en static/img/productos_originales/
antes de tocar nada, por si alguna salió mal.
"""
import os
import shutil
from PIL import Image

CARPETA = "static/img/productos"
RESPALDO = "static/img/productos_originales"
LADO_MAXIMO = 900
CALIDAD = 78

# Foto de fondo de la intro (pantalla completa, así que se permite más
# resolución que una miniatura de producto, pero igual se comprime).
FOTO_HERO = "static/img/finca/hero.jpg"
HERO_LADO_MAXIMO = 1920
HERO_CALIDAD = 70

def comprimir_carpeta(carpeta):
    if not os.path.isdir(carpeta):
        print(f"No encontré la carpeta: {carpeta}")
        return

    os.makedirs(RESPALDO, exist_ok=True)

    archivos = [f for f in os.listdir(carpeta) if f.lower().endswith((".jpg", ".jpeg", ".png"))]
    print(f"Encontré {len(archivos)} fotos en {carpeta}\n")

    total_antes = 0
    total_despues = 0

    for nombre in archivos:
        ruta = os.path.join(carpeta, nombre)
        peso_antes = os.path.getsize(ruta)

        # Respaldo del original (solo si no existe ya un respaldo de ese archivo)
        ruta_respaldo = os.path.join(RESPALDO, nombre)
        if not os.path.exists(ruta_respaldo):
            shutil.copy2(ruta, ruta_respaldo)

        try:
            img = Image.open(ruta)
            img = img.convert("RGB")  # por si alguna viene en modo raro (PNG con alpha, etc.)

            ancho, alto = img.size
            lado_mayor = max(ancho, alto)
            if lado_mayor > LADO_MAXIMO:
                factor = LADO_MAXIMO / lado_mayor
                nuevo_tam = (int(ancho * factor), int(alto * factor))
                img = img.resize(nuevo_tam, Image.LANCZOS)

            # Siempre se guarda como .jpg (si era .png, queda igual de nombre .jpg
            # solo si el nombre original ya terminaba en .jpg/.jpeg)
            img.save(ruta, "JPEG", quality=CALIDAD, optimize=True)

            peso_despues = os.path.getsize(ruta)
            total_antes += peso_antes
            total_despues += peso_despues

            print(f"{nombre}: {peso_antes/1024:.0f} KB -> {peso_despues/1024:.0f} KB")

        except Exception as e:
            print(f"  ERROR con {nombre}: {e}")

    print(f"\nTotal antes:  {total_antes/1024/1024:.1f} MB")
    print(f"Total despues: {total_despues/1024/1024:.1f} MB")
    print(f"\nOriginales respaldados en: {RESPALDO}/")


def comprimir_un_archivo(ruta, lado_maximo, calidad):
    if not os.path.isfile(ruta):
        print(f"No encontré el archivo: {ruta}")
        return

    carpeta = os.path.dirname(ruta)
    nombre = os.path.basename(ruta)
    respaldo_carpeta = os.path.join(carpeta, "originales")
    os.makedirs(respaldo_carpeta, exist_ok=True)

    ruta_respaldo = os.path.join(respaldo_carpeta, nombre)
    if not os.path.exists(ruta_respaldo):
        shutil.copy2(ruta, ruta_respaldo)

    peso_antes = os.path.getsize(ruta)
    try:
        img = Image.open(ruta).convert("RGB")
        ancho, alto = img.size
        lado_mayor = max(ancho, alto)
        if lado_mayor > lado_maximo:
            factor = lado_maximo / lado_mayor
            img = img.resize((int(ancho * factor), int(alto * factor)), Image.LANCZOS)
        img.save(ruta, "JPEG", quality=calidad, optimize=True)
        peso_despues = os.path.getsize(ruta)
        print(f"{nombre}: {peso_antes/1024:.0f} KB -> {peso_despues/1024:.0f} KB")
    except Exception as e:
        print(f"  ERROR con {nombre}: {e}")


if __name__ == "__main__":
    comprimir_carpeta(CARPETA)
    print()
    comprimir_un_archivo(FOTO_HERO, HERO_LADO_MAXIMO, HERO_CALIDAD)
