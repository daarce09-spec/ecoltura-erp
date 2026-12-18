# -*- coding: utf-8 -*-
"""
Recordatorios de compra por WhatsApp.

Ya no se mandan notificaciones de la página (la gente no instala la app o se le pierden).
Ahora el Admin arma la lista de a quién le toca hoy, y cada botón abre WhatsApp con el
mensaje listo para que Sandoval lo mande desde el celular de Ecoltura (desde la app de
WhatsApp Business no cobra Meta). Al tocar el botón se anota como "enviado".

Los recordatorios se mandan los jueves, para la entrega del viernes: la lista toma en cuenta
a quién le toca para el próximo viernes (si se genera otro día, también apunta a ese viernes).

Cada cuánto se le recuerda a un cliente: clientes.dias_recordatorio (editable en Clientes
y aquí mismo).
  - Vacío → se calcula con su historial de compras.
  - 0     → no recordarle.
La primera vez que arranca este código se llena el campo de todos los clientes con compras
según su historial (los que ya tenían un número no se tocan).

Apodo: clientes.apodo. El mensaje usa el apodo; si no tiene, el primer nombre.
"""
import re
from datetime import timedelta
from urllib.parse import quote
from flask import Blueprint, render_template, jsonify, request
from db.conexion import obtener_conexion

recordatorios_bp = Blueprint("recordatorios_bp", __name__)

MENSAJE = ("Hola hola {apodo}, cómo está? Este es un mensaje recordatorio por si necesitas "
           "algo para esta semana con mucho gusto!\nwww.ecoltura.com")
DIAS_UNA_COMPRA = 7      # con una sola compra no hay historial: semanal, como las entregas
DIAS_MINIMO = 7
DIAS_MAXIMO = 56         # 8 semanas
DIA_ENTREGA = 4          # viernes (lunes = 0): los recordatorios se mandan antes (los jueves)
DIAS_LEJANO = 60         # si hace más de esto que no compra, va en una lista aparte

# Cada cuántos días compra cada cliente: la mediana de los días entre sus últimas 11 compras
# (un día con varias ventas cuenta como una), redondeada a semanas, entre 7 y 56.
SQL_FRECUENCIA = f"""
    WITH compras AS (
        SELECT cliente_id, fecha_venta::date AS dia
        FROM ventas
        WHERE cliente_id IS NOT NULL AND fecha_venta IS NOT NULL
          AND COALESCE(estado, '') <> 'Anulado'
        GROUP BY 1, 2
    ),
    ultimas AS (
        SELECT cliente_id, dia,
               ROW_NUMBER() OVER (PARTITION BY cliente_id ORDER BY dia DESC) AS n
        FROM compras
    ),
    saltos AS (
        SELECT cliente_id,
               dia - LEAD(dia) OVER (PARTITION BY cliente_id ORDER BY dia DESC) AS salto
        FROM ultimas WHERE n <= 11
    ),
    mediana AS (
        SELECT cliente_id,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY salto) AS dias
        FROM saltos WHERE salto IS NOT NULL
        GROUP BY cliente_id
    )
    SELECT u.cliente_id,
           CASE WHEN m.dias IS NULL THEN {DIAS_UNA_COMPRA}
                ELSE LEAST({DIAS_MAXIMO}, GREATEST({DIAS_MINIMO}, (ROUND(m.dias / 7.0) * 7)::int))
           END AS dias
    FROM (SELECT DISTINCT cliente_id FROM compras) u
    LEFT JOIN mediana m ON m.cliente_id = u.cliente_id
"""


