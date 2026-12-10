# -*- coding: utf-8 -*-
"""
Cuentas de clientes en la tienda (correo + contraseña).

  POST /api/cuenta/registro      → crea la cuenta y manda el correo para confirmarla
  GET  /cuenta/verificar/<token> → confirma el correo y deja la sesión iniciada
  POST /api/cuenta/ingresar      → inicia sesión
  POST /api/cuenta/salir         → cierra sesión
  GET  /api/cuenta/yo            → datos de la cuenta con sesión iniciada (o ok:false)
  POST /api/cuenta/olvide        → manda un enlace para poner una contraseña nueva
  GET/POST /cuenta/restablecer/<token> → página para poner la contraseña nueva

Comprar sin cuenta sigue igual. La cuenta queda unida a la ficha del cliente que ya
tenía ese celular (o se crea una nueva). Las contraseñas se guardan cifradas (nadie
puede verlas). Los correos salen por Resend (variable RESEND_API_KEY).
"""
import os
import json
import time
import secrets
import threading
import urllib.request
from html import escape

from flask import Blueprint, request, jsonify, session, redirect, render_template
from werkzeug.security import generate_password_hash, check_password_hash

from db.conexion import obtener_conexion
from modulos.correo import correo_valido
from modulos.tienda import web_publica as tienda

cuentas_bp = Blueprint("cuentas_bp", __name__)

SITIO = "https://www.ecoltura.com"
VENCE_VERIFICAR = 48 * 3600       # el enlace para confirmar el correo dura 2 días
VENCE_RESTABLECER = 3600          # el de contraseña nueva, 1 hora
CLAVE_MIN = 8

# Límites por conexión (anti-bots), junto con los demás de la tienda
tienda._LIMITES.setdefault("cuenta_registro", (5, 3600))    # 5 cuentas por hora
tienda._LIMITES.setdefault("cuenta_ingreso", (10, 600))     # 10 intentos de entrar cada 10 min
tienda._LIMITES.setdefault("cuenta_correo", (5, 3600))      # 5 correos de "olvidé" por hora


def asegurar_tabla():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS cuentas_clientes (
                    id              SERIAL PRIMARY KEY,
                    cliente_id      INTEGER,
                    correo          VARCHAR(120) NOT NULL,
                    nombre          VARCHAR(120),
                    celular         VARCHAR(20),
                    clave_hash      TEXT NOT NULL,
                    verificada      BOOLEAN NOT NULL DEFAULT FALSE,
                    token_verificar VARCHAR(80),
                    token_verificar_hasta TIMESTAMP,
                    token_clave     VARCHAR(80),
                    token_clave_hasta TIMESTAMP,
                    activa          BOOLEAN NOT NULL DEFAULT TRUE,
                    creada          TIMESTAMP NOT NULL DEFAULT NOW(),
                    ultimo_ingreso  TIMESTAMP
                )
            """)
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_cuentas_clientes_correo ON cuentas_clientes (LOWER(correo))")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_cuentas_clientes_cliente ON cuentas_clientes (cliente_id)")
            conn.commit()
    except Exception as ex:
        print("No se pudo asegurar la tabla de cuentas:", ex)


asegurar_tabla()


# ── Correos ────────────────────────────────────────────────────────
def _mandar_correo(destino, asunto, titulo, texto, boton, enlace, pie="Si no fuiste vos, podés ignorar este correo."):
    key = os.environ.get("RESEND_API_KEY", "").strip()
    if not key:
        print("Cuenta: falta RESEND_API_KEY; no se mandó el correo.")
        return
    F = "font-family:Arial,Helvetica,sans-serif;"
    html = f"""<!DOCTYPE html><html><body style="margin:0;background:#F2F3EF;padding:24px 12px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:480px;background:#ffffff;border-radius:14px;">
