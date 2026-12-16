# -*- coding: utf-8 -*-
"""
Avisos automáticos por WhatsApp al cliente (plantillas aprobadas por Meta).
Se mandan directo a Meta (Cloud API) si existe META_WHATSAPP_TOKEN; si no, por Dualhook.

  pedido_recibido     → pedido nuevo desde la tienda           (nombre, total, botón al pedido)
  pedido_actualizado  → el cliente cambió o sumó a su pedido   (nombre, total, botón al pedido)
  pedido_cancelado    → se canceló el pedido                   (nombre)
  pedido_en_ruta      → el repartidor toca "Iniciar entrega"    (imagen del comprobante, nombre,
                        en esa casa                              "a las 3:40 p. m.", botón al pedido)
  pedido_en_camino    → versión vieja sin hora ni imagen: se usa solo si pedido_en_ruta
                        todavía no está aprobada en Meta
  pedido_entregado    → se entregó                             (nombre)

Variables en Railway (Admin y tienda):
  META_WHATSAPP_TOKEN → llave permanente del usuario del sistema "ecoltura-api" (Meta directo).
                        Si Meta rechaza la llave y existe DUALHOOK_API_KEY, se reintenta por Dualhook.
  DUALHOOK_API_KEY   → clave de Dualhook (respaldo, o el único camino si no hay llave de Meta)
  META_GRAPH_VERSION → opcional, versión de la API de Meta (por defecto v25.0)
  WHATSAPP_PHONE_ID  → identificador del número en Meta
  WHATSAPP_IDIOMA    → opcional, código del idioma de las plantillas (por defecto es_CR)
  WHATSAPP_SOLO_A    → opcional, celulares (8 dígitos, separados por coma) a los que SÍ se manda.
                       En pruebas (ENTORNO=pruebas) sin esta variable no se manda a nadie.

Todo corre en segundo plano: si WhatsApp falla, el pedido sigue normal y el error
queda anotado en la tabla whatsapp_mensajes.
"""
import os
import json
import threading
import urllib.request
import urllib.error

from db.conexion import obtener_conexion
import modulos.whatsapp  # noqa: F401  (crea la tabla whatsapp_mensajes)

API_DUALHOOK = "https://api.dualhook.com/v25.0/{}/messages"
API_META = "https://graph.facebook.com/{}/{}/messages"
# Errores de Meta que significan "la llave no sirve / sin permiso": el mensaje NO salió,
# así que se puede reintentar por Dualhook sin riesgo de mandarlo dos veces.
_ERR_LLAVE = {190, 10, 200, 3}


def _caminos():
    """[(nombre, url, llave)] en orden: Meta directo primero, Dualhook de respaldo."""
    phone = os.environ.get("WHATSAPP_PHONE_ID", "").strip()
    meta = os.environ.get("META_WHATSAPP_TOKEN", "").strip()
    dual = os.environ.get("DUALHOOK_API_KEY", "").strip()
    version = os.environ.get("META_GRAPH_VERSION", "").strip() or "v25.0"
    caminos = []
    if meta:
        caminos.append(("meta", API_META.format(version, phone), meta))
    if dual:
        caminos.append(("dualhook", API_DUALHOOK.format(phone), dual))
    return caminos


def configurado():
    return bool(os.environ.get("WHATSAPP_PHONE_ID")) and bool(_caminos())
# Plantillas nuevas en vos: mismo nombre + "_vos" (pedido_recibido_vos…). Mientras Meta no las
# apruebe, se usa la de siempre. Cuando todas estén aprobadas, se pueden borrar las viejas.
SUFIJO_VOS = "_vos"
UNA_VEZ = ("pedido_recibido", "pedido_cancelado", "pedido_en_camino", "pedido_en_ruta", "pedido_entregado")
CON_BOTON = ("pedido_recibido", "pedido_actualizado", "pedido_en_camino", "pedido_en_ruta")
A_DOMICILIO = ("pedido_en_camino", "pedido_en_ruta")
CON_TOTAL = ("pedido_recibido", "pedido_actualizado")


