# -*- coding: utf-8 -*-
"""
Historial de ventas con filtros, gráficos y reenvío de comprobantes — ECOLTURA
Ubicación: modulos/ventas_historial.py
En app.py agregar junto a los otros imports de ventas:
    import modulos.ventas_historial
"""
import json
from flask import render_template, request
from db.conexion import obtener_conexion
from datetime import datetime, timedelta
from modulos.ventas_menu import ventas_bp


MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def _etq_dia(d):
    return f"{d.day:02d} {MESES[d.month - 1]}"


def _serie(filas, paso, etiqueta):
    """Lista para el gráfico, rellenando con 0 los días/semanas/meses sin ventas
    (si no, la línea "salta" por encima de los períodos vacíos)."""
    datos = {f[0]: (f[1], float(f[2] or 0)) for f in filas}
    if not datos:
        return []
    salida, k, fin = [], min(datos), max(datos)
    while k <= fin and len(salida) < 2000:
        cant, monto = datos.get(k, (0, 0.0))
        salida.append({"fecha": etiqueta(k), "cantidad": cant, "monto": monto})
        k = paso(k)
    return salida


def _mes_siguiente(d):
    return d.replace(year=d.year + (d.month == 12), month=d.month % 12 + 1, day=1)


def _filas_a_top_productos(filas):
    """Convierte filas (nombre, unidad, cantidad, monto) al formato que
    usa el gráfico de Top Productos, con la etiqueta de unidades (kg/u)
    ya calculada. Se usa dos veces: una para el top por cantidad vendida
    y otra para el top por monto — mismas filas de entrada, mismo formato
    de salida."""
    top = []
    for fila in filas:
        nombre, unidad, cantidad, monto = fila
        cantidad = float(cantidad or 0)
        unidad_low = (unidad or "").strip().lower()
        if unidad_low in ("gramo", "gramos"):
            etiqueta_cant = f"{cantidad/1000:.1f} kg"
        else:
            etiqueta_cant = f"{cantidad:.0f} u"
        top.append({"nombre": nombre, "cantidad": cantidad,
                    "etiqueta": etiqueta_cant, "monto": float(monto or 0)})
    return top


