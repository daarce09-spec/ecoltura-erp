# -*- coding: utf-8 -*-
"""
Compras a proveedores (dentro de Inventario).

- Cada compra tiene proveedor (nombre y cédula), comprobante y líneas de productos.
- Comprobante: factura electrónica (con su número) o "sin factura" para compras al menudeo.
- Cada línea: cantidad, costo unitario SIN IVA, descuento (₡) e IVA %.
  Totales de la compra = suma de las líneas (subtotal, descuento, IVA y total).
- Al guardar, las cantidades entran al stock (movimiento 'C' ligado a la compra).
  Al anular, se descuentan otra vez (movimiento 'C' negativo).
- costos_promedio(): costo por producto = promedio de sus últimas 10 compras
  (ponderado por cantidad, sin IVA y ya con descuento). Lo usa el sugerido de precios.
- Contabilidad toma las compras solas (subcuenta automática "Compras registradas").
"""
import math
from datetime import datetime, timedelta
from flask import Blueprint, render_template, jsonify, request, abort, flash, redirect, url_for
from db.conexion import obtener_conexion

compras_bp = Blueprint("compras_bp", __name__)

TARIFAS_IVA = (13, 4, 2, 1, 0)
ULTIMAS_COMPRAS = 10


def _ahora_cr():
    return datetime.utcnow() - timedelta(hours=6)


def asegurar_tablas():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("ALTER TABLE proveedores ADD COLUMN IF NOT EXISTS cedula VARCHAR(30)")
            cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS iva_pct NUMERIC(5,2) NOT NULL DEFAULT 13")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS compras (
                    id               SERIAL PRIMARY KEY,
                    fecha            TIMESTAMP NOT NULL,
                    proveedor_id     INTEGER REFERENCES proveedores(id) ON DELETE SET NULL,
                    proveedor_nombre VARCHAR(120) NOT NULL,
                    proveedor_cedula VARCHAR(30),
                    con_factura      BOOLEAN NOT NULL DEFAULT TRUE,
                    factura          VARCHAR(60),
                    subtotal         NUMERIC(14,2) NOT NULL DEFAULT 0,
                    descuento        NUMERIC(14,2) NOT NULL DEFAULT 0,
                    iva              NUMERIC(14,2) NOT NULL DEFAULT 0,
                    total            NUMERIC(14,2) NOT NULL DEFAULT 0,
                    nota             TEXT,
                    estado           VARCHAR(20) NOT NULL DEFAULT 'Registrada',
                    creado           TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS compras_detalle (
                    id              SERIAL PRIMARY KEY,
                    compra_id       INTEGER NOT NULL REFERENCES compras(id) ON DELETE CASCADE,
                    producto_id     INTEGER NOT NULL REFERENCES productos(id),
                    cantidad        NUMERIC(12,3) NOT NULL,
                    costo_unitario  NUMERIC(14,2) NOT NULL,
                    descuento       NUMERIC(14,2) NOT NULL DEFAULT 0,
                    iva_pct         NUMERIC(5,2) NOT NULL DEFAULT 13,
                    subtotal        NUMERIC(14,2) NOT NULL,
                    iva             NUMERIC(14,2) NOT NULL,
                    total           NUMERIC(14,2) NOT NULL
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS ix_compras_fecha ON compras (fecha)")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_compras_detalle_prod ON compras_detalle (producto_id)")
            cur.execute("ALTER TABLE inventario_movimientos ADD COLUMN IF NOT EXISTS compra_id INTEGER")
            cur.execute("ALTER TABLE compras_detalle ALTER COLUMN costo_unitario TYPE NUMERIC(14,4)")
            cur.execute("ALTER TABLE compras_detalle ADD COLUMN IF NOT EXISTS revisada BOOLEAN NOT NULL DEFAULT FALSE")
            cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS produccion_propia BOOLEAN NOT NULL DEFAULT FALSE")
            cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS se_compra_directo BOOLEAN NOT NULL DEFAULT FALSE")
            # Preparados (batidos, ensaladas…): no piden confirmación. Finca: se confirma lo vendido sin compra.
            cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS es_preparado BOOLEAN NOT NULL DEFAULT FALSE")
            # Cuadre semanal: lo que se confirmó que salió de la finca, o que está bien así
            cur.execute("""CREATE TABLE IF NOT EXISTS cuadre_semanal (
                               grupo_id INTEGER NOT NULL, semana DATE NOT NULL,
                               finca NUMERIC(14,3) NOT NULL DEFAULT 0, ok BOOLEAN NOT NULL DEFAULT FALSE,
                               PRIMARY KEY (grupo_id, semana))""")
            cur.execute("""CREATE TABLE IF NOT EXISTS finca_confirmaciones (
                               producto_id INTEGER PRIMARY KEY, hasta TIMESTAMP NOT NULL)""")
            # Equivalencias: 1 de producto_id (lo que se vende) = factor de base_id (lo que se compra)
            cur.execute("""CREATE TABLE IF NOT EXISTS producto_equivalencias (
                               producto_id INTEGER PRIMARY KEY, base_id INTEGER NOT NULL, factor NUMERIC(14,4) NOT NULL)""")
            conn.commit()
    except Exception as ex:
        print("No se pudieron asegurar las tablas de compras:", ex)


asegurar_tablas()


def costos_promedio(cur, producto_ids=None):
    """{producto_id: costo unitario sin IVA} con las últimas 10 compras de cada producto."""
    filtro = "AND d.producto_id = ANY(%s)" if producto_ids else ""
    params = (list(producto_ids),) if producto_ids else ()
    cur.execute(f"""
        WITH lineas AS (
            SELECT d.producto_id, d.cantidad, d.subtotal,
                   ROW_NUMBER() OVER (PARTITION BY d.producto_id ORDER BY c.fecha DESC, d.id DESC) AS n
            FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
            WHERE c.estado <> 'Anulada' AND d.cantidad > 0 {filtro}
        )
        SELECT producto_id, SUM(subtotal) / NULLIF(SUM(cantidad), 0), COUNT(*)
        FROM lineas WHERE n <= {ULTIMAS_COMPRAS}
        GROUP BY producto_id
    """, params)
    return {r[0]: float(r[1]) for r in cur.fetchall() if r[1] is not None}


def cedula_valida(cedula):
    """Cédula física (9), jurídica (10) o DIMEX (11-12): solo números y letras, sin guiones."""
    return 9 <= len(cedula) <= 12


