# -*- coding: utf-8 -*-
"""
Listas de precios (como Dynamics): precios especiales para ciertos clientes.

  - Una lista tiene un nombre ("Restaurantes"), un % de descuento general (opcional),
    precios fijos por producto (opcionales) y, si se quiere, fechas de inicio y fin.
  - Cada cliente puede tener UNA lista (clientes.lista_precios_id). Una lista puede
    tener muchos clientes.
  - Regla: precio fijo de la lista > % general de la lista > precio normal del producto.
  - El precio fijo se cobra tal cual (el cliente no ve que es especial). El % general va
    como descuento de la línea: el cliente lo ve en la tienda y en el comprobante.
  - El envío (Express) nunca cambia con la lista.

Dónde se aplica:
  - Tienda: solo si el cliente inició sesión con su cuenta (así nadie la usa
    escribiendo el celular de otro).
  - Registrar venta y agregar productos a un pedido desde el Admin.
  - Pedido hecho sin iniciar sesión: botón "Aplicar precios de la lista" en el pedido.

Pantallas (menú Inventario → Listas de precios):
  GET  /inventario/listas-precios                 → todas las listas
  POST /inventario/listas-precios/nueva           → crea una (opcional: solo para un cliente)
  GET  /inventario/listas-precios/<id>            → editar precios y clientes de la lista
  POST /inventario/listas-precios/<id>/guardar    → nombre, %, fechas, activa
  POST /inventario/listas-precios/<id>/precio     → JSON: precio fijo de un producto (vacío = quitar)
  POST /inventario/listas-precios/<id>/cliente    → JSON: agregar o quitar un cliente
  POST /inventario/listas-precios/<id>/eliminar
"""
import math
from datetime import date

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, session

from db.conexion import obtener_conexion
from modulos.productos import es_gramo

listas_bp = Blueprint("listas_bp", __name__)

ID_EXPRESS = 118
HOY_CR = "(NOW() AT TIME ZONE 'America/Costa_Rica')::date"


