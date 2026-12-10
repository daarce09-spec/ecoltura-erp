# -*- coding: utf-8 -*-
import math
from flask import render_template, request, jsonify
from db.conexion import obtener_conexion
from datetime import datetime, timedelta     # ← aquí se importa correctamente
from modulos.ventas_menu import ventas_bp
from modulos.iva import tarifas_iva, iva_incluido
from modulos.listas_precios import precios_cliente, lista_vigente

# ============================================================
# FORMULARIO PRINCIPAL
# ============================================================
@ventas_bp.route("/ventas/registrar")
def registrar_venta():
    hoy = (datetime.now() - timedelta(hours=6)).strftime("%Y-%m-%d")
    return render_template("ventas_registrar.html", hoy=hoy)

# ============================================================
# AUTOCOMPLETADO CLIENTES
# ============================================================
@ventas_bp.route("/ventas/buscar_clientes/<texto>")
def buscar_clientes(texto):
    conn = obtener_conexion()
    cur = conn.cursor()
    like = f"%{texto}%"
    cur.execute("""
        SELECT id, nombre, cedula
        FROM clientes
        WHERE nombre ILIKE %s OR cedula ILIKE %s
        ORDER BY nombre ASC
        LIMIT 10
    """, (like, like))
    data = [{"id": r[0], "nombre": r[1], "cedula": r[2]} for r in cur.fetchall()]
    cur.close()
    conn.close()
    return jsonify(data)

# ============================================================
# OBTENER PRECIO + STOCK REAL (KARDEX)
# ============================================================
@ventas_bp.route("/ventas/producto/<int:id>")
def ventas_producto(id):
    conn = obtener_conexion()
    cur = conn.cursor()

    # STOCK real: C - (F - A)
    cur.execute("""
        SELECT 
            p.precio,

            -- Entradas reales = solo C
            (
                SELECT COALESCE(SUM(cantidad), 0)
                FROM inventario_movimientos
                WHERE producto_id = p.id AND tipo = 'C'
            ) AS entradas,

            -- Salidas reales = F - A
            (
                SELECT COALESCE(SUM(
                    CASE 
                        WHEN tipo = 'F' THEN cantidad
                        WHEN tipo = 'A' THEN -cantidad
                        ELSE 0
                    END
                ), 0)
                FROM inventario_movimientos
                WHERE producto_id = p.id
            ) AS salidas

        FROM productos p
        WHERE p.id = %s
        LIMIT 1
    """, (id,))

    row = cur.fetchone()
    # Precio de la lista del cliente escogido (si tiene)
    lista, especiales = (None, {})
    cliente_id = request.args.get("cliente", type=int)
    if row and cliente_id:
        lista, especiales = precios_cliente(cur, cliente_id, [id])
    cur.close()
    conn.close()

    if row:
        normal = float(row[0])
        # Precio fijo de la lista → reemplaza al normal; % general → va en "Desc. %" de la línea
        precio, desc = especiales.get(id, (normal, 0.0))
        entradas = float(row[1])
        salidas = float(row[2])
        stock_real = entradas - salidas  # ★ stock final correcto

        return jsonify({"precio": precio, "stock": stock_real, "precio_normal": normal, "desc": desc,
                        "lista": lista[1] if lista and id in especiales else ""})

    return jsonify({"precio": 0, "stock": 0}), 404