<tr><td align="center" style="padding:28px 28px 8px;"><img src="{SITIO}/static/img/icon-512.png" width="96" height="96" alt="ECOLTURA" style="display:block;border:0;"></td></tr>
<tr><td style="padding:8px 32px 0;{F}font-size:22px;font-weight:bold;color:#2B2B2B;text-align:center;">{escape(titulo)}</td></tr>
<tr><td style="padding:12px 32px 0;{F}font-size:15px;line-height:1.6;color:#4A4A45;text-align:center;">{escape(texto)}</td></tr>
<tr><td align="center" style="padding:24px 32px 8px;"><a href="{enlace}" style="display:inline-block;background:#3E6B22;color:#ffffff;{F}font-size:16px;font-weight:bold;text-decoration:none;padding:14px 28px;border-radius:10px;">{escape(boton)}</a></td></tr>
<tr><td style="padding:12px 32px 28px;{F}font-size:12px;line-height:1.5;color:#8A8A84;text-align:center;">{escape(pie)}</td></tr>
</table></td></tr></table></body></html>"""
    cuerpo = {
        "from": os.environ.get("CORREO_REMITENTE", "ECOLTURA <pedidos@ecoltura.com>"),
        "to": [destino], "subject": asunto, "html": html,
        "text": f"{titulo}\n\n{texto}\n\n{boton}: {enlace}\n\n{pie}",
    }
    respuesta = os.environ.get("CORREO_RESPUESTA", "").strip()
    if respuesta:
        cuerpo["reply_to"] = respuesta

    def enviar():
        try:
            req = urllib.request.Request(
                "https://api.resend.com/emails", data=json.dumps(cuerpo).encode("utf-8"), method="POST",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                         "User-Agent": "ecoltura-tienda/1.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
        except Exception as ex:
            print(f"Cuenta: no se pudo mandar el correo: {ex}")
    threading.Thread(target=enviar, daemon=True).start()


def _base():
    return tienda._base_tienda().rstrip("/")


def _mandar_verificacion(correo, nombre, token):
    primer = (nombre or "").strip().split(" ")[0]
    _mandar_correo(correo, "Confirmá tu cuenta de Ecoltura",
                   f"¡Hola{(' ' + primer) if primer else ''}! 🌱",
                   "Gracias por crear tu cuenta en Ecoltura. Tocá el botón para confirmar tu correo y empezar a usarla.",
                   "Confirmar mi cuenta", f"{_base()}/cuenta/verificar/{token}")


def _mandar_bienvenida(correo, nombre):
    primer = (nombre or "").strip().split(" ")[0]
    _mandar_correo(correo, "¡Tu cuenta de Ecoltura está lista! 🌱",
                   f"¡Bienvenido{(' ' + primer) if primer else ''}! 🌱",
                   "Tu cuenta quedó confirmada. Cuando entrés a la tienda con tu correo y contraseña, "
                   "tus datos aparecen solos al hacer el pedido. ¡Gracias por elegir lo que cultivamos!",
                   "Ir a la tienda", f"{_base()}/",
                   pie="Ecoltura · Agricultura regenerativa · San Ramón, Costa Rica")


def _mandar_restablecer(correo, nombre, token):
    primer = (nombre or "").strip().split(" ")[0]
    _mandar_correo(correo, "Contraseña nueva para Ecoltura",
                   f"Hola{(' ' + primer) if primer else ''}",
                   "Pediste poner una contraseña nueva. El enlace sirve durante 1 hora.",
                   "Poner contraseña nueva", f"{_base()}/cuenta/restablecer/{token}")


# ── Ayudas ─────────────────────────────────────────────────────────
def _token():
    return secrets.token_urlsafe(32)


def _iniciar(cuenta_id):
    session["cuenta_id"] = cuenta_id
    session.permanent = True


def cuenta_actual():
    """(id, cliente_id, nombre, correo, celular) de la cuenta con sesión, o None."""
    cid = session.get("cuenta_id")
    if not cid:
        return None
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id, cliente_id, nombre, correo, celular FROM cuentas_clientes
                       WHERE id = %s AND activa AND verificada""", (cid,))
        fila = cur.fetchone()
    if not fila:
        session.pop("cuenta_id", None)
    return fila


def _cliente_para(cur, nombre, celular, correo):
    """Ficha del cliente que ya tenía ese celular; si no hay, se crea una nueva."""
    cur.execute(f"SELECT id FROM clientes WHERE {tienda.SQL_CEL_LIMPIO} = %s ORDER BY id LIMIT 1", (celular,))
    fila = cur.fetchone()
    if fila:
        return fila[0]
    cur.execute("""INSERT INTO clientes (nombre, cedula, celular, direccion, cliente_feria, cliente_domicilio,
                                         cliente_suscripcion, cliente_sin_modelo_venta, correo)
                   VALUES (%s, NULL, %s, '', FALSE, TRUE, FALSE, FALSE, %s) RETURNING id""",
                (nombre, celular, correo))
    return cur.fetchone()[0]