def _num(v, defecto=0.0):
    try:
        x = float(str(v).replace(",", "."))
        return x if math.isfinite(x) else defecto
    except (TypeError, ValueError):
        return defecto


# ─────────────────────────────────────────────
#  Lista de compras
# ─────────────────────────────────────────────
def _normal(t):
    import unicodedata
    t = unicodedata.normalize("NFD", (t or "").lower())
    return " ".join("".join(c for c in t if unicodedata.category(c) != "Mn").replace("(", " ").replace(")", " ").split())


def sugerir_equivalencia(nombre, productos):
    """Adivina de qué producto sale una presentación, por el nombre.
    «1/2 Cartón de Huevos» → Cartón de Huevos × 0.5 · «Brócoli Unidad» → Brócoli (por kg, pide el peso)."""
    import re
    n = _normal(nombre)
    mejor = None
    for pid, nom, uni in productos:
        b = _normal(nom)
        if len(b) >= 3 and b != n and re.search(r"(^|\s)" + re.escape(b) + r"(\s|$)", n):
            if not mejor or len(b) > len(_normal(mejor[1])):
                mejor = (pid, nom, uni)
    if not mejor:
        return None
    kg = bool(re.match(r"^gramos?$", (mejor[2] or "").strip(), re.I))
    factor = None
    m_g = re.search(r"(\d+(?:[.,]\d+)?)\s*(g|gr|gramos?)\b", n)
    m_kg = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|kilos?)\b", n)
    m_fr = re.search(r"(\d+)\s*/\s*(\d+)", n)
    if kg and m_g:
        factor = float(m_g.group(1).replace(",", ".")) / 1000
    elif kg and m_kg:
        factor = float(m_kg.group(1).replace(",", "."))
    elif m_fr and int(m_fr.group(2)):
        factor = int(m_fr.group(1)) / int(m_fr.group(2))
    elif re.search(r"\bmedi[oa]\s+docena\b", n):
        factor = 6
    elif re.search(r"\bdocena\b", n):
        factor = 12
    elif re.search(r"\bmedi[oa]\b", n):
        factor = 0.5
    elif re.search(r"\bcuarto\b", n):
        factor = 0.25
    return {"id": mejor[0], "nombre": mejor[1], "unidad": mejor[2], "kg": kg, "factor": factor}


