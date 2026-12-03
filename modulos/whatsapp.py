# -*- coding: utf-8 -*-
"""
WhatsApp (API de Meta, conectada por Dualhook en modo coexistencia).

Webhook: https://admin.ecoltura.com/api/whatsapp/webhook
  GET  → Meta verifica la dirección: si hub.verify_token coincide con la variable
         WHATSAPP_VERIFY_TOKEN, se responde el número hub.challenge (texto, 200).
  POST → Meta avisa de mensajes entrantes y estados de envío. Se guardan en la tabla
         whatsapp_mensajes y se responde 200 de inmediato (si no, Meta reintenta).

Si existe la variable WHATSAPP_APP_SECRET, se valida la firma X-Hub-Signature-256.
"""
import os
import hmac
import json
import hashlib
from flask import Blueprint, request, jsonify, abort
from db.conexion import obtener_conexion

whatsapp_bp = Blueprint("whatsapp_bp", __name__)


def asegurar_tablas():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS whatsapp_mensajes (
                    id         SERIAL PRIMARY KEY,
                    recibido   TIMESTAMP NOT NULL DEFAULT NOW(),
                    wamid      VARCHAR(200) UNIQUE,
                    direccion  VARCHAR(10) NOT NULL DEFAULT 'entrante',
                    telefono   VARCHAR(30),
                    nombre     VARCHAR(120),
                    tipo       VARCHAR(30),
                    texto      TEXT,
                    estado     VARCHAR(30),
                    datos      TEXT
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS ix_wa_telefono ON whatsapp_mensajes (telefono)")
            conn.commit()
    except Exception as ex:
        print("No se pudo asegurar la tabla de WhatsApp:", ex)


asegurar_tablas()


def _firma_valida(cuerpo):
    secreto = os.environ.get("WHATSAPP_APP_SECRET", "")
    if not secreto:
        return True   # sin secreto configurado no se valida
    firma = request.headers.get("X-Hub-Signature-256", "")
    esperada = "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(firma, esperada)


def _texto_de(m):
    tipo = m.get("type")
    if tipo == "text":
        return (m.get("text") or {}).get("body", "")
    if tipo == "button":
        return (m.get("button") or {}).get("text", "")
    if tipo == "interactive":
        i = m.get("interactive") or {}
        return ((i.get("button_reply") or i.get("list_reply") or {}).get("title", ""))
    if tipo in ("image", "video", "audio", "document", "sticker"):
        return (m.get(tipo) or {}).get("caption", "") or f"[{tipo}]"
    if tipo == "location":
        loc = m.get("location") or {}
        return f"[ubicación {loc.get('latitude')},{loc.get('longitude')}]"
    return f"[{tipo}]"


@whatsapp_bp.route("/api/whatsapp/webhook", methods=["GET"])
def webhook_verificar():
    token = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
    if (request.args.get("hub.mode") == "subscribe" and token
            and hmac.compare_digest(request.args.get("hub.verify_token", ""), token)):
        return request.args.get("hub.challenge", ""), 200, {"Content-Type": "text/plain"}
    abort(403)


@whatsapp_bp.route("/api/whatsapp/webhook", methods=["POST"])
def webhook_recibir():
    cuerpo = request.get_data()
    if not _firma_valida(cuerpo):
        abort(403)
    try:
        datos = json.loads(cuerpo or b"{}")
    except ValueError:
        return jsonify(ok=True)
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            for entry in datos.get("entry") or []:
                for change in entry.get("changes") or []:
                    v = change.get("value") or {}
                    nombres = {c.get("wa_id"): (c.get("profile") or {}).get("name")
                               for c in v.get("contacts") or []}
                    # Mensajes que escriben los clientes
                    for m in v.get("messages") or []:
                        cur.execute("""INSERT INTO whatsapp_mensajes
                                         (wamid, direccion, telefono, nombre, tipo, texto, datos)
                                       VALUES (%s, 'entrante', %s, %s, %s, %s, %s)
                                       ON CONFLICT (wamid) DO NOTHING""",
                                    (m.get("id"), m.get("from"), nombres.get(m.get("from")),
                                     m.get("type"), _texto_de(m)[:4000], json.dumps(m)[:20000]))
                    # Mensajes que Sando escribe desde la app (coexistencia)
                    for m in v.get("message_echoes") or []:
                        cur.execute("""INSERT INTO whatsapp_mensajes
                                         (wamid, direccion, telefono, tipo, texto, datos)
                                       VALUES (%s, 'saliente', %s, %s, %s, %s)
                                       ON CONFLICT (wamid) DO NOTHING""",
                                    (m.get("id"), m.get("to"), m.get("type"),
                                     _texto_de(m)[:4000], json.dumps(m)[:20000]))
                    # Estados de los mensajes enviados (enviado, entregado, leído, fallido)
                    for s in v.get("statuses") or []:
                        cur.execute("UPDATE whatsapp_mensajes SET estado = %s WHERE wamid = %s",
                                    (s.get("status"), s.get("id")))
            conn.commit()
    except Exception as ex:
        print("Webhook WhatsApp: no se pudo guardar:", ex)
    # Siempre 200: si no, Meta reintenta y termina desactivando el webhook
    return jsonify(ok=True)