def asegurar_tablas():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS dias_recordatorio INTEGER")
            cur.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS apodo VARCHAR(60)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS notificaciones_historial (
                    id         SERIAL PRIMARY KEY,
                    cliente_id INTEGER,
                    mensaje    TEXT,
                    enviado    BOOLEAN DEFAULT FALSE,
                    leido      BOOLEAN DEFAULT FALSE,
                    creado     TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("ALTER TABLE notificaciones_historial ADD COLUMN IF NOT EXISTS canal VARCHAR(20)")
            cur.execute("""CREATE TABLE IF NOT EXISTS ajustes_hechos (
                               nombre VARCHAR(80) PRIMARY KEY, creado TIMESTAMP DEFAULT NOW())""")
            conn.commit()
            # Una sola vez: llenar los días según el historial (sin tocar los que ya tienen número)
            cur.execute("""INSERT INTO ajustes_hechos (nombre) VALUES ('dias_recordatorio_historial')
                           ON CONFLICT (nombre) DO NOTHING""")
            if cur.rowcount == 1:
                cur.execute(f"""
                    UPDATE clientes c SET dias_recordatorio = f.dias
                    FROM ({SQL_FRECUENCIA}) f
                    WHERE f.cliente_id = c.id AND c.dias_recordatorio IS NULL
                """)
                print(f"Recordatorios: días según historial llenados en {cur.rowcount} clientes.")
            conn.commit()
    except Exception as ex:
        print("No se pudo preparar Recordatorios:", ex)


asegurar_tablas()


# ─────────────────────────────────────────────
#  Ayudas
# ─────────────────────────────────────────────
def _cel8(celular):
    d = re.sub(r"\D", "", celular or "")
    if len(d) > 8 and d.startswith("506"):
        d = d[3:]
    return d if len(d) == 8 else ""


def _como_llamarle(apodo, nombre):
    apodo = (apodo or "").strip()
    if apodo:
        return apodo
    return ((nombre or "").strip().split(" ") or [""])[0].strip().title()


def mensaje_para(apodo, nombre):
    return MENSAJE.format(apodo=_como_llamarle(apodo, nombre))


def enlace_whatsapp(celular, mensaje):
    cel8 = _cel8(celular)
    return f"https://wa.me/506{cel8}?text={quote(mensaje)}" if cel8 else ""


def _hace(dias):
    if dias is None:
        return ""
    if dias <= 0:
        return "hoy"
    if dias == 1:
        return "ayer"
    if dias < 14:
        return f"hace {dias} días"
    if dias < 60:
        return f"hace {round(dias / 7)} semanas"
    return f"hace {round(dias / 30)} meses"


def _ficha(r, hoy, enviado_hoy):
    cid, nombre, apodo, celular, dias, auto, ultima, compras, ultimo_rec, abierto = r
    mensaje = mensaje_para(apodo, nombre)
    sin = (hoy - ultima).days if ultima else None
    return {
        "cliente_id": cid, "nombre": nombre, "apodo": apodo or "",
        "llamarle": _como_llamarle(apodo, nombre),
        "dias": dias, "dias_auto": auto,
        "ultima": _hace(sin), "dias_sin_comprar": sin, "compras": compras,
        "ultimo_recordatorio": _hace((hoy - ultimo_rec.date()).days) if ultimo_rec else "",
        "pedido_abierto": bool(abierto),
        "mensaje": mensaje, "link": enlace_whatsapp(celular, mensaje),
        "enviado": enviado_hoy,
    }


def _hoy(cur):
    """La fecha de hoy en Costa Rica (la base trabaja en esa hora; el servidor puede estar en otra)."""
    cur.execute("SELECT CURRENT_DATE")
    return cur.fetchone()[0]


def _clientes_con_compras(cur, cliente_id=None):
    cur.execute(f"""
        WITH frec AS ({SQL_FRECUENCIA}),
        ult AS (
            SELECT cliente_id, MAX(fecha_venta)::date AS ultima,
                   COUNT(DISTINCT fecha_venta::date) AS compras
            FROM ventas
            WHERE cliente_id IS NOT NULL AND COALESCE(estado, '') <> 'Anulado'
            GROUP BY 1
        ),
        rec AS (
            SELECT cliente_id, MAX(creado) AS ultimo
            FROM notificaciones_historial
            WHERE enviado AND canal = 'whatsapp'
            GROUP BY 1
        ),
        abiertos AS (
            SELECT DISTINCT cliente_id FROM pedidos
            WHERE estado = 'Pendiente' AND cliente_id IS NOT NULL
        )
        SELECT c.id, c.nombre, c.apodo, c.celular,
               COALESCE(c.dias_recordatorio, f.dias) AS dias,
               c.dias_recordatorio IS NULL AS auto,
               u.ultima, u.compras, r.ultimo, a.cliente_id IS NOT NULL AS abierto
        FROM clientes c
        JOIN ult u ON u.cliente_id = c.id
        LEFT JOIN frec f ON f.cliente_id = c.id
        LEFT JOIN rec r ON r.cliente_id = c.id
        LEFT JOIN abiertos a ON a.cliente_id = c.id
        WHERE (%s IS NULL OR c.id = %s)
        ORDER BY c.nombre
    """, (cliente_id, cliente_id))
    return cur.fetchall()


def _proxima_entrega(hoy):
    """El próximo viernes (hoy mismo si es viernes)."""
    return hoy + timedelta(days=(DIA_ENTREGA - hoy.weekday()) % 7)


def _le_toca(dias, ultima, ultimo_rec, hoy):
    """¿Hay que recordarle para la entrega de esta semana (el próximo viernes)?
    Sin recordatorio desde su última compra: si para ese viernes ya se cumplen sus días.
    Si ya se le recordó y no ha comprado: otra vez cuando se cumplan sus días desde ese aviso."""
    if not dias or dias <= 0 or not ultima:
        return False
    entrega = _proxima_entrega(hoy)
    if ultimo_rec and ultimo_rec.date() >= ultima:
        return ultimo_rec.date() + timedelta(days=dias) <= entrega
    # +2: si la compra quedó anotada en sábado o domingo, igual cuenta para ese viernes
    return ultima + timedelta(days=dias) <= entrega + timedelta(days=2)


# ─────────────────────────────────────────────
#  PÁGINA PRINCIPAL
# ─────────────────────────────────────────────
@recordatorios_bp.route("/recordatorios")
def recordatorios():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, nombre, apodo, celular FROM clientes
            WHERE COALESCE(celular, '') <> ''
            ORDER BY nombre
        """)
        clientes = [{"id": r[0], "nombre": r[1], "apodo": r[2] or "",
                     "link": enlace_whatsapp(r[3], mensaje_para(r[2], r[1]))}
                    for r in cur.fetchall() if _cel8(r[3])]

        cur.execute("""
            SELECT nh.creado, c.nombre, nh.mensaje, nh.enviado, COALESCE(nh.canal, 'notificacion')
            FROM notificaciones_historial nh
            JOIN clientes c ON c.id = nh.cliente_id
            ORDER BY nh.creado DESC
            LIMIT 80
        """)
        historial = cur.fetchall()

    return render_template("recordatorios.html", clientes=clientes, historial=historial)


# ─────────────────────────────────────────────
#  API: a quién le toca recordar hoy
# ─────────────────────────────────────────────
@recordatorios_bp.route("/api/recordatorios/preview")
def recordatorios_preview():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        hoy = _hoy(cur)
        filas = _clientes_con_compras(cur)
        cur.execute("""SELECT DISTINCT cliente_id FROM notificaciones_historial
                       WHERE enviado AND canal = 'whatsapp' AND creado::date = CURRENT_DATE""")
        enviados_hoy = {r[0] for r in cur.fetchall()}

    toca, lejanos, con_pedido, sin_celular = [], [], 0, 0
    for r in filas:
        cid, celular, dias, ultima, ultimo_rec, abierto = r[0], r[3], r[4], r[6], r[8], r[9]
        enviado = cid in enviados_hoy
        # Los que ya se mandaron hoy se quedan en la lista (marcados) para ver el avance
        if not enviado:
            if abierto:
                if _le_toca(dias, ultima, ultimo_rec, hoy):
                    con_pedido += 1
                continue
            if not _le_toca(dias, ultima, ultimo_rec, hoy):
                continue
        if not _cel8(celular):
            sin_celular += 1
            continue
        ficha = _ficha(r, hoy, enviado)
        if ficha["dias_sin_comprar"] is not None and ficha["dias_sin_comprar"] > DIAS_LEJANO:
            lejanos.append(ficha)
        else:
            toca.append(ficha)

    toca.sort(key=lambda f: (f["enviado"], -(f["dias_sin_comprar"] or 0)))
    lejanos.sort(key=lambda f: (f["enviado"], f["dias_sin_comprar"] or 0))
    entrega = _proxima_entrega(hoy)
    meses = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
             "septiembre", "octubre", "noviembre", "diciembre")
    return jsonify({"toca": toca, "lejanos": lejanos, "con_pedido": con_pedido,
                    "sin_celular": sin_celular,
                    "entrega": f"viernes {entrega.day} de {meses[entrega.month - 1]}"})


# ─────────────────────────────────────────────
#  API: se tocó el botón de WhatsApp → queda como enviado
# ─────────────────────────────────────────────
@recordatorios_bp.route("/api/recordatorios/marcar-enviado", methods=["POST"])
def recordatorios_marcar_enviado():
    data = request.get_json(force=True, silent=True) or {}
    cliente_id = data.get("cliente_id")
    if not cliente_id:
        return jsonify({"ok": False, "error": "Falta el cliente"}), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT nombre, apodo FROM clientes WHERE id = %s", (cliente_id,))
        fila = cur.fetchone()
        if not fila:
            return jsonify({"ok": False, "error": "Ese cliente no existe"}), 404
        # Si ya se marcó hoy, no se duplica
        cur.execute("""SELECT 1 FROM notificaciones_historial
                       WHERE cliente_id = %s AND enviado AND canal = 'whatsapp'
                         AND creado::date = CURRENT_DATE LIMIT 1""", (cliente_id,))
        if not cur.fetchone():
            # leido = TRUE: estos no son avisos de la página (así la tienda no los muestra)
            cur.execute("""INSERT INTO notificaciones_historial (cliente_id, mensaje, enviado, leido, canal)
                           VALUES (%s, %s, TRUE, TRUE, 'whatsapp')""",
                        (cliente_id, mensaje_para(fila[1], fila[0])))
        conn.commit()
    return jsonify({"ok": True})


@recordatorios_bp.route("/api/recordatorios/desmarcar", methods=["POST"])
def recordatorios_desmarcar():
    """Por si se tocó sin querer: quita el "enviado" de hoy."""
    data = request.get_json(force=True, silent=True) or {}
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""DELETE FROM notificaciones_historial
                       WHERE cliente_id = %s AND canal = 'whatsapp' AND creado::date = CURRENT_DATE""",
                    (data.get("cliente_id"),))
        conn.commit()
    return jsonify({"ok": True})