@ventas_bp.route("/ventas/historial")
def ventas_historial():
    # Filtros opcionales por querystring
    f_desde   = request.args.get("desde", "").strip()
    f_hasta   = request.args.get("hasta", "").strip()
    f_venta   = request.args.get("venta_id", "").strip()
    f_cliente = request.args.get("cliente", "").strip()

    condiciones = []
    params = []

    if f_venta:
        condiciones.append("v.id = %s")
        params.append(int(f_venta) if f_venta.isdigit() else -1)

    if f_cliente:
        condiciones.append("(c.nombre ILIKE %s OR c.cedula ILIKE %s)")
        params.extend([f"%{f_cliente}%", f"%{f_cliente}%"])

    if f_desde:
        condiciones.append("v.fecha_venta::date >= %s")
        params.append(f_desde)

    if f_hasta:
        condiciones.append("v.fecha_venta::date <= %s")
        params.append(f_hasta)

    where = ("WHERE " + " AND ".join(condiciones)) if condiciones else ""

    # Si no hay ningún filtro, mostrar el mes actual por defecto
    rango_por_defecto = not condiciones
    if rango_por_defecto:
        inicio_mes_actual = datetime.now().strftime("%Y-%m-01")
        where = "WHERE v.fecha_venta::date >= %s"
        params = [inicio_mes_actual]
        f_desde = inicio_mes_actual
        f_hasta = datetime.now().strftime("%Y-%m-%d")

    # Variante sin anuladas, para los gráficos (tendencia, top clientes,
    # top productos). Al anular una venta solo se resetea ventas.total a 0
    # y se marca estado='Anulado' — las filas de ventas_detalle (cantidad,
    # total_linea de cada producto) NUNCA se tocan y quedan con sus
    # valores originales para siempre. Por eso Top Productos, que suma
    # directo desde ventas_detalle, seguía contando ventas anuladas de
    # pleno, mientras que los totales de arriba (que usan ventas.total, sí
    # reseteado) no las contaban — de ahí números que no cuadraban entre
    # sí. La tabla de abajo y el chip "Anuladas" sí deben seguir mostrando
    # TODAS las ventas (para eso existen), así que esta variante solo se
    # usa en los gráficos.
    where_sin_anuladas = where + " AND v.estado != 'Anulado'"

    sql = f"""
        SELECT v.id, v.fecha_venta, v.total, v.metodo_pago, v.estado,
               COALESCE(c.nombre, 'Cliente general') AS cliente,
               c.celular
        FROM ventas v
        LEFT JOIN clientes c ON c.id = v.cliente_id
        {where}
        ORDER BY v.fecha_venta DESC, v.id DESC
        LIMIT 200
    """

    # Totales reales sobre TODO el conjunto filtrado (sin el LIMIT de arriba,
    # que es solo para no sobrecargar la tabla que se muestra en pantalla)
    sql_totales = f"""
        SELECT COUNT(*), COALESCE(SUM(v.total), 0)
        FROM ventas v
        LEFT JOIN clientes c ON c.id = v.cliente_id
        {where}
    """

    # Desglose por estado (sobre el mismo conjunto filtrado, sin LIMIT)
    sql_estados = f"""
        SELECT v.estado, COUNT(*), COALESCE(SUM(v.total), 0)
        FROM ventas v
        LEFT JOIN clientes c ON c.id = v.cliente_id
        {where}
        GROUP BY v.estado
    """

    # Tendencia por día, por SEMANA DE VENTA y por mes (sobre el conjunto completo filtrado).
    # Semana de venta: de viernes 1:00 p. m. a viernes 1:00 p. m. (así vende Ecoltura).
    # Se corre la hora 13 h hacia atrás y se toma el viernes de esa fecha (isodow 5 = viernes).
    def _sql_tendencia(clave):
        return f"""
            SELECT {clave} AS k, COUNT(*) AS cantidad, COALESCE(SUM(v.total), 0) AS monto
            FROM ventas v
            LEFT JOIN clientes c ON c.id = v.cliente_id
            {where_sin_anuladas}
            GROUP BY k
            ORDER BY k
        """
    sql_tendencia = _sql_tendencia("v.fecha_venta::date")
    sql_tendencia_semana = _sql_tendencia(
        "((v.fecha_venta - INTERVAL '13 hours')::date"
        " - ((EXTRACT(ISODOW FROM (v.fecha_venta - INTERVAL '13 hours'))::int + 2) %% 7))")
    sql_tendencia_mes = _sql_tendencia("date_trunc('month', v.fecha_venta)::date")

    # Top clientes por MONTO (sobre el conjunto completo filtrado)
    sql_top_clientes_monto = f"""
        SELECT COALESCE(c.nombre, 'Cliente general') AS cliente,
               COUNT(*) AS cantidad, COALESCE(SUM(v.total), 0) AS monto
        FROM ventas v
        LEFT JOIN clientes c ON c.id = v.cliente_id
        {where_sin_anuladas}
        GROUP BY cliente
        ORDER BY monto DESC
        LIMIT 8
    """

    # Top clientes por # DE VENTAS — es una lista aparte (y no la misma
    # reordenada) porque el cliente que más compra en monto no es
    # necesariamente el que más veces compra: cada vista del gráfico debe
    # mostrar su propio top, de mayor a menor según esa métrica.
    sql_top_clientes_cantidad = f"""
        SELECT COALESCE(c.nombre, 'Cliente general') AS cliente,
               COUNT(*) AS cantidad, COALESCE(SUM(v.total), 0) AS monto
        FROM ventas v
        LEFT JOIN clientes c ON c.id = v.cliente_id
        {where_sin_anuladas}
        GROUP BY cliente
        ORDER BY cantidad DESC
        LIMIT 8
    """

    # Top productos — dos listas por separado (misma razón que Top
    # Clientes): el producto más vendido en unidades no es necesariamente
    # el que más plata genera, así que cada vista del gráfico necesita su
    # propio top de mayor a menor (usa ventas_detalle, con el mismo filtro
    # aplicado a la venta).
    sql_top_productos_cantidad = f"""
        SELECT pr.nombre, pr.unidad,
               SUM(vd.cantidad) AS cantidad, COALESCE(SUM(vd.total_linea), 0) AS monto
        FROM ventas_detalle vd
        JOIN ventas v ON v.id = vd.venta_id
        JOIN productos pr ON pr.id = vd.producto_id
        LEFT JOIN clientes c ON c.id = v.cliente_id
        {where_sin_anuladas}
        GROUP BY pr.id, pr.nombre, pr.unidad
        ORDER BY cantidad DESC
        LIMIT 8
    """

    sql_top_productos_monto = f"""
        SELECT pr.nombre, pr.unidad,
               SUM(vd.cantidad) AS cantidad, COALESCE(SUM(vd.total_linea), 0) AS monto
        FROM ventas_detalle vd
        JOIN ventas v ON v.id = vd.venta_id
        JOIN productos pr ON pr.id = vd.producto_id
        LEFT JOIN clientes c ON c.id = v.cliente_id
        {where_sin_anuladas}
        GROUP BY pr.id, pr.nombre, pr.unidad
        ORDER BY monto DESC
        LIMIT 8
    """

    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute(sql, params)
        ventas = cur.fetchall()

        cur.execute(sql_totales, params)
        total_ventas, suma_total = cur.fetchone()
        suma_total = float(suma_total or 0)

        cur.execute(sql_estados, params)
        estados = {fila[0]: {"cantidad": fila[1], "monto": float(fila[2] or 0)}
                   for fila in cur.fetchall()}

        cur.execute(sql_tendencia, params)
        tendencia = _serie(cur.fetchall(), lambda d: d + timedelta(days=1), _etq_dia)
        cur.execute(sql_tendencia_semana, params)
        tendencia_semana = _serie(cur.fetchall(), lambda d: d + timedelta(days=7), lambda d: "Sem. " + _etq_dia(d))
        cur.execute(sql_tendencia_mes, params)
        tendencia_mes = _serie(cur.fetchall(), _mes_siguiente, lambda d: f"{MESES[d.month - 1]} {d.year}")

        cur.execute(sql_top_clientes_monto, params)
        top_clientes_monto = [{"nombre": fila[0], "cantidad": fila[1], "monto": float(fila[2] or 0)}
                              for fila in cur.fetchall()]

        cur.execute(sql_top_clientes_cantidad, params)
        top_clientes_cantidad = [{"nombre": fila[0], "cantidad": fila[1], "monto": float(fila[2] or 0)}
                                 for fila in cur.fetchall()]

        cur.execute(sql_top_productos_cantidad, params)
        top_productos_cantidad = _filas_a_top_productos(cur.fetchall())

        cur.execute(sql_top_productos_monto, params)
        top_productos_monto = _filas_a_top_productos(cur.fetchall())

    ticket_promedio = (suma_total / total_ventas) if total_ventas else 0
    mostrando_limitado = len(ventas) < total_ventas

    hoy = datetime.now().strftime("%Y-%m-%d")
    hace_7 = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    hace_30 = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    inicio_mes = datetime.now().strftime("%Y-%m-01")

    return render_template("ventas_historial.html",
                           ventas=ventas,
                           total_ventas=total_ventas,
                           suma_total=suma_total,
                           ticket_promedio=ticket_promedio,
                           estados=estados,
                           mostrando_limitado=mostrando_limitado,
                           filas_mostradas=len(ventas),
                           rango_por_defecto=rango_por_defecto,
                           tendencia_json=json.dumps({"dia": tendencia, "semana": tendencia_semana,
                                                      "mes": tendencia_mes}),
                           top_clientes_monto_json=json.dumps(top_clientes_monto),
                           top_clientes_cantidad_json=json.dumps(top_clientes_cantidad),
                           top_productos_cantidad_json=json.dumps(top_productos_cantidad),
                           top_productos_monto_json=json.dumps(top_productos_monto),
                           hoy=hoy, hace_7=hace_7, hace_30=hace_30, inicio_mes=inicio_mes,
                           f_desde=f_desde, f_hasta=f_hasta,
                           f_venta=f_venta, f_cliente=f_cliente)