def inconsistencias(cur):
    """Lo que no cuadra entre compras y ventas:
    · compras con cantidad o costo muy fuera de lo normal (últimos 45 días), o costo en cero;
    · productos vendidos en 14 días sin ninguna compra en 30 días (y que no son de la finca)."""
    cur.execute("""
        WITH h AS (
            SELECT d.producto_id, COUNT(*) n,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY d.cantidad) mc,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY d.costo_unitario) mk
            FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
            WHERE c.estado <> 'Anulada' AND c.fecha >= NOW() - INTERVAL '180 days'
            GROUP BY d.producto_id)
        SELECT c.id, c.fecha, c.proveedor_nombre, p.nombre, COALESCE(p.unidad, ''), d.cantidad, d.costo_unitario,
               h.mc, h.mk, COALESCE(h.n, 0), d.id
        FROM compras_detalle d JOIN compras c ON c.id = d.compra_id JOIN productos p ON p.id = d.producto_id
        LEFT JOIN h ON h.producto_id = d.producto_id
        WHERE c.estado <> 'Anulada' AND NOT d.revisada AND c.fecha >= NOW() - INTERVAL '45 days'
          AND (d.costo_unitario <= 0
               OR (p.unidad ~* '^gramos?$' AND d.cantidad >= 50000)
               OR (h.n >= 3 AND (d.cantidad > 10 * h.mc OR d.costo_unitario > 4 * h.mk OR d.costo_unitario < 0.25 * h.mk)))
        ORDER BY c.fecha DESC LIMIT 30""")
    compras = []
    for cid, fecha, prov, nom, uni, cant, costo, mc, mk, n, lid in cur.fetchall():
        cant, costo = float(cant), float(costo)
        kg = bool(__import__("re").match(r"^gramos?$", uni.strip(), __import__("re").I))
        f = 1000 if kg else 1
        def cn(x): return f"{x / f:,.2f}".rstrip("0").rstrip(".").replace(",", " ") + (" kg" if kg else "")
        def cc(x): return "₡" + f"{x * f:,.0f}".replace(",", ".") + ("/kg" if kg else "")
        if costo <= 0:
            motivo = "Costo en cero"
        elif n >= 3 and mc and cant > 10 * float(mc):
            motivo = f"Cantidad {cn(cant)}; lo normal es {cn(float(mc))}"
        elif n >= 3 and mk and (costo > 4 * float(mk) or costo < 0.25 * float(mk)):
            motivo = f"Costo {cc(costo)}; lo normal es {cc(float(mk))}"
        else:
            motivo = f"Cantidad muy alta: {cn(cant)}"
        compras.append({"cid": cid, "lid": lid, "fecha": fecha.strftime("%d/%m"), "proveedor": prov,
                        "producto": nom, "motivo": motivo})
    cur.execute("""
        SELECT p.id, p.nombre, COUNT(DISTINCT v.id)
        FROM ventas_detalle vd JOIN ventas v ON v.id = vd.venta_id JOIN productos p ON p.id = vd.producto_id
        LEFT JOIN producto_equivalencias e ON e.producto_id = p.id
        WHERE v.estado <> 'Anulado' AND v.fecha_venta >= NOW() - INTERVAL '14 days' AND NOT p.produccion_propia
          AND (p.se_compra_directo OR e.producto_id IS NOT NULL
               OR EXISTS (SELECT 1 FROM compras_detalle d0 WHERE d0.producto_id = p.id)) AND p.id <> 118      -- 118 = envío a domicilio
          AND NOT EXISTS (SELECT 1 FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
                          LEFT JOIN producto_equivalencias e2 ON e2.producto_id = d.producto_id
                          WHERE COALESCE(e2.base_id, d.producto_id) = COALESCE(e.base_id, p.id) AND c.estado <> 'Anulada' AND c.fecha >= NOW() - INTERVAL '30 days')
        GROUP BY p.id, p.nombre ORDER BY p.nombre LIMIT 40""")
    sin_compra = [{"pid": r[0], "producto": r[1], "ventas": r[2]} for r in cur.fetchall()]
    cur.execute("""SELECT e.producto_id, p.nombre, b.nombre, COALESCE(b.unidad, ''), e.factor
                   FROM producto_equivalencias e JOIN productos p ON p.id = e.producto_id
                   JOIN productos b ON b.id = e.base_id ORDER BY p.nombre""")
    equivalencias = [{"pid": r[0], "producto": r[1], "base": r[2], "unidad": r[3] or "unidad",
                      "factor": f"{float(r[4]):g}"} for r in cur.fetchall()]
    # Productos de la finca vendidos sin compra: alguien confirma que salieron de la finca
    cur.execute("""
        SELECT p.id, p.nombre, COUNT(DISTINCT v.id), MIN(v.fecha_venta)
        FROM ventas_detalle vd JOIN ventas v ON v.id = vd.venta_id JOIN productos p ON p.id = vd.producto_id
        LEFT JOIN finca_confirmaciones f ON f.producto_id = p.id
        WHERE v.estado <> 'Anulado' AND v.fecha_venta >= NOW() - INTERVAL '14 days'
          AND p.produccion_propia AND NOT p.es_preparado AND p.id NOT IN (118, 104)
          AND v.fecha_venta > COALESCE(f.hasta, TIMESTAMP '1900-01-01')
          AND NOT EXISTS (SELECT 1 FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
                          WHERE d.producto_id = p.id AND c.estado <> 'Anulada' AND c.fecha >= NOW() - INTERVAL '30 days')
        GROUP BY p.id, p.nombre ORDER BY p.nombre""")
    finca = [{"pid": r[0], "producto": r[1], "ventas": r[2], "desde": r[3].strftime("%d/%m")} for r in cur.fetchall()]
    # ── Cuadre por semana: lo vendido contra lo comprado (con equivalencias) ──
    # Reemplaza «vendido sin compra» y «finca por confirmar»: así también se ve cuando se compró solo una parte.
    # Se traen 3 semanas: la anterior a la pasada solo sirve para saber si sobró algo
    cur.execute("""
        WITH v AS (
            SELECT COALESCE(e.base_id, p.id) g, date_trunc('week', v.fecha_venta)::date s,
                   SUM(vd.cantidad * COALESCE(e.factor, 1)) q
            FROM ventas_detalle vd JOIN ventas v ON v.id = vd.venta_id JOIN productos p ON p.id = vd.producto_id
            LEFT JOIN producto_equivalencias e ON e.producto_id = p.id
            WHERE v.estado <> 'Anulado' AND v.fecha_venta >= date_trunc('week', NOW()) - INTERVAL '14 days'
              AND p.id NOT IN (118, 104) AND NOT p.es_preparado
            GROUP BY 1, 2),
        c AS (
            SELECT COALESCE(e.base_id, d.producto_id) g, date_trunc('week', c.fecha)::date s,
                   SUM(d.cantidad * COALESCE(e.factor, 1)) q
            FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
            LEFT JOIN producto_equivalencias e ON e.producto_id = d.producto_id
            WHERE c.estado <> 'Anulada' AND c.fecha >= date_trunc('week', NOW()) - INTERVAL '14 days'
            GROUP BY 1, 2),
        gs AS (SELECT g, s FROM v UNION SELECT g, s FROM c)
        SELECT gs.g, b.nombre, COALESCE(b.unidad, ''), b.produccion_propia, gs.s,
               COALESCE(v.q, 0), COALESCE(c.q, 0), COALESCE(k.finca, 0)
        FROM gs JOIN productos b ON b.id = gs.g
        LEFT JOIN v ON v.g = gs.g AND v.s = gs.s
        LEFT JOIN c ON c.g = gs.g AND c.s = gs.s
        LEFT JOIN cuadre_semanal k ON k.grupo_id = gs.g AND k.semana = gs.s
        WHERE NOT b.es_preparado
          AND (b.se_compra_directo OR b.produccion_propia OR EXISTS (SELECT 1 FROM compras_detalle d0 WHERE d0.producto_id = b.id))
        ORDER BY gs.g, gs.s""")
    import re as _re
    from datetime import date as _date, timedelta as _td
    filas = {}
    info = {}
    for g, nom, uni, finca_p, sem, vq, cq, fq in cur.fetchall():
        filas[(g, sem)] = (float(vq), float(cq), float(fq))
        info[g] = (nom, uni, finca_p)
    hoy = _ahora_cr().date()
    esta = hoy - _td(days=hoy.weekday())
    semanas = [esta - _td(days=7), esta]          # se revisan la pasada y esta
    cuadre = []
    for g, (nom, uni, finca_p) in info.items():
        sobra = 0.0
        prev = filas.get((g, esta - _td(days=14)))
        if prev:
            sobra = max(0.0, prev[1] + prev[2] - prev[0])
        for sem in semanas:
            vq, cq, fq = filas.get((g, sem), (0.0, 0.0, 0.0))
            disponible = cq + fq + sobra
            falta = vq - disponible
            if vq > 0 and falta > max(vq * 0.05, 0.001):
                kg = bool(_re.match(r"^gramos?$", uni.strip(), _re.I))
                def fmt(x):
                    x = x / (1000 if kg else 1)
                    return f"{x:,.2f}".rstrip("0").rstrip(".").replace(",", " ") + (" kg" if kg else "")
                cuadre.append({"g": g, "producto": nom, "semana": sem.isoformat(), "semana_txt": sem.strftime("%d/%m"),
                               "vendido": fmt(vq), "comprado": fmt(cq), "finca_ya": fmt(fq) if fq else "",
                               "sobra": fmt(sobra) if sobra else "",
                               "falta": fmt(falta), "falta_num": round(falta, 3), "es_finca": bool(finca_p),
                               "orden": (sem, nom)})
            sobra = max(0.0, disponible - vq)
    cuadre.sort(key=lambda x: (-x["orden"][0].toordinal(), x["orden"][1]))
    sin_compra, finca = [], []          # ahora todo va en «cuadre»
    # Productos sin configurar: nunca comprados, ni de la finca, ni con equivalencia, ni marcados «se compra así»
    cur.execute("""
        SELECT p.id, p.nombre FROM productos p
        WHERE p.id <> 118 AND NOT p.produccion_propia AND NOT p.se_compra_directo
          AND NOT EXISTS (SELECT 1 FROM producto_equivalencias e WHERE e.producto_id = p.id)
          AND NOT EXISTS (SELECT 1 FROM compras_detalle d WHERE d.producto_id = p.id)
          AND (COALESCE(p.visible_web, TRUE) OR EXISTS (
               SELECT 1 FROM ventas_detalle vd JOIN ventas v ON v.id = vd.venta_id
               WHERE vd.producto_id = p.id AND v.fecha_venta >= NOW() - INTERVAL '60 days'))
        ORDER BY p.nombre LIMIT 60""")
    pend = cur.fetchall()
    cur.execute("SELECT id, nombre, COALESCE(unidad, '') FROM productos")
    todos = cur.fetchall()
    sin_config = []
    for pid, nom in pend:
        sin_config.append({"pid": pid, "producto": nom, "sug": None})   # sin sugerencias: el dueño decide
    nombres = sorted(t[1] for t in todos)
    cur.execute("""SELECT id, nombre, CASE WHEN es_preparado THEN 'Preparado por nosotros'
                                           WHEN produccion_propia THEN 'Lo producimos nosotros' ELSE 'Se compra así' END
                   FROM productos WHERE produccion_propia OR se_compra_directo ORDER BY nombre""")
    configurados = [{"pid": r[0], "producto": r[1], "como": r[2]} for r in cur.fetchall()]
    hecho = None
    try:
        hid = int(request.args.get("hecho") or 0)
        if hid:
            cur.execute("SELECT nombre FROM productos WHERE id = %s", (hid,))
            r = cur.fetchone()
            como = {"directo": "se compra así", "finca": "lo producimos nosotros", "otro": "sale de otro producto"}.get(request.args.get("como"), "")
            hecho = {"pid": hid, "producto": r[0], "como": como} if r else None
    except (RuntimeError, ValueError):
        hecho = None
    return {"compras": compras, "sin_compra": sin_compra, "sin_config": sin_config, "finca": finca, "cuadre": cuadre,
            "n": len(compras) + len(sin_config) + len(cuadre),
            "equivalencias": equivalencias, "nombres": nombres, "configurados": configurados, "hecho": hecho}