# ============================================================
# GUARDAR VENTA
# ============================================================
@ventas_bp.route("/ventas/guardar", methods=["POST"])
def guardar_venta():
    conn = None
    try:
        cliente_id = request.form.get("cliente_id")
        cliente_id = int(cliente_id) if cliente_id and cliente_id.strip() != "" else None

        # VALIDACIÓN: cliente obligatorio
        if cliente_id is None:
            return jsonify({"status": "error", "message": "Debe seleccionar un cliente válido"}), 400

        fecha_hora_exacta = (datetime.now() - timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
        lineas_raw = request.form.get("lineas", "")

        # ¿Ya pagó? (efectivo / sinpe / no) — obligatorio
        from modulos.pedidos import METODOS_PAGO
        clave_pago = (request.form.get("pago") or "").strip()
        if clave_pago not in ("efectivo", "sinpe", "no"):
            return jsonify({"status": "error", "message": "Indique si el cliente ya pagó (efectivo, SINPE o por cobrar)"}), 400
        metodo_pago = METODOS_PAGO[clave_pago]

        # VALIDACIÓN: al menos un producto
        if not lineas_raw.strip():
            return jsonify({"status": "error", "message": "Debe agregar al menos un producto"}), 400

        # Normalización de líneas (y validación: nada de cantidades o precios vacíos o "NaN")
        lineas_procesadas = []
        for linea in lineas_raw.split(","):
            l = linea.strip()
            if not l: continue
            partes = l.split("|")
            if len(partes) >= 4:
                try:
                    p_id, cant, precio = int(partes[0]), float(partes[1]), float(partes[2])
                except (TypeError, ValueError):
                    return jsonify({"status": "error", "message": "Hay un producto con cantidad o precio inválido. Revisá las líneas."}), 400
                if not all(math.isfinite(v) for v in (cant, precio)) or cant <= 0 or precio < 0:
                    return jsonify({"status": "error", "message": "Hay un producto con cantidad o precio inválido. Revisá las líneas."}), 400
                # Descuento vacío o "NaN" (pasaba en algunas líneas) = sin descuento
                try:
                    desc_col = float(partes[3] or 0)
                except (TypeError, ValueError):
                    desc_col = 0.0
                if not math.isfinite(desc_col) or desc_col < 0:
                    desc_col = 0.0
                desc_col = min(desc_col, precio * cant)
                lineas_procesadas.append([p_id, cant, precio, desc_col])
        if not lineas_procesadas:
            return jsonify({"status": "error", "message": "Debe agregar al menos un producto"}), 400

        conn = obtener_conexion()
        cur = conn.cursor()

        # Insertar encabezado
        cur.execute("""
            INSERT INTO ventas (cliente_id, fecha_venta, subtotal, descuento, iva, total, metodo_pago, estado)
            VALUES (%s, %s, 0, 0, 0, 0, %s, 'Facturado')
            RETURNING id
        """, (cliente_id, fecha_hora_exacta, metodo_pago))
        venta_id = cur.fetchone()[0]

        subtotal_total = 0
        descuento_total = 0
        total_total = 0
        iva_total = 0
        tarifas = tarifas_iva(cur, [l[0] for l in lineas_procesadas])

        # Procesar cada producto
        for partes in lineas_procesadas:
            p_id = int(partes[0])
            cant = float(partes[1])
            precio = float(partes[2])
            desc_col = float(partes[3])

            sub_l = precio * cant
            tot_l = sub_l - desc_col
            subtotal_total += sub_l
            descuento_total += desc_col
            total_total += tot_l

            # A. Detalle (con el IVA que va incluido en el total de la línea)
            pct = tarifas.get(p_id, 13.0)
            iva_l = iva_incluido(tot_l, pct)
            iva_total += iva_l
            cur.execute("""
                INSERT INTO ventas_detalle (venta_id, producto_id, cantidad, precio_unitario, subtotal_linea, descuento, total_linea,
                                            iva_pct, iva_monto)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (venta_id, p_id, cant, precio, sub_l, desc_col, tot_l, pct, iva_l))

            # B. Movimiento F
            cur.execute("""
                INSERT INTO inventario_movimientos (producto_id, fecha, tipo, cantidad)
                VALUES (%s, %s, 'F', %s)
            """, (p_id, fecha_hora_exacta, cant))

            # C. Reducir inventario_semanal (FIFO)
            cur.execute("""
                UPDATE inventario_semanal 
                SET cantidad_disponible = cantidad_disponible - %s 
                WHERE id = (
                    SELECT id FROM inventario_semanal 
                    WHERE producto_id = %s AND cantidad_disponible >= %s 
                    ORDER BY fecha_semana ASC LIMIT 1
                )
            """, (cant, p_id, cant))

        # Actualizar totales
        cur.execute("""
            UPDATE ventas SET subtotal=%s, descuento=%s, total=%s, iva=%s WHERE id=%s
        """, (subtotal_total, descuento_total, total_total, round(iva_total, 2), venta_id))

        # Tarjeta en el kanban de Pedidos (columna Entregados, con Cobrado / Por cobrar).
        # entrega = 'directa' la distingue de los pedidos web: no cuenta como pedido ni como venta web.
        cur.execute("SELECT nombre, COALESCE(cedula, ''), COALESCE(celular, '') FROM clientes WHERE id = %s",
                    (cliente_id,))
        cli = cur.fetchone() or ("", "", "")
        cur.execute("""
            INSERT INTO pedidos
                (cliente_id, nombre_contacto, cedula, celular, notas, total_estimado,
                 estado, creado, gestionado, venta_id, pagado_en, entrega)
            VALUES (%s, %s, %s, %s, '', %s, 'Resuelto', NOW(), NOW(), %s,
                    CASE WHEN %s THEN NOW() ELSE NULL END, 'directa')
            RETURNING id
        """, (cliente_id, cli[0], cli[1], cli[2], total_total, venta_id, clave_pago != "no"))
        pedido_id = cur.fetchone()[0]
        lista = lista_vigente(cur, cliente_id)
        if lista:
            cur.execute("UPDATE pedidos SET lista_precios_id = %s WHERE id = %s", (lista[0], pedido_id))
        for p_id, cant, precio, desc_col in lineas_procesadas:
            cur.execute("""
                INSERT INTO pedidos_detalle (pedido_id, producto_id, cantidad, precio_unitario,
                                             descuento_tipo, descuento_valor)
                VALUES (%s, %s, %s, %s, 'monto', %s)
            """, (pedido_id, p_id, cant, precio, desc_col))

        conn.commit()
        return jsonify({"status": "ok", "venta_id": venta_id})

    except Exception as e:
        if conn: conn.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        if conn:
            cur.close()
            conn.close()