def asegurar_tablas():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS listas_precios (
                    id            SERIAL PRIMARY KEY,
                    nombre        VARCHAR(80) NOT NULL,
                    descuento_pct NUMERIC(5,2) NOT NULL DEFAULT 0,
                    activa        BOOLEAN NOT NULL DEFAULT TRUE,
                    desde         DATE,
                    hasta         DATE,
                    creada        TIMESTAMP NOT NULL DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS listas_precios_detalle (
                    lista_id    INTEGER NOT NULL REFERENCES listas_precios(id) ON DELETE CASCADE,
                    producto_id INTEGER NOT NULL,
                    precio      NUMERIC(14,4) NOT NULL,
                    PRIMARY KEY (lista_id, producto_id)
                )
            """)
            cur.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS lista_precios_id INTEGER")
            # Lista con la que se cobró el pedido (para la etiqueta del kanban)
            cur.execute("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS lista_precios_id INTEGER")
            conn.commit()
    except Exception as ex:
        print("No se pudieron asegurar las listas de precios:", ex)


asegurar_tablas()


# ── Cálculo de precios ─────────────────────────────────────────────
def lista_vigente(cur, cliente_id):
    """(id, nombre, descuento_pct) de la lista del cliente si está activa y en fecha; si no, None."""
    if not cliente_id:
        return None
    cur.execute(f"""
        SELECT l.id, l.nombre, l.descuento_pct
        FROM clientes c JOIN listas_precios l ON l.id = c.lista_precios_id
        WHERE c.id = %s AND l.activa
          AND (l.desde IS NULL OR l.desde <= {HOY_CR})
          AND (l.hasta IS NULL OR l.hasta >= {HOY_CR})
    """, (cliente_id,))
    fila = cur.fetchone()
    return (fila[0], fila[1], float(fila[2] or 0)) if fila else None


def condiciones_de_lista(cur, lista, ids=None):
    """{producto_id: (precio_unitario, descuento_pct)} de la lista, solo los que cambian.
      - Precio fijo:   (precio fijo, 0)       → el cliente solo ve el precio.
      - % general:     (precio normal, pct)   → va como descuento de la línea, así el
                                                cliente lo ve en la tienda y en el comprobante.
    lista = (id, nombre, descuento_pct) como la devuelve lista_vigente."""
    if not lista:
        return {}
    lid, _, pct = lista
    pct = min(max(pct, 0.0), 100.0)
    filtro, params = "", [lid]
    if ids is not None:
        ids = [int(i) for i in ids]
        if not ids:
            return {}
        filtro, params = "AND p.id = ANY(%s)", [lid, ids]
    cur.execute(f"""
        SELECT p.id, p.precio, d.precio
        FROM productos p
        LEFT JOIN listas_precios_detalle d ON d.producto_id = p.id AND d.lista_id = %s
        WHERE p.id <> {ID_EXPRESS} {filtro}
    """, params)
    out = {}
    for pid, normal, fijo in cur.fetchall():
        normal = float(normal or 0)
        if fijo is not None:
            if abs(float(fijo) - normal) > 1e-6:
                out[pid] = (float(fijo), 0.0)
        elif pct > 0:
            out[pid] = (normal, pct)
    return out


def precio_efectivo(precio, pct):
    """Precio por unidad ya con el descuento (para mostrar y para el catálogo del Admin)."""
    return precio * (1 - pct / 100.0) if pct else precio


def precios_cliente(cur, cliente_id, ids=None):
    """(lista vigente o None, {producto_id: (precio_unitario, descuento_pct)})."""
    lista = lista_vigente(cur, cliente_id)
    return lista, condiciones_de_lista(cur, lista, ids)


def cliente_de_sesion(cur):
    """Ficha del cliente de la cuenta de la tienda con sesión iniciada (o None)."""
    cid = session.get("cuenta_id")
    if not cid:
        return None
    try:
        cur.execute("""SELECT cliente_id FROM cuentas_clientes
                       WHERE id = %s AND activa AND verificada""", (cid,))
        fila = cur.fetchone()
    except Exception:
        return None
    return fila[0] if fila else None


# ── Pantallas del Admin ────────────────────────────────────────────
def _num(valor):
    try:
        x = float(str(valor).replace(",", ".").strip())
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _fecha(valor):
    try:
        return date.fromisoformat((valor or "").strip())
    except ValueError:
        return None


@listas_bp.route("/inventario/listas-precios")
def listas():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute(f"""
            SELECT l.id, l.nombre, l.descuento_pct, l.activa, l.desde, l.hasta,
                   (SELECT COUNT(*) FROM clientes c WHERE c.lista_precios_id = l.id),
                   (SELECT COUNT(*) FROM listas_precios_detalle d WHERE d.lista_id = l.id),
                   (SELECT STRING_AGG(nombre, ', ' ORDER BY nombre) FROM
                       (SELECT c.nombre FROM clientes c WHERE c.lista_precios_id = l.id
                        ORDER BY c.nombre LIMIT 4) x),
                   (l.activa AND (l.desde IS NULL OR l.desde <= {HOY_CR})
                             AND (l.hasta IS NULL OR l.hasta >= {HOY_CR}))
            FROM listas_precios l
            ORDER BY l.activa DESC, LOWER(l.nombre)
        """)
        filas = cur.fetchall()
    listas = [{
        "id": r[0], "nombre": r[1], "pct": float(r[2] or 0), "activa": r[3],
        "desde": r[4], "hasta": r[5], "n_clientes": r[6], "n_precios": r[7],
        "clientes": r[8] or "", "vigente": bool(r[9]),
    } for r in filas]
    return render_template("listas_precios.html", listas=listas)


@listas_bp.route("/inventario/listas-precios/nueva", methods=["POST"])
def nueva():
    nombre = (request.form.get("nombre") or "").strip()[:80]
    pct = _num(request.form.get("pct")) or 0.0
    pct = min(max(pct, 0.0), 100.0)
    cliente_id = request.form.get("cliente_id", type=int)
    with obtener_conexion() as conn:
        cur = conn.cursor()
        if cliente_id:
            cur.execute("SELECT nombre FROM clientes WHERE id = %s", (cliente_id,))
            fila = cur.fetchone()
            if not fila:
                flash("No se encontró el cliente.", "danger")
                return redirect(url_for("clientes_bp.clientes"))
            nombre = nombre or f"Precios de {fila[0]}"[:80]
        if not nombre:
            flash("Escribí un nombre para la lista.", "warning")
            return redirect(url_for("listas_bp.listas"))
        cur.execute("INSERT INTO listas_precios (nombre, descuento_pct) VALUES (%s, %s) RETURNING id",
                    (nombre, pct))
        lid = cur.fetchone()[0]
        if cliente_id:
            cur.execute("UPDATE clientes SET lista_precios_id = %s WHERE id = %s", (lid, cliente_id))
        conn.commit()
    flash("Lista creada. Ahora poné los precios especiales.", "success")
    return redirect(url_for("listas_bp.editar", lid=lid))


def _lista(cur, lid):
    cur.execute("SELECT id, nombre, descuento_pct, activa, desde, hasta FROM listas_precios WHERE id = %s", (lid,))
    r = cur.fetchone()
    if not r:
        return None
    return {"id": r[0], "nombre": r[1], "pct": float(r[2] or 0), "activa": r[3], "desde": r[4], "hasta": r[5]}


@listas_bp.route("/inventario/listas-precios/<int:lid>")
def editar(lid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        lista = _lista(cur, lid)
        if not lista:
            flash("Esa lista ya no existe.", "warning")
            return redirect(url_for("listas_bp.listas"))
        cur.execute(f"""
            SELECT p.id, p.nombre, COALESCE(p.categoria, 'General'), p.unidad, p.precio,
                   COALESCE(p.visible_web, FALSE), d.precio
            FROM productos p
            LEFT JOIN listas_precios_detalle d ON d.producto_id = p.id AND d.lista_id = %s
            WHERE p.id <> {ID_EXPRESS}
            ORDER BY LOWER(p.nombre)
        """, (lid,))
        productos = [{
            "id": r[0], "nombre": r[1], "categoria": " ".join(str(r[2]).split()) or "General",
            "unidad": r[3] or "", "gramo": es_gramo(r[3]), "precio": float(r[4] or 0),
            "web": bool(r[5]), "fijo": float(r[6]) if r[6] is not None else None,
        } for r in cur.fetchall()]
        cur.execute("""SELECT id, nombre, COALESCE(celular, '') FROM clientes
                       WHERE lista_precios_id = %s ORDER BY LOWER(nombre)""", (lid,))
        clientes = [{"id": r[0], "nombre": r[1], "celular": r[2]} for r in cur.fetchall()]
    return render_template("listas_precios_editar.html", lista=lista, productos=productos, clientes=clientes)


@listas_bp.route("/inventario/listas-precios/<int:lid>/guardar", methods=["POST"])
def guardar(lid):
    nombre = (request.form.get("nombre") or "").strip()[:80]
    pct = min(max(_num(request.form.get("pct")) or 0.0, 0.0), 100.0)
    desde, hasta = _fecha(request.form.get("desde")), _fecha(request.form.get("hasta"))
    activa = request.form.get("activa") == "on"
    if not nombre:
        flash("La lista necesita un nombre.", "warning")
        return redirect(url_for("listas_bp.editar", lid=lid))
    if desde and hasta and hasta < desde:
        flash("La fecha final no puede ser antes de la inicial.", "warning")
        return redirect(url_for("listas_bp.editar", lid=lid))
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""UPDATE listas_precios SET nombre=%s, descuento_pct=%s, desde=%s, hasta=%s, activa=%s
                       WHERE id=%s""", (nombre, pct, desde, hasta, activa, lid))
        conn.commit()
    flash("Lista guardada.", "success")
    return redirect(url_for("listas_bp.editar", lid=lid))