@compras_bp.route("/inventario/compras/equivalencia/<int:pid>", methods=["POST"])
def equivalencia_guardar(pid):
    nombre = (request.form.get("base") or "").strip()
    factor = _num(request.form.get("factor"), 1.0) or 1.0
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, COALESCE(unidad, '') FROM productos WHERE LOWER(nombre) = LOWER(%s) LIMIT 1", (nombre,))
        r = cur.fetchone()
        if r and r[1].strip().lower() in ("gramo", "gramos"):
            factor = factor * 1000
        if not r or r[0] == pid:
            flash("Elegí de la lista el producto con el que se compra.", "warning")
        else:
            # Si la base a su vez es variante de otro, se apunta directo al de arriba
            cur.execute("SELECT base_id, factor FROM producto_equivalencias WHERE producto_id = %s", (r[0],))
            arriba = cur.fetchone()
            base_id, f = (arriba[0], factor * float(arriba[1])) if arriba else (r[0], factor)
            cur.execute("""INSERT INTO producto_equivalencias (producto_id, base_id, factor) VALUES (%s, %s, %s)
                           ON CONFLICT (producto_id) DO UPDATE SET base_id = EXCLUDED.base_id, factor = EXCLUDED.factor""",
                        (pid, base_id, f))
            conn.commit()
            return redirect(url_for("compras_bp.compras_lista", hecho=pid, como="otro") + "#revisar")
    return redirect(url_for("compras_bp.compras_lista") + "#revisar")


