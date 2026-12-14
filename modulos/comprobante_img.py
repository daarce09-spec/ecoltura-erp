# -*- coding: utf-8 -*-
"""
Imagen del comprobante de un pedido (PNG), para mandarla arriba del WhatsApp.

  GET /pedido/<token>/comprobante.png   (la sirve la tienda; el código largo es la llave)

Se dibuja con Pillow: logo, número y fecha, productos con cantidad y monto (precio
normal), envío y abajo el resumen: subtotal, descuento, IVA (ya incluido) y total. La letra es Inter y viene
dentro del proyecto (static/fonts), así se ve igual siempre.
Si algo falla se devuelve None y quien llama usa una imagen genérica.
"""
import io
import os
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

from modulos.correo import _cantidad
from modulos.iva import iva_incluido

ANCHO = 900
VERDE, VERDE_OS, NEGRO, GRIS, LINEA, CREMA = "#3E6B22", "#2E5117", "#1A1C18", "#6E6E69", "#E6E8E1", "#F7F6F1"
ID_EXPRESS = 118
_BASE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
_fuentes = {}


def _f(peso, tam):
    clave = (peso, tam)
    if clave not in _fuentes:
        try:
            _fuentes[clave] = ImageFont.truetype(os.path.join(_BASE, "fonts", f"Inter-{peso}.ttf"), tam)
        except OSError:
            _fuentes[clave] = ImageFont.load_default(size=tam)
    return _fuentes[clave]


def _colones(x):
    return "₡" + f"{float(x or 0):,.0f}".replace(",", ".")


def _desc(base, tipo, valor):
    valor = float(valor or 0)
    if valor <= 0 or base <= 0:
        return 0.0
    if tipo == "porcentaje":
        return float(round(base * min(valor, 100.0) / 100.0))
    return float(round(min(valor, base)))


def _leer(cur, token):
    cur.execute("""SELECT p.id, p.nombre_contacto, p.creado, p.total_estimado,
                          COALESCE(p.descuento_tipo, 'monto'), COALESCE(p.descuento_valor, 0),
                          COALESCE(p.entrega, 'domicilio'), v.metodo_pago
                   FROM pedidos p LEFT JOIN ventas v ON v.id = p.venta_id
                   WHERE p.token = %s""", (token,))
    p = cur.fetchone()
    if not p:
        return None
    cur.execute("""SELECT d.producto_id, pr.nombre, pr.unidad, d.cantidad, d.precio_unitario,
                          COALESCE(d.descuento_tipo, 'monto'), COALESCE(d.descuento_valor, 0),
                          COALESCE(pr.iva_pct, 13)
                   FROM pedidos_detalle d JOIN productos pr ON pr.id = d.producto_id
                   WHERE d.pedido_id = %s ORDER BY (d.producto_id = %s), pr.nombre""", (p[0], ID_EXPRESS))
    lineas = []
    for pid, nom, uni, cant, precio, tipo, valor, iva_pct in cur.fetchall():
        base = float(round(float(cant) * float(precio)))
        neto = base - _desc(base, tipo, valor)
        lineas.append({"envio": pid == ID_EXPRESS, "nombre": nom, "cant": _cantidad(cant, uni),
                       "base": base, "neto": neto, "iva_pct": float(iva_pct),
                       "pct": float(valor) if tipo == "porcentaje" and float(valor or 0) > 0 else 0})
    total = float(p[3] or 0)
    subtotal = max(sum(l["base"] for l in lineas), total)
    # Descuento = todo lo que baja del precio normal (líneas y descuento del pedido)
    descuento = max(subtotal - total, 0.0)
    # IVA: los precios ya lo incluyen; se reparte el total entre las líneas según su neto
    suma_neto = sum(l["neto"] for l in lineas) or 1
    iva = sum(iva_incluido(l["neto"] * total / suma_neto, l["iva_pct"]) for l in lineas)
    pcts = {l["pct"] for l in lineas if not l["envio"]}
    pct_unico = pcts.pop() if len(pcts) == 1 else 0
    return {"id": p[0], "nombre": p[1] or "", "creado": p[2], "total": total,
            "subtotal": subtotal, "descuento": descuento, "iva": round(iva), "pct": pct_unico,
            "entrega": p[6], "pagado": bool(p[7]) and p[7] != "Por cobrar", "lineas": lineas}


def _cortar(d, texto, fuente, ancho):
    """Corta un texto largo con "…" para que quepa en el ancho."""
    if d.textlength(texto, font=fuente) <= ancho:
        return texto
    while texto and d.textlength(texto + "…", font=fuente) > ancho:
        texto = texto[:-1]
    return texto.rstrip() + "…"