def _asegurar_columnas():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""ALTER TABLE whatsapp_mensajes
                           ADD COLUMN IF NOT EXISTS pedido_id INTEGER,
                           ADD COLUMN IF NOT EXISTS plantilla VARCHAR(60)""")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_wa_pedido ON whatsapp_mensajes (pedido_id, plantilla)")
            conn.commit()
    except Exception as ex:
        print("No se pudieron asegurar las columnas de avisos WhatsApp:", ex)


_asegurar_columnas()


def _cel8(celular):
    d = "".join(c for c in str(celular or "") if c.isdigit())
    if len(d) > 8 and d.startswith("506"):
        d = d[3:]
    return d if len(d) == 8 else ""


def _permitido(cel8):
    solo = [_cel8(x) for x in (os.environ.get("WHATSAPP_SOLO_A") or "").split(",") if _cel8(x)]
    if solo:
        return cel8 in solo
    return os.environ.get("ENTORNO", "").lower() != "pruebas"


def _primer_nombre(nombre):
    p = (nombre or "").strip().split(" ")[0].capitalize()
    return p or "cliente"


def _colones(x):
    return f"{float(x or 0):,.0f}".replace(",", ".")


def _cuerpo(cel8, plantilla, idioma, nombre, total, token, extra=None, imagen=None, nombre_meta=None):
    params = [{"type": "text", "text": _primer_nombre(nombre)}]
    if plantilla in CON_TOTAL:
        params.append({"type": "text", "text": _colones(total)})
    for texto in (extra or []):
        params.append({"type": "text", "text": str(texto)})
    comps = []
    if imagen:
        comps.append({"type": "header", "parameters": [{"type": "image", "image": {"link": imagen}}]})
    comps.append({"type": "body", "parameters": params})
    if plantilla in CON_BOTON:
        comps.append({"type": "button", "sub_type": "url", "index": "0",
                      "parameters": [{"type": "text", "text": token or ""}]})
    return {"messaging_product": "whatsapp", "to": "506" + cel8, "type": "template",
            "template": {"name": nombre_meta or plantilla, "language": {"code": idioma}, "components": comps}}


def _post(cuerpo):
    ok, resp = False, {"error": {"message": "WhatsApp sin configurar"}}
    for nombre, url, llave in _caminos():
        ok, resp = _post_a(url, llave, cuerpo)
        resp["_via"] = nombre
        if ok:
            return ok, resp
        codigo = (resp.get("error") or {}).get("code")
        if nombre != "meta" or codigo not in _ERR_LLAVE:
            break                                   # error del mensaje en sí: no se reintenta
        print("WhatsApp: Meta rechazó la llave, se usa Dualhook:", (resp.get("error") or {}).get("message"))
    return ok, resp


def _post_a(url, llave, cuerpo):
    req = urllib.request.Request(
        url, data=json.dumps(cuerpo).encode("utf-8"), method="POST",
        headers={"Authorization": "Bearer " + llave, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return True, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return False, json.loads(e.read() or b"{}")
        except ValueError:
            return False, {"error": {"message": f"HTTP {e.code}"}}
    except Exception as e:
        return False, {"error": {"message": str(e)}}


def _anotar(pedido_id, plantilla, cel8, wamid, estado, datos):
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""INSERT INTO whatsapp_mensajes
                             (wamid, direccion, telefono, tipo, texto, estado, datos, pedido_id, plantilla)
                           VALUES (%s, 'saliente', %s, 'plantilla', %s, %s, %s, %s, %s)
                           ON CONFLICT (wamid) DO NOTHING""",
                        (wamid, "506" + cel8, plantilla, estado[:30], json.dumps(datos)[:20000],
                         pedido_id, plantilla))
            conn.commit()
    except Exception as ex:
        print("No se pudo anotar el aviso WhatsApp:", ex)