# ── Crear cuenta ───────────────────────────────────────────────────
@cuentas_bp.route("/api/cuenta/registro", methods=["POST"])
def registro():
    if tienda._demasiados("cuenta_registro"):
        return jsonify({"ok": False, "error": "Demasiados intentos. Probá de nuevo más tarde."}), 429
    d = request.get_json(silent=True) or {}
    if not tienda._es_persona(d.get("turnstile")):
        return jsonify({"ok": False, "turnstile": True,
                        "error": "No pudimos confirmar que sos una persona. Esperá unos segundos e intentá de nuevo."}), 400
    nombre = " ".join((d.get("nombre") or "").split())[:120]
    correo = correo_valido(d.get("correo")).lower()
    celular = tienda.normalizar_celular(d.get("celular"))
    clave = d.get("clave") or ""
    if not nombre:
        return jsonify({"ok": False, "campo": "nombre", "error": "Escribí tu nombre."}), 400
    if not correo:
        return jsonify({"ok": False, "campo": "correo", "error": "Revisá el correo, parece que está mal escrito."}), 400
    if len(celular) != 8:
        return jsonify({"ok": False, "campo": "celular", "error": "El celular debe tener 8 dígitos."}), 400
    if len(clave) < CLAVE_MIN:
        return jsonify({"ok": False, "campo": "clave",
                        "error": f"La contraseña debe tener al menos {CLAVE_MIN} caracteres."}), 400

    token = _token()
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, verificada FROM cuentas_clientes WHERE LOWER(correo) = %s", (correo,))
        fila = cur.fetchone()
        if fila and fila[1]:
            return jsonify({"ok": False, "campo": "correo",
                            "error": "Ya existe una cuenta con ese correo. Ingresá o tocá «Olvidé mi contraseña»."}), 409
        if fila:
            # Se había registrado pero no confirmó: se actualiza y se manda otro correo
            cur.execute("""UPDATE cuentas_clientes SET nombre = %s, celular = %s, clave_hash = %s,
                                  token_verificar = %s, token_verificar_hasta = NOW() + %s * INTERVAL '1 second'
                           WHERE id = %s""",
                        (nombre, celular, generate_password_hash(clave), token, VENCE_VERIFICAR, fila[0]))
        else:
            cliente_id = _cliente_para(cur, nombre, celular, correo)
            cur.execute("""INSERT INTO cuentas_clientes (cliente_id, correo, nombre, celular, clave_hash,
                                                token_verificar, token_verificar_hasta)
                           VALUES (%s, %s, %s, %s, %s, %s, NOW() + %s * INTERVAL '1 second')""",
                        (cliente_id, correo, nombre, celular, generate_password_hash(clave), token, VENCE_VERIFICAR))
        conn.commit()
    _mandar_verificacion(correo, nombre, token)
    return jsonify({"ok": True, "correo": correo})


@cuentas_bp.route("/cuenta/verificar/<token>", methods=["GET", "POST"])
def verificar(token):
    # Al abrir el enlace solo se muestra el botón. Se confirma al tocarlo (POST): los filtros
    # de seguridad de los correos abren los enlaces solos y así no confirman por el cliente.
    if request.method == "GET":
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""SELECT 1 FROM cuentas_clientes
                           WHERE token_verificar = %s AND token_verificar_hasta > NOW() AND activa""", (token,))
            valido = cur.fetchone() is not None
        return render_template("tienda/cuenta_clave.html", estado="confirmar" if valido else "vencido_verificar")
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""UPDATE cuentas_clientes SET verificada = TRUE, token_verificar = NULL, token_verificar_hasta = NULL,
                              ultimo_ingreso = NOW()
                       WHERE token_verificar = %s AND token_verificar_hasta > NOW() AND activa
                       RETURNING id, correo, nombre""", (token,))
        fila = cur.fetchone()
        conn.commit()
    if not fila:
        return redirect("/?cuenta=enlace-vencido")
    _iniciar(fila[0])
    _mandar_bienvenida(fila[1], fila[2])
    return redirect("/?cuenta=confirmada")


