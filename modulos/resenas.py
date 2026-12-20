# -*- coding: utf-8 -*-
"""Reseñas del pedido, al estilo Uber Eats.

Al abrir la tienda sale una FRANJA pequeña abajo ("¿Qué tal tu pedido del domingo? Calificar ›").
Si la toca, se abre la pantalla estilo Uber Eats: día y hora, fotos, productos y total; entrega con
👍/👎 (solo domicilio), productos con 1–5 estrellas, opciones según la nota y comentario; Enviar.
La ✕ de la franja la esconde solo en esa visita; «Ahora no» o ✕ de la pantalla: no vuelve a salir
para ese pedido. Solo el último pedido: si ya se calificó o se cerró, no sale nada.

Identidad del cliente (nunca solo por número de celular, para que nadie vea pedidos ajenos):
  1) sesión de su cuenta de la tienda, 2) el token secreto de su último pedido guardado en
  el celular, o 3) la suscripción de notificaciones de ese celular.

En el Admin: Clientes → Reseñas, y una alerta roja en Inicio cuando alguien no quedó contento.
"""
from flask import Blueprint, jsonify, request, session, render_template, redirect, url_for
from db.conexion import obtener_conexion

resenas_bp = Blueprint("resenas_bp", __name__)

ID_EXPRESS = 118
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]
CARITAS = {1: "★", 2: "★★", 3: "★★★", 4: "★★★★", 5: "★★★★★"}
DIAS_C = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
MESES_C = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def _negocio():
    try:
        from modulos import negocio
        return negocio.marca()["nombre"]
    except Exception:
        return "Ecoltura"
ETIQUETAS_BIEN = ["Todo fresco", "Llegó a tiempo", "Buen trato", "Bien empacado"]
ETIQUETAS_MAL = ["Llegó tarde", "Faltó algo", "Algo no estaba bien", "Mal empacado"]


def asegurar_tablas():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            # puntos: 1 a 5; 0 = el cliente cerró la tarjeta sin calificar (no se le vuelve a pedir)
            cur.execute("""CREATE TABLE IF NOT EXISTS resenas (
                               id SERIAL PRIMARY KEY,
                               pedido_id INTEGER UNIQUE NOT NULL,
                               cliente_id INTEGER,
                               puntos SMALLINT NOT NULL DEFAULT 0,
                               etiquetas TEXT,
                               comentario TEXT,
                               creado TIMESTAMP DEFAULT NOW(),
                               actualizado TIMESTAMP DEFAULT NOW(),
                               atendida BOOLEAN NOT NULL DEFAULT FALSE)""")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_resenas_creado ON resenas (creado)")
            # Entrega: 1 = 👍, -1 = 👎, vacío = no calificó (o fue retiro en feria)
            cur.execute("ALTER TABLE resenas ADD COLUMN IF NOT EXISTS entrega SMALLINT")
            conn.commit()
    except Exception as e:
        print("No se pudo asegurar la tabla de reseñas:", e, flush=True)


asegurar_tablas()


def _celular(v):
    d = "".join(c for c in str(v or "") if c.isdigit())
    return d[-8:] if len(d) >= 8 else ""


def _cliente(cur, data):
    """(cliente_id, celular de 8 dígitos) del que abre la tienda, o (None, '') si no se sabe."""
    cid = session.get("cuenta_id")
    if cid:
        cur.execute("""SELECT cliente_id, celular FROM cuentas_clientes
                       WHERE id = %s AND activa AND verificada""", (cid,))
        f = cur.fetchone()
        if f and (f[0] or _celular(f[1])):
            return f[0], _celular(f[1])
    token = (data.get("token") or "").strip()
    if token and len(token) >= 16:
        cur.execute("SELECT cliente_id, celular FROM pedidos WHERE token = %s", (token,))
        f = cur.fetchone()
        if f and (f[0] or _celular(f[1])):
            return f[0], _celular(f[1])
    endpoint = (data.get("endpoint") or "").strip()
    if endpoint:
        cur.execute("""SELECT cliente_id, celular FROM push_subscriptions
                       WHERE endpoint = %s AND tipo = 'cliente' AND COALESCE(activo, TRUE)""", (endpoint,))
        f = cur.fetchone()
        if f and (f[0] or _celular(f[1])):
            return f[0], _celular(f[1])
    return None, ""


