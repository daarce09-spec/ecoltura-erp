# -*- coding: utf-8 -*-
"""
Entrar con Face ID, huella o Windows Hello (llaves de acceso / passkeys, estándar WebAuthn).

Cada aparato (celular o compu) se activa una vez después de entrar con usuario y
contraseña. La llave queda guardada en el aparato; aquí solo se guarda su parte
pública, que no sirve para entrar por sí sola. La contraseña sigue funcionando
como respaldo.

  /passkey/activar            → pantalla "Activar Face ID en este aparato" (tras entrar)
  /passkey/registro/...       → crea la llave del aparato (con sesión iniciada)
  /passkey/login/...          → entrar con la llave (público)
  /passkey/aparatos           → lista de aparatos activados, para borrar uno (solo Admin)
  /passkey/latido             → la pantalla avisa que se está usando (para el bloqueo)
  /passkey/estado             → ¿la sesión sigue abierta? (no cuenta como uso)

Requiere en requirements.txt:  webauthn>=2.2,<3
"""
import json
import time

from flask import Blueprint, request, session, jsonify, render_template, redirect, url_for, flash
from webauthn import (generate_registration_options, verify_registration_response,
                      generate_authentication_options, verify_authentication_response,
                      options_to_json)
from webauthn.helpers import bytes_to_base64url, base64url_to_bytes
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, ResidentKeyRequirement,
                                      UserVerificationRequirement, PublicKeyCredentialDescriptor)

from db.conexion import obtener_conexion

passkeys_bp = Blueprint("passkeys_bp", __name__)

NOMBRES_ROL = {"admin": "Ecoltura Admin", "reparto": "Ecoltura Reparto"}
_FALLOS = {}            # ip -> [fallos, hora]
_MAX_FALLOS = 8
_BLOQUEO_SEG = 300


def asegurar_tabla():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS passkeys (
                    id            SERIAL PRIMARY KEY,
                    credential_id TEXT UNIQUE NOT NULL,
                    public_key    BYTEA NOT NULL,
                    sign_count    BIGINT NOT NULL DEFAULT 0,
                    rol           VARCHAR(10) NOT NULL,
                    nombre        VARCHAR(80),
                    creado        TIMESTAMP NOT NULL DEFAULT NOW(),
                    ultimo_uso    TIMESTAMP
                )
            """)
            conn.commit()
    except Exception as ex:
        print("No se pudo asegurar la tabla de llaves de acceso:", ex)


asegurar_tabla()


# ── Ayudas ─────────────────────────────────────────────────────────
def _rp_y_origen():
    """La llave queda atada al dominio (admin.ecoltura.com, o el de pruebas)."""
    host = request.host.split(":")[0].lower()
    if host in ("localhost", "127.0.0.1"):
        return host, request.host_url.rstrip("/")
    return host, "https://" + request.host


def rol_actual():
    if session.get("admin_ok"):
        return "admin"
    if session.get("reparto_ok"):
        return "reparto"
    return None


def _ip():
    cf = request.headers.get("CF-Connecting-IP", "").strip()
    if cf:
        return cf
    cadena = [x.strip() for x in request.headers.get("X-Forwarded-For", "").split(",") if x.strip()]
    return cadena[-1] if cadena else (request.remote_addr or "")


def _bloqueado(ip):
    reg = _FALLOS.get(ip)
    if reg and reg[0] >= _MAX_FALLOS:
        if time.time() - reg[1] < _BLOQUEO_SEG:
            return True
        _FALLOS.pop(ip, None)
    return False


def _fallo(ip):
    reg = _FALLOS.setdefault(ip, [0, 0])
    reg[0] += 1
    reg[1] = time.time()


def _destino_seguro(valor, por_defecto):
    valor = valor or por_defecto
    if not valor.startswith("/") or valor.startswith("//"):
        return por_defecto
    return valor


def _nombre_aparato(ua):
    ua = (ua or "").lower()
    if "iphone" in ua:
        return "iPhone"
    if "ipad" in ua:
        return "iPad"
    if "android" in ua:
        return "Celular Android"
    if "windows" in ua:
        return "Compu Windows"
    if "macintosh" in ua or "mac os" in ua:
        return "Mac"
    return "Aparato"


# ── Activar en este aparato (después de entrar con contraseña) ─────
@passkeys_bp.route("/passkey/activar")
def activar():
    rol = rol_actual()
    destino = _destino_seguro(request.args.get("next"), "/reparto" if rol == "reparto" else "/menu")
    if not rol:
        return redirect(url_for("login", next=destino))
    return render_template("passkey_activar.html", destino=destino, rol=rol,
                           nombre_sugerido=_nombre_aparato(request.headers.get("User-Agent")))


@passkeys_bp.route("/passkey/registro/opciones", methods=["POST"])
def registro_opciones():
    rol = rol_actual()
    if not rol:
        return jsonify({"ok": False}), 401
    rp_id, _ = _rp_y_origen()
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT credential_id FROM passkeys WHERE rol = %s", (rol,))
        existentes = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(f[0])) for f in cur.fetchall()]
    opciones = generate_registration_options(
        rp_id=rp_id, rp_name="Ecoltura",
        user_id=rol.encode(), user_name=NOMBRES_ROL[rol], user_display_name=NOMBRES_ROL[rol],
        exclude_credentials=existentes,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED),
    )
    session["pk_reto"] = bytes_to_base64url(opciones.challenge)
    return options_to_json(opciones), 200, {"Content-Type": "application/json"}


@passkeys_bp.route("/passkey/registro/verificar", methods=["POST"])
def registro_verificar():
    rol = rol_actual()
    reto = session.pop("pk_reto", None)
    if not rol or not reto:
        return jsonify({"ok": False, "error": "La sesión venció. Probá de nuevo."}), 400
    datos = request.get_json(silent=True) or {}
    rp_id, origen = _rp_y_origen()
    try:
        v = verify_registration_response(
            credential=datos.get("credencial"), expected_challenge=base64url_to_bytes(reto),
            expected_rp_id=rp_id, expected_origin=origen, require_user_verification=True)
    except Exception as ex:
        print("Registro de llave rechazado:", ex)
        return jsonify({"ok": False, "error": "No se pudo activar en este aparato."}), 400
    # El nombre se arma solo con el tipo de aparato y la fecha (ej. "iPhone · 09/12/2026")
    nombre = " ".join((datos.get("nombre") or "").split())[:80] or \
        f"{_nombre_aparato(request.headers.get('User-Agent'))} · {time.strftime('%d/%m/%Y')}"
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""INSERT INTO passkeys (credential_id, public_key, sign_count, rol, nombre)
                       VALUES (%s, %s, %s, %s, %s) ON CONFLICT (credential_id) DO NOTHING""",
                    (bytes_to_base64url(v.credential_id), v.credential_public_key, v.sign_count, rol, nombre))
        conn.commit()
    return jsonify({"ok": True})


