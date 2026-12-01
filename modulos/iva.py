# -*- coding: utf-8 -*-
"""
IVA de las ventas.

Los precios de los productos YA incluyen el IVA (lo que paga el cliente no cambia).
Al registrar una venta se guarda, por cada línea, el % de IVA del producto y cuánto
de ese total es IVA:  iva = total_línea − total_línea / (1 + %/100).
La venta guarda la suma en ventas.iva. Las ventas viejas quedan con IVA 0.
"""
from db.conexion import obtener_conexion


def asegurar_columnas():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS iva_pct NUMERIC(5,2) NOT NULL DEFAULT 13")
            cur.execute("""ALTER TABLE ventas_detalle
                           ADD COLUMN IF NOT EXISTS iva_pct NUMERIC(5,2),
                           ADD COLUMN IF NOT EXISTS iva_monto NUMERIC(14,2) NOT NULL DEFAULT 0""")
            conn.commit()
    except Exception as ex:
        print("No se pudieron asegurar las columnas de IVA:", ex)


asegurar_columnas()


def tarifas_iva(cur, producto_ids):
    """{producto_id: % de IVA} de los productos indicados (13 % si no tiene)."""
    ids = list({int(i) for i in producto_ids})
    if not ids:
        return {}
    cur.execute("SELECT id, COALESCE(iva_pct, 13) FROM productos WHERE id = ANY(%s)", (ids,))
    return {r[0]: float(r[1]) for r in cur.fetchall()}


def iva_incluido(total, pct):
    """Parte de IVA que hay dentro de un monto que ya lo incluye."""
    total, pct = float(total or 0), float(pct or 0)
    if pct <= 0 or total <= 0:
        return 0.0
    return round(total - total / (1 + pct / 100), 2)