# ─────────────────────────────────────────────
#  API: cambiar apodo y cada cuántos días, desde la lista
# ─────────────────────────────────────────────
@recordatorios_bp.route("/api/recordatorios/cliente/<int:cliente_id>", methods=["POST"])
def recordatorios_guardar_cliente(cliente_id):
    data = request.get_json(force=True, silent=True) or {}
    apodo = (data.get("apodo") or "").strip()[:60] or None
    dias = str(data.get("dias", "")).strip()
    if dias and not dias.isdigit():
        return jsonify({"ok": False, "error": "Los días tienen que ser un número"}), 400
    dias = int(dias) if dias else None
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE clientes SET apodo = %s, dias_recordatorio = %s WHERE id = %s",
                    (apodo, dias, cliente_id))
        conn.commit()
        filas = _clientes_con_compras(cur, cliente_id)
        cur.execute("""SELECT 1 FROM notificaciones_historial WHERE cliente_id = %s AND enviado
                       AND canal = 'whatsapp' AND creado::date = CURRENT_DATE""", (cliente_id,))
        enviado = bool(cur.fetchone())
        cur.execute("SELECT nombre, celular FROM clientes WHERE id = %s", (cliente_id,))
        nombre, celular = cur.fetchone() or ("", "")
        hoy = _hoy(cur)
    if filas:
        return jsonify({"ok": True, "cliente": _ficha(filas[0], hoy, enviado)})
    mensaje = mensaje_para(apodo, nombre)
    return jsonify({"ok": True, "cliente": {"cliente_id": cliente_id, "apodo": apodo or "",
                                            "llamarle": _como_llamarle(apodo, nombre), "dias": dias,
                                            "mensaje": mensaje, "link": enlace_whatsapp(celular, mensaje)}})


# ─────────────────────────────────────────────
#  Avisos viejos de la página (notificaciones push): ya no se usan.
#  Se dejan las direcciones porque la tienda todavía las consulta; siempre dicen "nada".
# ─────────────────────────────────────────────
@recordatorios_bp.route("/api/recordatorios/pendiente")
def recordatorios_pendiente():
    return jsonify({"pendiente": False})


@recordatorios_bp.route("/api/recordatorios/marcar-leido/<int:notif_id>", methods=["POST"])
def recordatorios_marcar_leido(notif_id):
    return jsonify({"ok": True})