def _ultimo_pedido(cur, cliente_id, cel):
    """El último pedido ENTREGADO del cliente (o None)."""
    cur.execute("""
        SELECT p.id, COALESCE(p.en_ruta_en, p.gestionado, p.creado), p.cliente_id,
               COALESCE(v.total, p.total_estimado, 0), COALESCE(p.entrega, 'domicilio')
        FROM pedidos p LEFT JOIN ventas v ON v.id = p.venta_id
        WHERE p.estado = 'Resuelto'
          AND (p.cliente_id = %s
               OR (%s <> '' AND RIGHT(REGEXP_REPLACE(COALESCE(p.celular, ''), '[^0-9]', '', 'g'), 8) = %s))
        ORDER BY p.id DESC LIMIT 1""", (cliente_id or 0, cel, cel))
    return cur.fetchone()


def _cantidad(c, unidad):
    c = float(c or 0)
    if (unidad or "").strip().lower().startswith("gramo"):
        return (f"{c / 1000:g} kg" if c >= 1000 else f"{c:g} g")
    return f"{c:g}"


@resenas_bp.route("/api/pedido/resena/pendiente", methods=["POST"])
def resena_pendiente():
    data = request.get_json(silent=True) or {}
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cliente_id, cel = _cliente(cur, data)
        if not cliente_id and not cel:
            return jsonify(ok=False)
        ped = _ultimo_pedido(cur, cliente_id, cel)
        if not ped:
            return jsonify(ok=False)
        pid, fecha, _, total, entrega = ped
        cur.execute("SELECT 1 FROM resenas WHERE pedido_id = %s", (pid,))
        if cur.fetchone():
            return jsonify(ok=False)                  # ya calificado o cerrado: no se insiste
        cur.execute("""SELECT pr.id, pr.nombre, pr.unidad, d.cantidad
                       FROM pedidos_detalle d JOIN productos pr ON pr.id = d.producto_id
                       WHERE d.pedido_id = %s AND d.producto_id <> %s ORDER BY d.id""", (pid, ID_EXPRESS))
        items = [{"id": r[0], "nombre": r[1], "cantidad": _cantidad(r[3], r[2]),
                  "foto": f"/foto/producto/{r[0]}.jpg"} for r in cur.fetchall()]
    dia = f"{DIAS[fecha.weekday()]} {fecha.day} de {MESES[fecha.month - 1]}" if fecha else ""
    cuando = ""
    if fecha:
        h = fecha.hour % 12 or 12
        cuando = (f"{DIAS_C[fecha.weekday()]}, {fecha.day} de {MESES_C[fecha.month - 1]} a las "
                  f"{h}:{fecha.minute:02d} {'a. m.' if fecha.hour < 12 else 'p. m.'}")
    return jsonify(ok=True, pedido_id=pid, dia=dia, dia_corto=DIAS[fecha.weekday()] if fecha else "",
                   cuando=cuando, negocio=_negocio(), total=float(total or 0), entrega=entrega,
                   items=items, bien=ETIQUETAS_BIEN, mal=ETIQUETAS_MAL)