# ── Entrar con la llave (público) ──────────────────────────────────
@passkeys_bp.route("/passkey/login/opciones", methods=["POST"])
def login_opciones():
    if _bloqueado(_ip()):
        return jsonify({"ok": False, "error": "Demasiados intentos. Probá de nuevo en unos minutos."}), 429
    rp_id, _ = _rp_y_origen()
    opciones = generate_authentication_options(
        rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED)
    session["pk_reto_login"] = bytes_to_base64url(opciones.challenge)
    return options_to_json(opciones), 200, {"Content-Type": "application/json"}


@passkeys_bp.route("/passkey/login/verificar", methods=["POST"])
def login_verificar():
    ip = _ip()
    if _bloqueado(ip):
        return jsonify({"ok": False, "error": "Demasiados intentos. Probá de nuevo en unos minutos."}), 429
    reto = session.pop("pk_reto_login", None)
    datos = request.get_json(silent=True) or {}
    credencial = datos.get("credencial") or {}
    if not reto or not isinstance(credencial, dict) or not credencial.get("id"):
        return jsonify({"ok": False, "error": "La sesión venció. Probá de nuevo."}), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, public_key, sign_count, rol FROM passkeys WHERE credential_id = %s",
                    (credencial["id"],))
        fila = cur.fetchone()
        if not fila:
            _fallo(ip)
            return jsonify({"ok": False, "borrada": True,
                            "error": "Este aparato ya no tiene acceso. Entrá con usuario y contraseña."}), 400
        pk_id, llave, contador, rol = fila
        rp_id, origen = _rp_y_origen()
        try:
            v = verify_authentication_response(
                credential=credencial, expected_challenge=base64url_to_bytes(reto),
                expected_rp_id=rp_id, expected_origin=origen,
                credential_public_key=bytes(llave), credential_current_sign_count=int(contador or 0),
                require_user_verification=True)
        except Exception as ex:
            print("Entrada con llave rechazada:", ex)
            _fallo(ip)
            return jsonify({"ok": False, "error": "No se pudo confirmar. Probá de nuevo."}), 400
        cur.execute("UPDATE passkeys SET sign_count = %s, ultimo_uso = NOW() WHERE id = %s",
                    (v.new_sign_count, pk_id))
        conn.commit()
    _FALLOS.pop(ip, None)
    session.clear()
    session["admin_ok" if rol == "admin" else "reparto_ok"] = True
    session["visto"] = time.time()
    session.permanent = True
    por_defecto = "/reparto" if rol == "reparto" else "/menu"
    destino = _destino_seguro(datos.get("next"), por_defecto)
    if rol == "reparto" and not destino.startswith("/reparto"):
        destino = "/reparto"
    return jsonify({"ok": True, "destino": destino, "rol": rol})


# ── Uso de la pantalla (para pedir la cara de nuevo tras un rato sin uso) ──
@passkeys_bp.route("/passkey/latido", methods=["POST"])
def latido():
    return ("", 204)


@passkeys_bp.route("/passkey/bloquear")
def bloquear():
    """Se abrió el Admin de nuevo (app o pestaña nueva): se cierra la sesión y se pide
    Face ID o contraseña, como la app del banco. Es una navegación (no un fetch) para que
    la página vieja no alcance a mandar nada más que vuelva a dejar la sesión abierta."""
    session.clear()
    destino = _destino_seguro(request.args.get("next"), "/menu")
    return redirect(url_for("login", next=destino, bloqueo=1))


@passkeys_bp.route("/passkey/estado")
def estado():
    return jsonify({"ok": bool(rol_actual())})


# ── Aparatos activados (solo Admin) ────────────────────────────────
@passkeys_bp.route("/passkey/aparatos")
def aparatos():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id, nombre, rol, creado, ultimo_uso FROM passkeys
                       ORDER BY rol, COALESCE(ultimo_uso, creado) DESC""")
        lista = [{"id": f[0], "nombre": f[1] or "Aparato", "rol": f[2], "creado": f[3], "ultimo_uso": f[4]}
                 for f in cur.fetchall()]
    return render_template("passkey_aparatos.html", aparatos=lista)


@passkeys_bp.route("/passkey/<int:id>/borrar", methods=["POST"])
def borrar(id):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM passkeys WHERE id = %s RETURNING nombre", (id,))
        fila = cur.fetchone()
        conn.commit()
    if fila:
        flash(f"Se quitó el acceso de «{fila[0] or 'Aparato'}».", "success")
    return redirect(url_for("passkeys_bp.aparatos"))