@compras_bp.route("/inventario/compras/equivalencia/<int:pid>/quitar", methods=["POST"])
def equivalencia_quitar(pid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM producto_equivalencias WHERE producto_id = %s", (pid,))
        conn.commit()
    return redirect(url_for("compras_bp.compras_lista") + "#equivalencias")


@compras_bp.route("/inventario/compras/api/revisar", methods=["POST"])
def api_revisar():
    """Antes de guardar: avisa si una línea tiene cantidad o costo muy fuera de lo normal."""
    import re
    d = request.get_json(silent=True) or {}
    avisos = []
    with obtener_conexion() as conn:
        cur = conn.cursor()
        for l in d.get("lineas") or []:
            try:
                pid = int(l.get("producto_id"))
            except (TypeError, ValueError):
                continue
            cant, costo = _num(l.get("cantidad")), _num(l.get("costo"))
            cur.execute("""SELECT p.nombre, COALESCE(p.unidad, ''),
                                  (SELECT COUNT(*) FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
                                   WHERE d.producto_id = p.id AND c.estado <> 'Anulada' AND c.fecha >= NOW() - INTERVAL '180 days'),
                                  (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY d.cantidad) FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
                                   WHERE d.producto_id = p.id AND c.estado <> 'Anulada' AND c.fecha >= NOW() - INTERVAL '180 days'),
                                  (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY d.costo_unitario) FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
                                   WHERE d.producto_id = p.id AND c.estado <> 'Anulada' AND c.fecha >= NOW() - INTERVAL '180 days')
                           FROM productos p WHERE p.id = %s""", (pid,))
            r = cur.fetchone()
            if not r:
                continue
            nom, uni, n, mc, mk = r[0], r[1], r[2] or 0, float(r[3] or 0), float(r[4] or 0)
            kg = bool(re.match(r"^gramos?$", uni.strip(), re.I))
            f = 1000 if kg else 1
            q = lambda x: f"{x / f:,.2f}".rstrip("0").rstrip(".") + (" kg" if kg else "")
            c = lambda x: "₡" + f"{x * f:,.0f}".replace(",", ".") + ("/kg" if kg else "")
            if costo <= 0:
                avisos.append(f"{nom}: el costo está en ₡0.")
            elif n >= 3 and mk and costo > 4 * mk:
                avisos.append(f"{nom}: costo {c(costo)}, normalmente se paga {c(mk)}.")
            elif n >= 3 and mk and costo < 0.25 * mk:
                avisos.append(f"{nom}: costo {c(costo)}, normalmente se paga {c(mk)}.")
            if n >= 3 and mc and cant > 10 * mc:
                avisos.append(f"{nom}: cantidad {q(cant)}, normalmente se compran {q(mc)}.")
            elif kg and cant >= 50000:
                avisos.append(f"{nom}: cantidad {q(cant)}, es muchísimo.")
    return jsonify(avisos)


@compras_bp.route("/inventario/compras/revisada/<int:lid>", methods=["POST"])
def linea_revisada(lid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE compras_detalle SET revisada = TRUE WHERE id = %s", (lid,))
        conn.commit()
    return redirect(url_for("compras_bp.compras_lista") + "#revisar")


@compras_bp.route("/inventario/compras/deshacer/<int:pid>", methods=["POST"])
def producto_deshacer(pid):
    """Vuelve el producto a «sin configurar» (por si se tocó el botón equivocado)."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE productos SET se_compra_directo = FALSE, produccion_propia = FALSE, es_preparado = FALSE WHERE id = %s", (pid,))
        cur.execute("DELETE FROM producto_equivalencias WHERE producto_id = %s", (pid,))
        conn.commit()
    return redirect(url_for("compras_bp.compras_lista") + "#revisar")


@compras_bp.route("/inventario/compras/cuadre/<int:g>/<semana>", methods=["POST"])
def cuadre_marcar(g, semana):
    """«Sí, salieron de la finca» (suma la cantidad que faltaba) o «Está bien así» (cierra esa semana)."""
    try:
        sem = datetime.strptime(semana, "%Y-%m-%d").date()
    except ValueError:
        abort(400)
    accion = request.form.get("accion")
    cant = max(0.0, _num(request.form.get("cantidad")))
    with obtener_conexion() as conn:
        cur = conn.cursor()
        if accion == "finca":
            cur.execute("""INSERT INTO cuadre_semanal (grupo_id, semana, finca) VALUES (%s, %s, %s)
                           ON CONFLICT (grupo_id, semana) DO UPDATE SET finca = cuadre_semanal.finca + EXCLUDED.finca""",
                        (g, sem, cant))
        else:
            cur.execute("""INSERT INTO cuadre_semanal (grupo_id, semana, ok) VALUES (%s, %s, TRUE)
                           ON CONFLICT (grupo_id, semana) DO UPDATE SET ok = TRUE""", (g, sem))
        conn.commit()
    return redirect(url_for("compras_bp.compras_lista") + "#revisar")


@compras_bp.route("/inventario/compras/finca-ok/<int:pid>", methods=["POST"])
def finca_confirmar(pid):
    """«Sí, salió de la finca»: confirma las ventas hasta este momento."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""INSERT INTO finca_confirmaciones (producto_id, hasta) VALUES (%s, NOW())
                       ON CONFLICT (producto_id) DO UPDATE SET hasta = NOW()""", (pid,))
        conn.commit()
    return redirect(url_for("compras_bp.compras_lista") + "#revisar")


@compras_bp.route("/inventario/compras/directo/<int:pid>", methods=["POST"])
def producto_directo(pid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE productos SET se_compra_directo = TRUE WHERE id = %s", (pid,))
        conn.commit()
    return redirect(url_for("compras_bp.compras_lista", hecho=pid, como="directo") + "#revisar")


@compras_bp.route("/inventario/compras/de-la-finca/<int:pid>", methods=["POST"])
def producto_finca(pid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE productos SET produccion_propia = TRUE WHERE id = %s", (pid,))
        conn.commit()
    return redirect(url_for("compras_bp.compras_lista", hecho=pid, como="finca") + "#revisar")


@compras_bp.route("/inventario/compras")
def compras_lista():
    # Filtros: q = producto o proveedor; desde / hasta = fechas (AAAA-MM-DD)
    q = (request.args.get("q") or "").strip()
    desde = (request.args.get("desde") or "").strip()
    hasta = (request.args.get("hasta") or "").strip()
    donde, params = [], []
    if q:
        donde.append("""(c.proveedor_nombre ILIKE %s OR EXISTS (SELECT 1 FROM compras_detalle d
                         JOIN productos p ON p.id = d.producto_id WHERE d.compra_id = c.id AND p.nombre ILIKE %s))""")
        params += [f"%{q}%", f"%{q}%"]
    if desde:
        donde.append("c.fecha::date >= %s"); params.append(desde)
    if hasta:
        donde.append("c.fecha::date <= %s"); params.append(hasta)
    filtro = ("WHERE " + " AND ".join(donde)) if donde else ""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute(f"""
            SELECT c.id, c.fecha, c.proveedor_nombre, c.con_factura, c.factura, c.total, c.estado,
                   (SELECT COUNT(*) FROM compras_detalle d WHERE d.compra_id = c.id)
            FROM compras c {filtro} ORDER BY c.fecha DESC, c.id DESC LIMIT {500 if donde else 150}
        """, params)
        compras = cur.fetchall()
        if donde:
            activas = [c for c in compras if c[6] != "Anulada"]
            return render_template("compras.html", compras=compras, total_mes=float(sum(c[5] or 0 for c in activas)),
                                   n_mes=len(activas), filtrado=True, q=q, desde=desde, hasta=hasta)
        inicio_mes = _ahora_cr().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        cur.execute("""SELECT COALESCE(SUM(total), 0), COUNT(*) FROM compras
                       WHERE estado <> 'Anulada' AND fecha >= %s""", (inicio_mes,))
        total_mes, n_mes = cur.fetchone()
        try:
            revisar = inconsistencias(cur)
        except Exception as e:
            conn.rollback(); print("Inconsistencias compras:", e, flush=True); revisar = None
    return render_template("compras.html", compras=compras, total_mes=float(total_mes), n_mes=n_mes, revisar=revisar)


@compras_bp.route("/inventario/compras/nueva")
def compra_nueva():
    agregar = None
    pid = request.args.get("producto", type=int)
    if pid:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            # Si se compra como otro producto (equivalencia), se agrega ese
            cur.execute("SELECT base_id FROM producto_equivalencias WHERE producto_id = %s", (pid,))
            r = cur.fetchone()
            variante = None
            if r:
                pid = r[0]
            else:
                cur.execute("SELECT id, nombre, COALESCE(unidad, '') FROM productos WHERE id = %s", (pid,))
                v = cur.fetchone()
                if v:
                    cur.execute("SELECT id, nombre, COALESCE(unidad, '') FROM productos WHERE id <> %s", (pid,))
                    variante = {"id": v[0], "nombre": v[1], "sugerencia": sugerir_equivalencia(v[1], cur.fetchall())}
            cur.execute("SELECT id, nombre, COALESCE(unidad, ''), COALESCE(iva_pct, 13) FROM productos WHERE id = %s", (pid,))
            p = cur.fetchone()
            if p:
                cur.execute("""SELECT d.costo_unitario, d.iva_pct FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
                               WHERE d.producto_id = %s AND c.estado <> 'Anulada' ORDER BY c.fecha DESC, d.id DESC LIMIT 1""", (pid,))
                u = cur.fetchone()
                agregar = {"id": p[0], "nombre": p[1], "unidad": p[2], "iva": float(u[1]) if u else float(p[3]),
                           "ultimo_costo": float(u[0]) if u else None}
    return render_template("compras_nueva.html", hoy=_ahora_cr().strftime("%Y-%m-%d"),
                           tarifas=TARIFAS_IVA, agregar=agregar, variante=None)


@compras_bp.route("/inventario/compras/<int:cid>/editar")
def compra_editar(cid):
    """Editar TODO de una compra (proveedor, fecha, comprobante, nota y productos) con el mismo formulario."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT c.id, c.fecha, c.proveedor_id, c.proveedor_nombre, COALESCE(c.proveedor_cedula, ''),
                              c.con_factura, COALESCE(c.factura, ''), COALESCE(c.nota, ''), c.estado
                       FROM compras c WHERE c.id = %s""", (cid,))
        c = cur.fetchone()
        if not c:
            abort(404)
        if c[8] == "Anulada":
            flash("Esta compra está anulada; no se puede editar.", "warning")
            return redirect(url_for("compras_bp.compra_detalle", cid=cid))
        cur.execute("""SELECT p.id, p.nombre, p.unidad, d.cantidad, d.costo_unitario, d.descuento, d.iva_pct
                       FROM compras_detalle d JOIN productos p ON p.id = d.producto_id
                       WHERE d.compra_id = %s ORDER BY d.id""", (cid,))
        lineas = [{"id": r[0], "nombre": r[1], "unidad": r[2] or "", "cant": float(r[3]), "costo": float(r[4]),
                   "desc": float(r[5] or 0), "iva": float(r[6] or 0), "ultimo_costo": float(r[4])}
                  for r in cur.fetchall()]
    editar = {"id": c[0], "fecha": c[1].strftime("%Y-%m-%d"),
              "proveedor": {"id": c[2], "nombre": c[3], "cedula": c[4]} if c[3] else None,
              "con_factura": bool(c[5]), "factura": c[6], "nota": c[7], "lineas": lineas}
    return render_template("compras_nueva.html", hoy=editar["fecha"], tarifas=TARIFAS_IVA, editar=editar)


@compras_bp.route("/inventario/compras/<int:cid>")
def compra_detalle(cid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id, fecha, proveedor_nombre, proveedor_cedula, con_factura, factura,
                              subtotal, descuento, iva, total, nota, estado
                       FROM compras WHERE id = %s""", (cid,))
        c = cur.fetchone()
        if not c:
            abort(404)
        cur.execute("""SELECT p.nombre, p.unidad, d.cantidad, d.costo_unitario, d.descuento,
                              d.iva_pct, d.subtotal, d.iva, d.total, d.id
                       FROM compras_detalle d JOIN productos p ON p.id = d.producto_id
                       WHERE d.compra_id = %s ORDER BY d.id""", (cid,))
        lineas = cur.fetchall()
    return render_template("compras_detalle.html", c=c, lineas=lineas)


# ─────────────────────────────────────────────
#  APIs del formulario
# ─────────────────────────────────────────────
@compras_bp.route("/inventario/compras/api/proveedores")
def api_proveedores():
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify([])
    like = f"%{q}%"
    # La cédula se guarda sin guiones ni espacios: se busca igual
    ced = "".join(c for c in q if c.isalnum())
    like_ced = f"%{ced}%" if ced else "%%%"
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id, nombre, COALESCE(cedula, ''), COALESCE(telefono, '')
                       FROM proveedores WHERE nombre ILIKE %s OR (%s <> '' AND COALESCE(cedula, '') ILIKE %s)
                       ORDER BY nombre LIMIT 8""", (like, ced, like_ced))
        datos = [{"id": r[0], "nombre": r[1], "cedula": r[2], "telefono": r[3]} for r in cur.fetchall()]
    return jsonify(datos)


@compras_bp.route("/inventario/compras/api/productos")
def api_productos():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id, nombre, COALESCE(unidad, ''), COALESCE(iva_pct, 13)
                       FROM productos ORDER BY nombre""")
        filas = cur.fetchall()
        # Último costo pagado por producto (para precargar la línea)
        cur.execute("""SELECT DISTINCT ON (d.producto_id) d.producto_id, d.costo_unitario, d.iva_pct
                       FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
                       WHERE c.estado <> 'Anulada'
                       ORDER BY d.producto_id, c.fecha DESC, d.id DESC""")
        ultimo = {r[0]: (float(r[1]), float(r[2])) for r in cur.fetchall()}
    return jsonify([{"id": r[0], "nombre": r[1], "unidad": r[2],
                     "iva": float(ultimo[r[0]][1]) if r[0] in ultimo else float(r[3]),
                     "ultimo_costo": ultimo[r[0]][0] if r[0] in ultimo else None} for r in filas])