@listas_bp.route("/inventario/listas-precios/<int:lid>/precio", methods=["POST"])
def precio(lid):
    """Precio fijo de un producto en la lista. Llega como se ve en pantalla
    (por kg si el producto es por gramo). Vacío = quitarlo (usa el % general o el normal)."""
    d = request.get_json(silent=True) or {}
    try:
        pid = int(d.get("producto_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="Producto inválido"), 400
    if pid == ID_EXPRESS:
        return jsonify(ok=False, error="El envío no cambia con la lista"), 400
    texto = str(d.get("precio") if d.get("precio") is not None else "").strip()
    valor = _num(texto) if texto else None
    if texto and (valor is None or valor < 0):
        return jsonify(ok=False, error="Precio inválido"), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        if not _lista(cur, lid):
            return jsonify(ok=False, error="La lista ya no existe"), 404
        cur.execute("SELECT unidad FROM productos WHERE id = %s", (pid,))
        fila = cur.fetchone()
        if not fila:
            return jsonify(ok=False, error="Producto no encontrado"), 404
        if valor is None:
            cur.execute("DELETE FROM listas_precios_detalle WHERE lista_id=%s AND producto_id=%s", (lid, pid))
            guardado = None
        else:
            guardado = round(valor / 1000.0, 4) if es_gramo(fila[0]) else float(round(valor))
            cur.execute("""INSERT INTO listas_precios_detalle (lista_id, producto_id, precio) VALUES (%s, %s, %s)
                           ON CONFLICT (lista_id, producto_id) DO UPDATE SET precio = EXCLUDED.precio""",
                        (lid, pid, guardado))
        conn.commit()
    return jsonify(ok=True, fijo=guardado)


@listas_bp.route("/inventario/listas-precios/<int:lid>/cliente", methods=["POST"])
def cliente(lid):
    """Agregar (o quitar) un cliente de la lista. Un cliente solo tiene una lista:
    si estaba en otra, se pasa a esta."""
    d = request.get_json(silent=True) or {}
    try:
        cid = int(d.get("cliente_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="Cliente inválido"), 400
    quitar = bool(d.get("quitar"))
    with obtener_conexion() as conn:
        cur = conn.cursor()
        if not _lista(cur, lid):
            return jsonify(ok=False, error="La lista ya no existe"), 404
        if quitar:
            cur.execute("UPDATE clientes SET lista_precios_id = NULL WHERE id = %s AND lista_precios_id = %s", (cid, lid))
            antes = None
        else:
            cur.execute("""SELECT l.nombre FROM clientes c LEFT JOIN listas_precios l ON l.id = c.lista_precios_id
                           WHERE c.id = %s""", (cid,))
            fila = cur.fetchone()
            if not fila:
                return jsonify(ok=False, error="Cliente no encontrado"), 404
            antes = fila[0]
            cur.execute("UPDATE clientes SET lista_precios_id = %s WHERE id = %s", (lid, cid))
        cur.execute("SELECT nombre, COALESCE(celular, '') FROM clientes WHERE id = %s", (cid,))
        nom, cel = cur.fetchone() or ("", "")
        conn.commit()
    return jsonify(ok=True, id=cid, nombre=nom, celular=cel, lista_anterior=antes)


@listas_bp.route("/inventario/listas-precios/<int:lid>/eliminar", methods=["POST"])
def eliminar(lid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE clientes SET lista_precios_id = NULL WHERE lista_precios_id = %s", (lid,))
        cur.execute("DELETE FROM listas_precios WHERE id = %s", (lid,))
        conn.commit()
    flash("Lista eliminada. Sus clientes vuelven al precio normal.", "success")
    return redirect(url_for("listas_bp.listas"))


def opciones_listas(cur):
    """[(id, nombre)] para los selects de la ficha del cliente."""
    cur.execute("SELECT id, nombre FROM listas_precios ORDER BY activa DESC, LOWER(nombre)")
    return cur.fetchall()