@cuentas_bp.route("/api/cuenta/reenviar", methods=["POST"])
def reenviar():
    """Vuelve a mandar el correo para confirmar (si la cuenta existe y no está confirmada)."""
    if tienda._demasiados("cuenta_correo"):
        return jsonify({"ok": True})
    correo = correo_valido((request.get_json(silent=True) or {}).get("correo")).lower()
    if correo:
        token = _token()
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""UPDATE cuentas_clientes SET token_verificar = %s, token_verificar_hasta = NOW() + %s * INTERVAL '1 second'
                           WHERE LOWER(correo) = %s AND NOT verificada AND activa RETURNING nombre""",
                        (token, VENCE_VERIFICAR, correo))
            fila = cur.fetchone()
            conn.commit()
        if fila:
            _mandar_verificacion(correo, fila[0], token)
    return jsonify({"ok": True})


# ── Entrar y salir ─────────────────────────────────────────────────
@cuentas_bp.route("/api/cuenta/ingresar", methods=["POST"])
def ingresar():
    if tienda._demasiados("cuenta_ingreso"):
        return jsonify({"ok": False, "error": "Demasiados intentos. Probá de nuevo en unos minutos."}), 429
    d = request.get_json(silent=True) or {}
    correo = correo_valido(d.get("correo")).lower()
    clave = d.get("clave") or ""
    fila = None
    if correo and clave:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("SELECT id, clave_hash, verificada, activa FROM cuentas_clientes WHERE LOWER(correo) = %s", (correo,))
            fila = cur.fetchone()
    if not fila or not fila[3] or not check_password_hash(fila[1], clave):
        time.sleep(0.8)        # cada intento fallido tarda: probar muchas claves se vuelve lento
        return jsonify({"ok": False, "error": "Correo o contraseña incorrectos."}), 401
    if not fila[2]:
        return jsonify({"ok": False, "sin_confirmar": True,
                        "error": "Todavía no confirmaste tu correo. Revisá tu bandeja (y Spam)."}), 403
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE cuentas_clientes SET ultimo_ingreso = NOW() WHERE id = %s", (fila[0],))
        conn.commit()
    _iniciar(fila[0])
    return yo()


@cuentas_bp.route("/api/cuenta/salir", methods=["POST"])
def salir():
    session.pop("cuenta_id", None)
    return jsonify({"ok": True})


@cuentas_bp.route("/api/cuenta/yo")
def yo():
    c = cuenta_actual()
    if not c:
        return jsonify({"ok": False})
    return jsonify({"ok": True, "nombre": c[2] or "", "correo": c[3], "celular": c[4] or ""})


# ── Olvidé mi contraseña ───────────────────────────────────────────
@cuentas_bp.route("/api/cuenta/olvide", methods=["POST"])
def olvide():
    # Siempre responde lo mismo: así nadie puede averiguar qué correos tienen cuenta
    if tienda._demasiados("cuenta_correo"):
        return jsonify({"ok": True})
    correo = correo_valido((request.get_json(silent=True) or {}).get("correo")).lower()
    if correo:
        token = _token()
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""UPDATE cuentas_clientes SET token_clave = %s, token_clave_hasta = NOW() + %s * INTERVAL '1 second'
                           WHERE LOWER(correo) = %s AND activa RETURNING nombre""",
                        (token, VENCE_RESTABLECER, correo))
            fila = cur.fetchone()
            conn.commit()
        if fila:
            _mandar_restablecer(correo, fila[0], token)
    return jsonify({"ok": True})


@cuentas_bp.route("/cuenta/restablecer/<token>", methods=["GET", "POST"])
def restablecer(token):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id FROM cuentas_clientes WHERE token_clave = %s AND token_clave_hasta > NOW() AND activa""",
                    (token,))
        fila = cur.fetchone()
    if not fila:
        return render_template("tienda/cuenta_clave.html", estado="vencido")
    if request.method == "GET":
        return render_template("tienda/cuenta_clave.html", estado="form")
    clave = request.form.get("clave") or ""
    if len(clave) < CLAVE_MIN or clave != (request.form.get("clave2") or ""):
        return render_template("tienda/cuenta_clave.html", estado="form",
                               error=f"Las contraseñas deben ser iguales y de al menos {CLAVE_MIN} caracteres.")
    with obtener_conexion() as conn:
        cur = conn.cursor()
        # Poner la contraseña con el enlace del correo también confirma el correo
        cur.execute("""UPDATE cuentas_clientes SET clave_hash = %s, token_clave = NULL, token_clave_hasta = NULL,
                              verificada = TRUE, token_verificar = NULL, ultimo_ingreso = NOW()
                       WHERE id = %s""", (generate_password_hash(clave), fila[0]))
        conn.commit()
    _iniciar(fila[0])
    return render_template("tienda/cuenta_clave.html", estado="listo")