@compras_bp.route("/inventario/compras/api/producto/<int:pid>/historial")
def api_historial_producto(pid):
    """Las compras que se usan para el costo promedio (las últimas 10, sin anuladas)."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT nombre, COALESCE(unidad, '') FROM productos WHERE id = %s", (pid,))
        prod = cur.fetchone()
        if not prod:
            return jsonify(ok=False), 404
        cur.execute(f"""
            SELECT c.id, c.fecha, c.proveedor_nombre, c.con_factura, COALESCE(c.factura, ''),
                   d.cantidad, d.costo_unitario, d.descuento, d.subtotal
            FROM compras_detalle d JOIN compras c ON c.id = d.compra_id
            WHERE d.producto_id = %s AND c.estado <> 'Anulada' AND d.cantidad > 0
            ORDER BY c.fecha DESC, d.id DESC
            LIMIT {ULTIMAS_COMPRAS}
        """, (pid,))
        lineas = [{
            "compra": r[0], "fecha": r[1].strftime("%d/%m/%Y"), "proveedor": r[2],
            "comprobante": ("Factura " + r[4]) if r[3] else "Sin factura",
            "cantidad": float(r[5]), "costo": float(r[6]), "descuento": float(r[7]),
            "subtotal": float(r[8]), "neto": float(r[8]) / float(r[5]) if float(r[5]) else 0.0,
        } for r in cur.fetchall()]
    total_cant = sum(l["cantidad"] for l in lineas)
    total_sub = sum(l["subtotal"] for l in lineas)
    return jsonify(ok=True, producto=prod[0], unidad=prod[1], lineas=lineas, maximo=ULTIMAS_COMPRAS,
                   total_cantidad=total_cant, total_subtotal=total_sub,
                   promedio=(total_sub / total_cant) if total_cant else None)


# ─────────────────────────────────────────────
#  Guardar
# ─────────────────────────────────────────────
@compras_bp.route("/inventario/compras/guardar", methods=["POST"])
def compra_guardar():
    d = request.get_json(silent=True) or {}
    nombre = " ".join(str(d.get("proveedor_nombre") or "").split())[:120]
    cedula = "".join(c for c in str(d.get("cedula") or "") if c.isalnum())[:30]
    telefono = str(d.get("telefono") or "").strip()[:40]
    prov_id = d.get("proveedor_id")
    con_factura = bool(d.get("con_factura"))
    factura = str(d.get("factura") or "").strip()[:60]
    nota = str(d.get("nota") or "").strip()[:500]
    try:
        editar_id = int(d.get("compra_id")) if d.get("compra_id") else None
    except (TypeError, ValueError):
        editar_id = None
    try:
        fecha_d = datetime.strptime(str(d.get("fecha") or ""), "%Y-%m-%d")
    except ValueError:
        fecha_d = _ahora_cr()
    ahora = _ahora_cr()
    fecha = fecha_d.replace(hour=ahora.hour, minute=ahora.minute, second=ahora.second)

    if not nombre:
        return jsonify(ok=False, error="Falta el proveedor."), 400
    if con_factura and not factura:
        return jsonify(ok=False, error="Escriba el número de la factura electrónica, o marque «Sin factura»."), 400

    lineas = []
    for l in d.get("lineas") or []:
        try:
            pid = int(l.get("producto_id"))
        except (TypeError, ValueError):
            continue
        cant = _num(l.get("cantidad"))
        costo = _num(l.get("costo"))
        desc = max(0.0, _num(l.get("descuento")))
        iva = _num(l.get("iva"), 13.0)
        if cant <= 0 or costo < 0 or not (0 <= iva <= 100):
            return jsonify(ok=False, error="Hay una línea con cantidad, costo o IVA inválido."), 400
        bruto = round(cant * costo, 2)
        desc = min(desc, bruto)
        base = round(bruto - desc, 2)
        iva_monto = round(base * iva / 100, 2)
        lineas.append((pid, cant, costo, desc, iva, base, iva_monto, round(base + iva_monto, 2), bruto))
    if not lineas:
        return jsonify(ok=False, error="Agregue al menos un producto."), 400

    subtotal = round(sum(x[8] for x in lineas), 2)
    descuento = round(sum(x[3] for x in lineas), 2)
    iva_total = round(sum(x[6] for x in lineas), 2)
    total = round(sum(x[7] for x in lineas), 2)

    with obtener_conexion() as conn:
        cur = conn.cursor()
        # Proveedor: el escogido, o uno existente con el mismo nombre/cédula, o uno nuevo
        fila = None
        if prov_id:
            cur.execute("SELECT id, nombre, COALESCE(cedula, '') FROM proveedores WHERE id = %s", (prov_id,))
            fila = cur.fetchone()
        if not fila and cedula:
            cur.execute("SELECT id, nombre, COALESCE(cedula, '') FROM proveedores WHERE cedula = %s", (cedula,))
            fila = cur.fetchone()
        if not fila:
            cur.execute("SELECT id, nombre, COALESCE(cedula, '') FROM proveedores WHERE LOWER(nombre) = LOWER(%s)", (nombre,))
            fila = cur.fetchone()
        if fila:
            prov_id, nombre = fila[0], fila[1]
            if cedula and not fila[2]:
                cur.execute("UPDATE proveedores SET cedula = %s WHERE id = %s", (cedula, prov_id))
            cedula = cedula or fila[2]
        else:
            # La cédula es opcional (no siempre se sabe), pero si se escribe debe ser válida
            if cedula and not cedula_valida(cedula):
                return jsonify(ok=False, error="La cédula debe tener de 9 a 12 dígitos (o déjela en blanco)."), 400
            cur.execute("INSERT INTO proveedores (nombre, telefono, cedula) VALUES (%s, %s, %s) RETURNING id",
                        (nombre, telefono or None, cedula or None))
            prov_id = cur.fetchone()[0]

        if con_factura:
            cur.execute("""SELECT id FROM compras WHERE proveedor_id = %s AND con_factura
                           AND LOWER(factura) = LOWER(%s) AND estado <> 'Anulada' AND id <> %s""",
                        (prov_id, factura, editar_id or 0))
            repetida = cur.fetchone()
            if repetida:
                return jsonify(ok=False, error=f"Esa factura ya está registrada (compra #{repetida[0]})."), 400

        if editar_id:
            cur.execute("SELECT estado, fecha FROM compras WHERE id = %s FOR UPDATE", (editar_id,))
            vieja = cur.fetchone()
            if not vieja or vieja[0] == "Anulada":
                return jsonify(ok=False, error="Esa compra no existe o está anulada."), 400
            if vieja[1] and vieja[1].date() == fecha.date():
                fecha = vieja[1]                      # misma fecha: se conserva la hora original
            # Sale del stock lo que había entrado con la versión anterior, y se borran sus líneas
            cur.execute("SELECT producto_id, cantidad FROM compras_detalle WHERE compra_id = %s", (editar_id,))
            for pid_v, cant_v in cur.fetchall():
                cur.execute("""INSERT INTO inventario_movimientos (producto_id, fecha, tipo, cantidad, referencia, compra_id)
                               VALUES (%s, %s, 'C', %s, %s, %s)""",
                            (pid_v, ahora, -float(cant_v), f"Edición de compra #{editar_id} (antes)", editar_id))
            cur.execute("DELETE FROM compras_detalle WHERE compra_id = %s", (editar_id,))
            cur.execute("""UPDATE compras SET fecha = %s, proveedor_id = %s, proveedor_nombre = %s, proveedor_cedula = %s,
                                              con_factura = %s, factura = %s, subtotal = %s, descuento = %s, iva = %s,
                                              total = %s, nota = %s WHERE id = %s""",
                        (fecha, prov_id, nombre, cedula or None, con_factura, factura if con_factura else None,
                         subtotal, descuento, iva_total, total, nota or None, editar_id))
            compra_id = editar_id
        else:
            cur.execute("""INSERT INTO compras (fecha, proveedor_id, proveedor_nombre, proveedor_cedula,
                                                con_factura, factura, subtotal, descuento, iva, total, nota)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (fecha, prov_id, nombre, cedula or None, con_factura, factura if con_factura else None,
                         subtotal, descuento, iva_total, total, nota or None))
            compra_id = cur.fetchone()[0]
        for pid, cant, costo, desc, iva, base, iva_monto, tot, _ in lineas:
            cur.execute("""INSERT INTO compras_detalle (compra_id, producto_id, cantidad, costo_unitario,
                                                        descuento, iva_pct, subtotal, iva, total)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (compra_id, pid, cant, costo, desc, iva, base, iva_monto, tot))
            # Entra al stock
            cur.execute("""INSERT INTO inventario_movimientos (producto_id, fecha, tipo, cantidad, referencia, compra_id)
                           VALUES (%s, %s, 'C', %s, %s, %s)""",
                        (pid, ahora if editar_id else fecha, cant,
                         f"Edición de compra #{compra_id} (ahora)" if editar_id else f"Compra #{compra_id}", compra_id))
            if not editar_id:
                cur.execute("""INSERT INTO inventario_semanal (producto_id, fecha_semana, cantidad_disponible)
                               VALUES (%s, %s, %s)""", (pid, fecha, int(round(cant))))
        # «Lo compro como otro producto»: se guarda la equivalencia junto con la compra
        eq = d.get("equivalencia") or {}
        try:
            v_id, b_id, fac = int(eq.get("producto_id")), int(eq.get("base_id")), _num(eq.get("factor"), 0)
        except (TypeError, ValueError):
            v_id = None
        if v_id and v_id != b_id and fac > 0:
            cur.execute("""INSERT INTO producto_equivalencias (producto_id, base_id, factor) VALUES (%s, %s, %s)
                           ON CONFLICT (producto_id) DO UPDATE SET base_id = EXCLUDED.base_id, factor = EXCLUDED.factor""",
                        (v_id, b_id, fac))
        conn.commit()
    return jsonify(ok=True, id=compra_id, editada=bool(editar_id))


@compras_bp.route("/inventario/compras/<int:cid>/linea/<int:lid>/corregir", methods=["POST"])
def compra_corregir_linea(cid, lid):
    """Corrige cantidad y costo de UNA línea (error de digitación) sin anular la compra.
    Recalcula la línea y los totales de la compra, y ajusta el stock solo con la diferencia."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT estado FROM compras WHERE id = %s FOR UPDATE", (cid,))
        fila = cur.fetchone()
        if not fila:
            abort(404)
        if fila[0] == "Anulada":
            flash("Esta compra está anulada; no se puede corregir.", "warning")
            return redirect(url_for("compras_bp.compra_detalle", cid=cid))
        cur.execute("""SELECT d.producto_id, d.cantidad, d.costo_unitario, d.descuento, d.iva_pct, p.unidad, p.nombre
                       FROM compras_detalle d JOIN productos p ON p.id = d.producto_id
                       WHERE d.id = %s AND d.compra_id = %s""", (lid, cid))
        lin = cur.fetchone()
        if not lin:
            abort(404)
        pid, cant_vieja, _, desc, iva_pct, unidad, nombre = lin
        cant, costo = _num(request.form.get("cantidad"), -1), _num(request.form.get("costo"), -1)
        if cant <= 0 or costo < 0:
            flash("Revisá la cantidad y el costo: tienen que ser números mayores que cero.", "danger")
            return redirect(url_for("compras_bp.compra_detalle", cid=cid))
        if (unidad or "").strip().lower() in ("gramo", "gramos"):   # en pantalla va en kg y ₡/kg
            cant, costo = cant * 1000, costo / 1000
        base_l = round(cant * costo - float(desc or 0), 2)
        iva_l = round(base_l * float(iva_pct or 0) / 100, 2)
        cur.execute("""UPDATE compras_detalle SET cantidad = %s, costo_unitario = %s, subtotal = %s, iva = %s, total = %s
                       WHERE id = %s""", (cant, costo, base_l, iva_l, round(base_l + iva_l, 2), lid))
        # Totales de la compra, a partir de sus líneas
        cur.execute("""UPDATE compras SET subtotal = t.bruto, descuento = t.desc, iva = t.iva, total = t.total
                       FROM (SELECT COALESCE(SUM(cantidad * costo_unitario), 0) bruto, COALESCE(SUM(descuento), 0) desc,
                                    COALESCE(SUM(iva), 0) iva, COALESCE(SUM(total), 0) total
                             FROM compras_detalle WHERE compra_id = %s) t
                       WHERE compras.id = %s""", (cid, cid))
        dif = cant - float(cant_vieja)
        if abs(dif) > 1e-9:            # el stock se corrige solo con la diferencia
            cur.execute("""INSERT INTO inventario_movimientos (producto_id, fecha, tipo, cantidad, referencia, compra_id)
                           VALUES (%s, %s, 'C', %s, %s, %s)""",
                        (pid, _ahora_cr(), dif, f"Corrige compra #{cid}", cid))
        conn.commit()
    flash(f"{nombre}: línea corregida. Se actualizaron el total de la compra y el inventario.", "success")
    return redirect(url_for("compras_bp.compra_detalle", cid=cid))


@compras_bp.route("/inventario/compras/<int:cid>/anular", methods=["POST"])
def compra_anular(cid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT estado FROM compras WHERE id = %s FOR UPDATE", (cid,))
        fila = cur.fetchone()
        if not fila:
            abort(404)
        if fila[0] == "Anulada":
            flash(f"La compra #{cid} ya estaba anulada.", "warning")
        else:
            ahora = _ahora_cr()
            cur.execute("SELECT producto_id, cantidad FROM compras_detalle WHERE compra_id = %s", (cid,))
            for pid, cant in cur.fetchall():
                # Sale del stock lo que había entrado con esta compra
                cur.execute("""INSERT INTO inventario_movimientos (producto_id, fecha, tipo, cantidad, referencia, compra_id)
                               VALUES (%s, %s, 'C', %s, %s, %s)""",
                            (pid, ahora, -float(cant), f"Anula compra #{cid}", cid))
            cur.execute("UPDATE compras SET estado = 'Anulada' WHERE id = %s", (cid,))
            conn.commit()
            flash(f"Compra #{cid} anulada. Sus cantidades salieron del stock.", "success")
    return redirect(url_for("compras_bp.compra_detalle", cid=cid))