@resenas_bp.route("/api/pedido/resena/guardar", methods=["POST"])
def resena_guardar():
    data = request.get_json(silent=True) or {}
    try:
        pid = int(data.get("pedido_id"))
        puntos = int(data.get("puntos"))
    except (TypeError, ValueError):
        return jsonify(ok=False), 400
    if not 0 <= puntos <= 5:
        return jsonify(ok=False), 400
    validas = set(ETIQUETAS_BIEN + ETIQUETAS_MAL)
    etiquetas = ", ".join(e for e in (data.get("etiquetas") or []) if e in validas)[:300]
    comentario = (data.get("comentario") or "").strip()[:1000]
    try:
        ent = int(data.get("entrega")) if data.get("entrega") is not None else None
    except (TypeError, ValueError):
        ent = None
    ent = ent if ent in (-1, 1) else None
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cliente_id, cel = _cliente(cur, data)
        ped = _ultimo_pedido(cur, cliente_id, cel) if (cliente_id or cel) else None
        if not ped or ped[0] != pid:                  # solo su último pedido
            return jsonify(ok=False), 403
        cur.execute("""INSERT INTO resenas (pedido_id, cliente_id, puntos, etiquetas, comentario, entrega)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (pedido_id) DO UPDATE SET
                           puntos = CASE WHEN EXCLUDED.puntos > 0 THEN EXCLUDED.puntos ELSE resenas.puntos END,
                           etiquetas = COALESCE(NULLIF(EXCLUDED.etiquetas, ''), resenas.etiquetas),
                           comentario = COALESCE(NULLIF(EXCLUDED.comentario, ''), resenas.comentario),
                           entrega = COALESCE(EXCLUDED.entrega, resenas.entrega),
                           actualizado = NOW()""",
                    (pid, ped[2] or cliente_id, puntos, etiquetas or None, comentario or None, ent))
        conn.commit()
    return jsonify(ok=True)


# ─────────────── Admin ───────────────

def resenas_por_atender(cur):
    """Cuántos clientes no quedaron contentos (😞 o 😕) y todavía nadie los atendió (para el Inicio)."""
    cur.execute("SELECT COUNT(*) FROM resenas r WHERE ((r.puntos BETWEEN 1 AND 2) OR r.entrega = -1) AND NOT r.atendida")
    return cur.fetchone()[0]


@resenas_bp.route("/admin/resenas")
def resenas_lista():
    filtro = request.args.get("ver", "todas")
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT COUNT(*) FILTER (WHERE puntos > 0), ROUND(AVG(puntos) FILTER (WHERE puntos > 0), 1),
                              COUNT(*) FILTER (WHERE ((r.puntos BETWEEN 1 AND 2) OR r.entrega = -1) AND NOT r.atendida)
                       FROM resenas r""")
        n, promedio, por_atender = cur.fetchone()
        donde = "((r.puntos BETWEEN 1 AND 2) OR r.entrega = -1) AND NOT r.atendida" if filtro == "atender" else "r.puntos > 0"
        cur.execute(f"""
            SELECT r.id, r.pedido_id, r.puntos, COALESCE(r.etiquetas, ''), COALESCE(r.comentario, ''),
                   r.actualizado, r.atendida, COALESCE(c.nombre, p.nombre_contacto, ''),
                   COALESCE(NULLIF(c.celular, ''), p.celular, ''), r.entrega
            FROM resenas r JOIN pedidos p ON p.id = r.pedido_id
            LEFT JOIN clientes c ON c.id = COALESCE(r.cliente_id, p.cliente_id)
            WHERE {donde} ORDER BY r.actualizado DESC LIMIT 200""")
        filas = [{"id": f[0], "pedido": f[1], "puntos": f[2], "carita": CARITAS.get(f[2], ""),
                  "etiquetas": f[3], "comentario": f[4], "fecha": f[5].strftime("%d/%m/%Y %H:%M") if f[5] else "",
                  "atendida": f[6], "cliente": f[7], "wa": "506" + _celular(f[8]) if _celular(f[8]) else "",
                  "entrega": {1: "👍 Entrega", -1: "👎 Entrega"}.get(f[9], ""),
                  "mala": (1 <= (f[2] or 0) <= 2) or f[9] == -1}
                 for f in cur.fetchall()]
    return render_template("resenas.html", filas=filas, n=n or 0, promedio=promedio, por_atender=por_atender or 0,
                           filtro=filtro)


@resenas_bp.route("/admin/resenas/<int:rid>/atendida", methods=["POST"])
def resena_atendida(rid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE resenas SET atendida = TRUE WHERE id = %s", (rid,))
        conn.commit()
    return redirect(url_for("resenas_bp.resenas_lista", ver=request.args.get("ver", "todas")))