def dibujar(datos, sinpe=""):
    """PNG (bytes) del comprobante."""
    M = 56                                  # margen
    productos = [l for l in datos["lineas"] if not l["envio"]]
    envio = [l for l in datos["lineas"] if l["envio"]]
    filas = 2 + (1 if datos.get("descuento") else 0)          # subtotal, (descuento), IVA
    alto = 330 + 78 * len(productos) + 56 * len(envio) + 46 * filas + 130
    im = Image.new("RGB", (ANCHO, alto), "white")
    d = ImageDraw.Draw(im)
    y = 44
    # Logo (si existe en el proyecto); si no, el nombre
    logo_ok = False
    try:
        logo = Image.open(os.path.join(_BASE, "img", "ecoltura-logo.png")).convert("RGBA")
        logo.thumbnail((240, 110))
        im.paste(logo, ((ANCHO - logo.width) // 2, y), logo)
        y += logo.height + 18
        logo_ok = True
    except Exception:
        pass
    if not logo_ok:
        t = "ECOLTURA"
        d.text(((ANCHO - d.textlength(t, font=_f("Bold", 40))) / 2, y), t, font=_f("Bold", 40), fill=VERDE_OS)
        y += 64
    fecha = datos["creado"].strftime("%d/%m/%Y") if isinstance(datos["creado"], datetime) else ""
    t = f"Pedido #{datos['id']}" + (f"  ·  {fecha}" if fecha else "")
    d.text(((ANCHO - d.textlength(t, font=_f("SemiBold", 26))) / 2, y), t, font=_f("SemiBold", 26), fill=GRIS)
    y += 52
    d.line((M, y, ANCHO - M, y), fill=LINEA, width=2)
    y += 22
    for l in productos:
        nombre = _cortar(d, l["nombre"], _f("SemiBold", 30), ANCHO - 2 * M - 210)
        d.text((M, y), nombre, font=_f("SemiBold", 30), fill=NEGRO)
        monto = _colones(l.get("base", l["neto"]))
        d.text((ANCHO - M - d.textlength(monto, font=_f("SemiBold", 30)), y), monto, font=_f("SemiBold", 30), fill=NEGRO)
        d.text((M, y + 38), l["cant"], font=_f("Regular", 24), fill=GRIS)
        y += 78
    for l in envio:
        d.text((M, y), "Envío a domicilio", font=_f("Regular", 26), fill=GRIS)
        monto = _colones(l.get("base", l["neto"]))
        d.text((ANCHO - M - d.textlength(monto, font=_f("Regular", 26)), y), monto, font=_f("Regular", 26), fill=GRIS)
        y += 56
    # Resumen: subtotal, descuento, IVA
    y += 6
    d.line((M, y, ANCHO - M, y), fill=LINEA, width=2)
    y += 18
    def fila(etq, valor, color=GRIS):
        nonlocal y
        d.text((M, y), etq, font=_f("Regular", 27), fill=color)
        d.text((ANCHO - M - d.textlength(valor, font=_f("Regular", 27)), y), valor, font=_f("Regular", 27), fill=color)
        y += 46
    fila("Subtotal", _colones(datos.get("subtotal", datos["total"])))
    if datos.get("descuento"):
        etq = "Descuento" + (f" ({datos['pct']:g}%)" if datos.get("pct") else "")
        fila(etq, "−" + _colones(datos["descuento"]), VERDE)
    fila("IVA (incluido)", _colones(datos.get("iva", 0)))
    y += 6
    d.line((M, y, ANCHO - M, y), fill=VERDE, width=3)
    y += 22
    d.text((M, y + 6), "Total", font=_f("Bold", 34), fill=NEGRO)
    total = _colones(datos["total"])
    d.text((ANCHO - M - d.textlength(total, font=_f("Bold", 44)), y), total, font=_f("Bold", 44), fill=VERDE_OS)
    y += 86
    # Pago
    def centro(t, f, yy, color):
        t = _cortar(d, t, f, ANCHO - 2 * M - 40)
        d.text(((ANCHO - d.textlength(t, font=f)) / 2, yy), t, font=f, fill=color)
    if datos["pagado"]:
        d.rounded_rectangle((M, y, ANCHO - M, y + 74), radius=16, fill=CREMA)
        centro("Pago recibido. ¡Gracias!", _f("SemiBold", 26), y + 22, VERDE_OS)
    else:
        # La invitación a pagar va en el texto del mensaje; aquí solo el recordatorio
        d.rounded_rectangle((M, y, ANCHO - M, y + 74), radius=16, fill=CREMA)
        centro("Pago al recibir: efectivo o SINPE Móvil" + (f" {sinpe}" if sinpe else ""), _f("SemiBold", 26), y + 22, VERDE_OS)
    salida = io.BytesIO()
    im.save(salida, "PNG", optimize=True)
    return salida.getvalue()


def png_de_pedido(cur, token):
    """Bytes del PNG del comprobante, o None si el pedido no existe o algo falla."""
    try:
        datos = _leer(cur, token)
        if not datos:
            return None
        from modulos.pedidos import SINPE_NUMERO
        sinpe = (os.environ.get("SINPE_NUMERO") or SINPE_NUMERO).strip()
        return dibujar(datos, sinpe)
    except Exception as ex:
        print("No se pudo dibujar el comprobante:", ex)
        return None