def _ya_enviado(pedido_id, plantilla):
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""SELECT 1 FROM whatsapp_mensajes
                           WHERE pedido_id = %s AND plantilla = %s AND wamid IS NOT NULL LIMIT 1""",
                        (pedido_id, plantilla))
            return cur.fetchone() is not None
    except Exception:
        return False


def _enviar(pedido_id, plantilla, extra=None, imagen=None, respaldo=False):
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""SELECT celular, nombre_contacto, total_estimado, token, COALESCE(entrega, 'domicilio')
                           FROM pedidos WHERE id = %s""", (pedido_id,))
            fila = cur.fetchone()
        if not fila:
            return
        celular, nombre, total, token, entrega = fila
        if entrega == "directa":
            return
        if plantilla in A_DOMICILIO and entrega != "domicilio":
            return
        cel8 = _cel8(celular)
        if not cel8 or not _permitido(cel8):
            return
        if plantilla in UNA_VEZ and not respaldo and _ya_enviado(pedido_id, plantilla):
            return
        idiomas = [os.environ.get("WHATSAPP_IDIOMA", "").strip() or "es_CR"]
        idiomas += [i for i in ("es_CR", "es") if i not in idiomas]
        # Primero la versión en vos (plantilla_vos); si Meta todavía no la aprueba o no existe,
        # sale la versión de siempre. Un error significa que no salió: reintentar no duplica.
        err, resp = {}, {}
        for nombre_meta in (plantilla + SUFIJO_VOS, plantilla):
            for idioma in idiomas:
                ok, resp = _post(_cuerpo(cel8, plantilla, idioma, nombre, total, token, extra, imagen, nombre_meta))
                if ok:
                    wamid = ((resp.get("messages") or [{}])[0]).get("id")
                    resp["_plantilla"] = nombre_meta
                    _anotar(pedido_id, plantilla, cel8, wamid, "enviado", resp)
                    print(f"WhatsApp {nombre_meta} → pedido #{pedido_id} enviado ({idioma}).")
                    return
                err = resp.get("error") or {}
                # 132001 = esa plantilla no existe en ese idioma: se prueba el siguiente código
                if err.get("code") != 132001:
                    break
            if err.get("code") in _ERR_LLAVE:
                break                               # la llave no sirve: no hay nada más que probar
        _anotar(pedido_id, plantilla, cel8, None, "error", resp)
        print(f"WhatsApp {plantilla} → pedido #{pedido_id} falló: {err.get('message') or resp}")
        # Mientras Meta no apruebe pedido_en_ruta, sale el aviso viejo (sin hora ni imagen)
        if plantilla == "pedido_en_ruta" and err.get("code") == 132001:
            _enviar(pedido_id, "pedido_en_camino", respaldo=True)
    except Exception as ex:
        print(f"WhatsApp {plantilla} → pedido #{pedido_id} error: {ex}")


def motivo_sin_envio(pedido_id):
    """None si el aviso se va a intentar; si no, la razón en palabras simples (para el repartidor)."""
    if not configurado():
        return "No se mandó WhatsApp: faltan las variables de WhatsApp en este servidor."
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("SELECT celular FROM pedidos WHERE id = %s", (pedido_id,))
            fila = cur.fetchone()
    except Exception:
        return None
    cel8 = _cel8(fila[0]) if fila else ""
    if not cel8:
        return "No se mandó WhatsApp: el pedido no tiene un celular válido."
    if not _permitido(cel8):
        return "No se mandó WhatsApp: en pruebas solo se le manda a los números autorizados."
    return None


def avisar(pedido_id, plantilla, extra=None, imagen=None):
    """Manda el aviso en segundo plano. Nunca frena ni rompe lo que lo llama.
    extra = textos para las variables que siguen al nombre; imagen = enlace para el encabezado."""
    if not pedido_id or not configurado():
        return
    try:
        threading.Thread(target=_enviar, args=(pedido_id, plantilla, extra, imagen), daemon=True).start()
    except Exception as ex:
        print("No se pudo iniciar el aviso WhatsApp:", ex)
