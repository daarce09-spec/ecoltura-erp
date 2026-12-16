# -*- coding: utf-8 -*-
"""
Pedidos por el catálogo de WhatsApp.

1. El cliente arma un carrito en el catálogo de WhatsApp y lo manda.
   Meta avisa al webhook con un mensaje tipo "order"; aquí se convierte en pedido:
     - el id de cada producto del catálogo es el id del producto en Ecoltura;
     - lo que se vende por gramo está publicado por kilo: cantidad × 1000 gramos;
     - se busca al cliente por su celular (si no existe se crea con el nombre de WhatsApp);
     - se aplica su lista de precios (el celular de WhatsApp es verificado);
     - si ya tiene un pedido en curso, se suma a ese (igual que la tienda).
2. Pedido nuevo: se le pregunta con dos botones "A domicilio" / "Recoger en la feria".
   - Feria: sin envío. Se manda pedido_recibido.
   - Domicilio: se agrega el Express. Si ya tenemos su punto en el mapa, se le manda el pin
     y se pregunta "¿Se lo llevamos a esta ubicación?" [Sí, a esa ubicación] [Otra ubicación].
     Si no tenemos punto (u "Otra ubicación"), se le pide que mande la ubicación por WhatsApp.
     La ubicación nueva se guarda en su ficha solo si no tenía una (si no, vale solo para
     ese pedido). Al final se manda pedido_recibido.
   Si no contesta, el pedido queda igual en el kanban (a domicilio, "ubicación pendiente").
3. Al confirmar se le pregunta si tiene alguna preferencia [Sin preferencias]. Lo que escriba en
   los siguientes 30 minutos se agrega a las notas del pedido ("📝 …").
4. Si el cliente escribe solo "catálogo", "menú" o "quiero pedir", se le manda una lista
   ordenada por secciones (Verduras, Frutas…) con los productos que más se venden (máx. 30).

Variables en Railway (Admin):
  WHATSAPP_CARRITOS   → vacío o sin poner: apagado (los carritos quedan solo como mensaje).
                        "todos": encendido para todos.
                        Celulares separados por coma: solo para esos (para probar).
  WHATSAPP_CATALOG_ID → opcional, id del catálogo en Meta (por defecto el de Ecoltura).

Todo corre en segundo plano después de responder 200 a Meta.
"""
import os
import re
import threading
import unicodedata
from datetime import datetime, timedelta

from db.conexion import obtener_conexion
from modulos import whatsapp_avisos as WA

CATALOGO_ID_ECOLTURA = "2181588312565039"
ID_EXPRESS = 118
MAX_LISTA = 30          # límite de Meta para la lista de productos
MAX_SECCIONES = 10
PALABRAS_CATALOGO = {"catalogo", "el catalogo", "menu", "el menu", "pedir", "quiero pedir",
                     "hacer pedido", "hacer un pedido", "quiero hacer un pedido", "productos",
                     "lista", "lista de productos", "que tienen", "que hay"}


# ── Encendido / apagado ────────────────────────────────────────────
def activo_para(telefono):
    valor = (os.environ.get("WHATSAPP_CARRITOS") or "").strip().lower()
    if not valor or valor in ("0", "no", "apagado"):
        return False
    if valor in ("todos", "1", "si", "sí"):
        return True
    permitidos = {WA._cel8(x) for x in valor.split(",") if WA._cel8(x)}
    return WA._cel8(telefono) in permitidos


def procesar_en_fondo(mensajes):
    """mensajes = [(mensaje de Meta, nombre del perfil)] recién guardados (no repetidos)."""
    utiles = [(m, n) for m, n in mensajes if activo_para(m.get("from"))]
    if not utiles:
        return
    try:
        threading.Thread(target=_procesar_todos, args=(utiles,), daemon=True).start()
    except Exception as ex:
        print("Carrito WhatsApp: no se pudo iniciar:", ex)


def _procesar_todos(mensajes):
    for m, nombre in mensajes:
        try:
            procesar(m, nombre)
        except Exception as ex:
            print("Carrito WhatsApp: error con", m.get("id"), ex)


def procesar(m, nombre_perfil=None):
    tipo = m.get("type")
    tel = m.get("from") or ""
    if tipo == "order":
        return recibir_carrito(tel, nombre_perfil, m.get("order") or {})
    if tipo == "interactive":
        boton = (m.get("interactive") or {}).get("button_reply") or {}
        partes = (boton.get("id") or "").split(":")
        if len(partes) == 3 and partes[0] == "ent" and partes[2].isdigit():
            return elegir_entrega(tel, int(partes[2]), partes[1])
        if len(partes) == 3 and partes[0] == "ubi" and partes[2].isdigit():
            return confirmar_ubicacion(tel, int(partes[2]), partes[1])
        if len(partes) == 3 and partes[0] == "nota" and partes[2].isdigit():
            return sin_preferencias(tel, int(partes[2]))
    if tipo == "location":
        loc = m.get("location") or {}
        return recibir_ubicacion(tel, loc.get("latitude"), loc.get("longitude"))
    if tipo == "text":
        cuerpo = (m.get("text") or {}).get("body") or ""
        if _normal(cuerpo) in PALABRAS_CATALOGO:
            return mandar_catalogo(tel)
        return anotar_preferencia(tel, cuerpo)
    return None


# ── Utilidades ─────────────────────────────────────────────────────
def _normal(texto):
    t = unicodedata.normalize("NFD", (texto or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return " ".join(t.split())


def _web():
    """Funciones de la tienda (se importan tarde para no crear un ciclo al arrancar)."""
    import modulos.tienda.web_publica as W
    return W


def _por_gramo(unidad):
    return (unidad or "").strip().lower() in ("gramo", "gramos", "g")


def _mandar(telefono, cuerpo, etiqueta, pedido_id=None):
    """Mensaje libre (dentro de las 24 h desde que el cliente escribió: no se cobra)."""
    cel8 = WA._cel8(telefono)
    if not cel8 or not WA._permitido(cel8) or not WA.configurado():
        return False
    cuerpo = dict(cuerpo, messaging_product="whatsapp", recipient_type="individual", to="506" + cel8)
    ok, resp = WA._post(cuerpo)
    wamid = ((resp.get("messages") or [{}])[0]).get("id") if ok else None
    WA._anotar(pedido_id, etiqueta, cel8, wamid, "enviado" if ok else "error", resp)
    if not ok:
        print(f"Carrito WhatsApp: no salió {etiqueta}: {(resp.get('error') or {}).get('message') or resp}")
    return ok


def _texto(telefono, texto, etiqueta, pedido_id=None):
    return _mandar(telefono, {"type": "text", "text": {"preview_url": False, "body": texto[:4000]}},
                   etiqueta, pedido_id)


def _colones(x):
    return "₡" + f"{float(x or 0):,.0f}".replace(",", ".")


def _avisar_admins(titulo, texto, pedido_id):
    try:
        from modulos.push import notificar_admins
        notificar_admins(titulo, texto, f"/admin/pedidos/{pedido_id}")
    except Exception as ex:
        print("Carrito WhatsApp: no se pudo avisar al Admin:", ex)


# ── 1. Carrito → pedido ────────────────────────────────────────────
def leer_items(cur, product_items):
    """({producto_id: cantidad en la unidad de la base}, [nombres no disponibles])."""
    pedidos = {}
    for it in product_items or []:
        try:
            pid = int(str(it.get("product_retailer_id")).strip())
            cant = float(it.get("quantity") or 0)
        except (TypeError, ValueError):
            continue
        if pid != ID_EXPRESS and cant > 0:
            pedidos[pid] = pedidos.get(pid, 0.0) + cant
    if not pedidos:
        return {}, []
    cur.execute("SELECT id, nombre, unidad, visible_web FROM productos WHERE id = ANY(%s)",
                (list(pedidos.keys()),))
    items, fuera = {}, []
    for pid, nombre, unidad, visible in cur.fetchall():
        if not visible:
            fuera.append(nombre)
            continue
        items[pid] = pedidos[pid] * 1000 if _por_gramo(unidad) else pedidos[pid]
    return items, fuera


def recibir_carrito(telefono, nombre_perfil, order):
    W = _web()
    cel8 = WA._cel8(telefono)
    if not cel8:
        return None
    nota_cliente = (order.get("text") or "").strip()
    with obtener_conexion() as conn:
        cur = conn.cursor()
        items, fuera = leer_items(cur, order.get("product_items"))
        if not items:
            conn.rollback()
            _texto(telefono, "Gracias por escribirnos. Los productos de su carrito no están disponibles "
                             "en este momento. En un ratito le ayudamos por aquí.", "carrito_vacio")
            return None

        # Cliente por celular (si no existe, se crea con el nombre de su perfil de WhatsApp)
        cur.execute(f"""SELECT id, nombre, lat, lng, direccion, COALESCE(cliente_feria, FALSE),
                               COALESCE(cliente_domicilio, FALSE)
                        FROM clientes WHERE {W.SQL_CEL_LIMPIO} = %s ORDER BY id LIMIT 1""", (cel8,))
        cli = cur.fetchone()
        if cli:
            cliente_id, nombre, c_lat, c_lng, direccion, es_feria, es_dom = cli
        else:
            nombre = (nombre_perfil or "").strip()[:100] or "Cliente WhatsApp"
            cur.execute("""INSERT INTO clientes (nombre, cedula, celular, direccion, cliente_feria,
                                                 cliente_domicilio, cliente_suscripcion, cliente_sin_modelo_venta)
                           VALUES (%s, NULL, %s, '', FALSE, FALSE, FALSE, FALSE) RETURNING id""",
                        (nombre, cel8))
            cliente_id, c_lat, c_lng, direccion, es_feria, es_dom = cur.fetchone()[0], None, None, "", False, False

        precios = W._precios_disponibles(cur, list(items.keys()))
        if precios is None:          # alguno se ocultó en este instante
            conn.rollback()
            return None
        lista, especiales = W.precios_cliente(cur, cliente_id, list(items.keys()))
        descs = W._aplicar_condiciones(precios, especiales)
        usa_lista = lista[0] if especiales else None

        # ¿Ya tiene un pedido en curso? Se suma a ese (los viernes después del corte, no)
        abierto = None
        if not W._es_viernes():
            cur.execute(f"""SELECT id FROM pedidos WHERE estado = 'Pendiente' AND {W.SQL_CEL_LIMPIO} = %s
                            ORDER BY id DESC LIMIT 1""", (cel8,))
            abierto = cur.fetchone()

        marca = "🛒 Carrito de WhatsApp" + (f": {nota_cliente}" if nota_cliente else "")
        if abierto:
            pedido_id = abierto[0]
            existentes = W._leer_lineas(cur, pedido_id)
            for pid, cant in items.items():
                if pid in existentes:
                    cur.execute("""UPDATE pedidos_detalle SET cantidad = cantidad + %s
                                   WHERE pedido_id = %s AND producto_id = %s""", (cant, pedido_id, pid))
                else:
                    W._insertar_linea(cur, pedido_id, pid, cant, precios[pid], descs.get(pid))
            W._asegurar_express(cur, pedido_id)
            total = W._recalcular_total_pedido(cur, pedido_id)
            cur.execute("""UPDATE pedidos SET modificado = TRUE, modificado_en = NOW(), creado = NOW(),
                                  notas = COALESCE(notas, '') || %s,
                                  lista_precios_id = COALESCE(%s, lista_precios_id)
                           WHERE id = %s""", (f" ➕ {marca}", usa_lista, pedido_id))
            conn.commit()
            unido = True
        else:
            # Mientras contesta cómo lo recibe: lo que suele hacer (feria si solo es de feria)
            entrega = "feria" if (es_feria and not es_dom and c_lat is None) else "domicilio"
            if entrega == "feria":
                prefijo, lat, lng = W.PREFIJO_FERIA, None, None
            else:
                lat, lng = c_lat, c_lng
                prefijo = "📍 " + ((direccion or "").strip() or (W.PUNTO_MAPA if lat is not None else W.SIN_PUNTO))
            cur.execute("""INSERT INTO pedidos (cliente_id, nombre_contacto, cedula, celular, notas,
                                                total_estimado, estado, creado, lat, lng, entrega, lista_precios_id)
                           VALUES (%s, %s, '', %s, %s, 0, 'Pendiente', NOW(), %s, %s, %s, %s)
                           RETURNING id""",
                        (cliente_id, nombre, cel8, f"{prefijo} — {marca}", lat, lng, entrega, usa_lista))
            pedido_id = cur.fetchone()[0]
            for pid, cant in items.items():
                W._insertar_linea(cur, pedido_id, pid, cant, precios[pid], descs.get(pid))
            W._asegurar_express(cur, pedido_id)
            total = W._recalcular_total_pedido(cur, pedido_id)
            conn.commit()
            unido = False

    print(f"Carrito WhatsApp → pedido #{pedido_id} ({'sumado' if unido else 'nuevo'}), {len(items)} productos.")
    no_incluye = ("\n\nNo pudimos incluir: " + ", ".join(fuera) + " (no está disponible hoy).") if fuera else ""

    if unido:
        _avisar_admins(f"🛒 Pedido #{pedido_id} actualizado", f"{nombre} sumó productos por WhatsApp · {_colones(total)}", pedido_id)
        if fuera:
            _texto(telefono, no_incluye.strip(), "carrito_fuera", pedido_id)
        WA.avisar(pedido_id, "pedido_actualizado")
        return pedido_id

    _avisar_admins("🛒 Nuevo pedido por WhatsApp", f"{nombre} · {_colones(total)}", pedido_id)
    preguntar_entrega(telefono, pedido_id, nombre, no_incluye)
    return pedido_id


def preguntar_entrega(telefono, pedido_id, nombre, extra=""):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT precio FROM productos WHERE id = %s", (ID_EXPRESS,))
        fila = cur.fetchone()
    envio = f"El envío a domicilio cuesta {_colones(fila[0])}." if fila else ""
    viernes = "\n\nEste pedido queda para el próximo viernes." if _web()._es_viernes() else ""
    cuerpo = {
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": (f"¡Gracias, {WA._primer_nombre(nombre)}! Recibimos su pedido #{pedido_id}. "
                              f"¿Cómo lo quiere recibir?{extra}{viernes}")[:1024]},
            "footer": {"text": envio[:60]} if envio else None,
            "action": {"buttons": [
                {"type": "reply", "reply": {"id": f"ent:dom:{pedido_id}", "title": "A domicilio"}},
                {"type": "reply", "reply": {"id": f"ent:fer:{pedido_id}", "title": "Recoger en la feria"}},
            ]},
        },
    }
    if not cuerpo["interactive"]["footer"]:
        del cuerpo["interactive"]["footer"]
    return _mandar(telefono, cuerpo, "carrito_entrega", pedido_id)


# ── 2. Cómo lo recibe ──────────────────────────────────────────────
def _pedido_del_cliente(cur, telefono, pedido_id):
    """El pedido, solo si es de ese celular y sigue en curso."""
    W = _web()
    cur.execute(f"""SELECT p.id, p.cliente_id, p.notas, p.lat, c.lat, c.lng, COALESCE(c.direccion, '')
                    FROM pedidos p LEFT JOIN clientes c ON c.id = p.cliente_id
                    WHERE p.id = %s AND p.estado = 'Pendiente'
                      AND RIGHT(REGEXP_REPLACE(COALESCE(p.celular, ''), '[^0-9]', '', 'g'), 8) = %s""",
                (pedido_id, WA._cel8(telefono)))
    return cur.fetchone()


def elegir_entrega(telefono, pedido_id, opcion):
    W = _web()
    with obtener_conexion() as conn:
        cur = conn.cursor()
        fila = _pedido_del_cliente(cur, telefono, pedido_id)
        if not fila:
            conn.rollback()
            _texto(telefono, "Ese pedido ya no se puede cambiar por aquí. Escríbanos y con gusto le ayudamos.",
                   "carrito_cerrado")
            return None
        _, cliente_id, notas, p_lat, c_lat, c_lng, direccion = fila
        if opcion == "fer":
            cur.execute("""UPDATE pedidos SET entrega = 'feria', lat = NULL, lng = NULL, notas = %s
                           WHERE id = %s""", (W._cambiar_prefijo(notas, W.PREFIJO_FERIA), pedido_id))
            if cliente_id:
                cur.execute("UPDATE clientes SET cliente_feria = TRUE WHERE id = %s", (cliente_id,))
            falta_punto = False
        else:
            # Punto guardado: el del pedido o, si no tiene, el de su ficha
            if p_lat is None and c_lat is not None:
                cur.execute("UPDATE pedidos SET lat = %s, lng = %s WHERE id = %s", (c_lat, c_lng, pedido_id))
            cur.execute("SELECT lat, lng FROM pedidos WHERE id = %s", (pedido_id,))
            g_lat, g_lng = cur.fetchone()
            falta_punto = g_lat is None
            prefijo = "📍 " + (direccion.strip() or (W.SIN_PUNTO if falta_punto else W.PUNTO_MAPA))
            cur.execute("UPDATE pedidos SET entrega = 'domicilio', notas = %s WHERE id = %s",
                        (W._cambiar_prefijo(notas, prefijo), pedido_id))
            if cliente_id:
                cur.execute("UPDATE clientes SET cliente_domicilio = TRUE WHERE id = %s", (cliente_id,))
        W._asegurar_express(cur, pedido_id)
        W._recalcular_total_pedido(cur, pedido_id)
        conn.commit()

    if opcion == "fer":
        confirmado(telefono, pedido_id)
    elif falta_punto:
        pedir_ubicacion(telefono, pedido_id)
    else:
        preguntar_misma_ubicacion(telefono, pedido_id, g_lat, g_lng, direccion)
    return pedido_id


def pedir_ubicacion(telefono, pedido_id, otra=False):
    inicio = "Con gusto. Envíenos la ubicación donde lo quiere recibir" if otra else \
             "Para llevárselo, envíenos su ubicación por aquí"
    _texto(telefono, f"{inicio}: toque 📎 (o +) → Ubicación → Enviar su ubicación actual, "
                     "o mueva el mapa hasta el lugar y toque Enviar esta ubicación.",
           "carrito_ubicacion", pedido_id)


def preguntar_misma_ubicacion(telefono, pedido_id, lat, lng, direccion=""):
    """Le muestra el punto guardado (pin en el mapa) y pregunta si se lo llevamos ahí."""
    direccion = (direccion or "").strip()
    pin = {"latitude": float(lat), "longitude": float(lng), "name": "Su ubicación guardada"}
    if direccion:
        pin["address"] = direccion[:200]
    _mandar(telefono, {"type": "location", "location": pin}, "carrito_pin", pedido_id)
    texto = "¿Se lo llevamos a esta ubicación?"
    if direccion:
        texto = f"Tenemos guardada esta ubicación: {direccion}\n\n¿Se lo llevamos ahí?"
    cuerpo = {
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": texto[:1024]},
            "action": {"buttons": [
                {"type": "reply", "reply": {"id": f"ubi:misma:{pedido_id}", "title": "Sí, a esa ubicación"}},
                {"type": "reply", "reply": {"id": f"ubi:otra:{pedido_id}", "title": "Otra ubicación"}},
            ]},
        },
    }
    return _mandar(telefono, cuerpo, "carrito_misma", pedido_id)


def confirmar_ubicacion(telefono, pedido_id, opcion):
    """Respuesta a "¿Se lo llevamos a esta ubicación?"."""
    W = _web()
    with obtener_conexion() as conn:
        cur = conn.cursor()
        fila = _pedido_del_cliente(cur, telefono, pedido_id)
        if not fila:
            conn.rollback()
            _texto(telefono, "Ese pedido ya no se puede cambiar por aquí. Escríbanos y con gusto le ayudamos.",
                   "carrito_cerrado")
            return None
        _, _, notas, p_lat, c_lat, c_lng, _ = fila
        if opcion == "otra":
            # La ubicación nueva vale solo para este pedido: la de su ficha no se toca
            cur.execute("UPDATE pedidos SET lat = NULL, lng = NULL, notas = %s WHERE id = %s",
                        (W._cambiar_prefijo(notas, "📍 " + W.SIN_PUNTO), pedido_id))
        elif p_lat is None and c_lat is not None:
            cur.execute("UPDATE pedidos SET lat = %s, lng = %s WHERE id = %s", (c_lat, c_lng, pedido_id))
        conn.commit()
    if opcion == "otra":
        pedir_ubicacion(telefono, pedido_id, otra=True)
    else:
        confirmado(telefono, pedido_id)
    return pedido_id


def recibir_ubicacion(telefono, lat, lng):
    W = _web()
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return None
    if not (5.0 <= lat <= 11.5 and -86.5 <= lng <= -82.4):
        return None
    with obtener_conexion() as conn:
        cur = conn.cursor()
        # Solo el pedido a domicilio en curso que todavía no tiene punto
        cur.execute(f"""SELECT id, cliente_id, notas FROM pedidos
                        WHERE estado = 'Pendiente' AND COALESCE(entrega, 'domicilio') = 'domicilio'
                          AND lat IS NULL AND {W.SQL_CEL_LIMPIO} = %s
                        ORDER BY id DESC LIMIT 1""", (WA._cel8(telefono),))
        fila = cur.fetchone()
        if not fila:
            conn.rollback()
            return None
        pedido_id, cliente_id, notas = fila
        texto = (notas or "")
        nuevo = W._cambiar_prefijo(texto, "📍 " + W.PUNTO_MAPA) if W.SIN_PUNTO in texto else texto
        cur.execute("UPDATE pedidos SET lat = %s, lng = %s, notas = %s WHERE id = %s",
                    (round(lat, 6), round(lng, 6), nuevo, pedido_id))
        if cliente_id:
            # Si ya tenía punto guardado, este vale solo para este pedido
            cur.execute("""UPDATE clientes SET lat = %s, lng = %s WHERE id = %s AND lat IS NULL""",
                        (round(lat, 6), round(lng, 6), cliente_id))
        conn.commit()
    confirmado(telefono, pedido_id)
    return pedido_id


# ── Preferencias (el carrito de WhatsApp no tiene espacio para notas) ──
MINUTOS_NOTA = 30
SIN_NOTA = {"no", "nada", "ninguna", "ninguno", "no gracias", "gracias", "muchas gracias", "ok", "okay",
            "listo", "dale", "perfecto", "si", "pura vida", "esta bien", "todo bien", "sin preferencias"}


def confirmado(telefono, pedido_id):
    """El pedido quedó completo: pedido_recibido y la pregunta de preferencias (una sola vez)."""
    WA.avisar(pedido_id, "pedido_recibido")
    if _hay(pedido_id, "carrito_nota"):
        return
    cuerpo = {
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": f"Su pedido #{pedido_id} quedó confirmado. ¿Tiene alguna preferencia? "
                             "(por ejemplo, qué tan madura la fruta). Escríbala aquí."},
            "action": {"buttons": [
                {"type": "reply", "reply": {"id": f"nota:no:{pedido_id}", "title": "Sin preferencias"}},
            ]},
        },
    }
    _mandar(telefono, cuerpo, "carrito_nota", pedido_id)


def _hay(pedido_id, etiqueta):
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""SELECT 1 FROM whatsapp_mensajes WHERE pedido_id = %s AND plantilla = %s
                           AND wamid IS NOT NULL LIMIT 1""", (pedido_id, etiqueta))
            return cur.fetchone() is not None
    except Exception:
        return False


def _esperando_nota(cur, cel8):
    """Pedido al que se le preguntó la preferencia hace menos de 30 min y no la cerró."""
    cur.execute("""SELECT m.pedido_id FROM whatsapp_mensajes m JOIN pedidos p ON p.id = m.pedido_id
                   WHERE m.plantilla = 'carrito_nota' AND m.telefono = %s AND m.wamid IS NOT NULL
                     AND m.recibido > NOW() - (%s * INTERVAL '1 minute') AND p.estado = 'Pendiente'
                     AND NOT EXISTS (SELECT 1 FROM whatsapp_mensajes f WHERE f.pedido_id = m.pedido_id
                                     AND f.plantilla = 'carrito_nota_fin')
                   ORDER BY m.id DESC LIMIT 1""", ("506" + cel8, MINUTOS_NOTA))
    fila = cur.fetchone()
    return fila[0] if fila else None


def anotar_preferencia(telefono, texto):
    cel8 = WA._cel8(telefono)
    texto = " ".join((texto or "").split())[:300]
    if not cel8 or not texto:
        return None
    with obtener_conexion() as conn:
        cur = conn.cursor()
        pedido_id = _esperando_nota(cur, cel8)
        if not pedido_id:
            return None
        if _normal(texto) in SIN_NOTA:
            conn.rollback()
            return sin_preferencias(telefono, pedido_id)
        cur.execute("UPDATE pedidos SET notas = COALESCE(notas, '') || %s WHERE id = %s",
                    (f" 📝 {texto}", pedido_id))
        conn.commit()
    if not _hay(pedido_id, "carrito_nota_ok"):     # se contesta solo la primera vez
        _texto(telefono, "Anotado ✅ Si quiere agregar algo más, escríbalo aquí.", "carrito_nota_ok", pedido_id)
    return pedido_id


def sin_preferencias(telefono, pedido_id):
    if _hay(pedido_id, "carrito_nota_fin"):
        return None
    _texto(telefono, "Perfecto, ¡gracias! Le avisamos cuando su pedido vaya en camino.", "carrito_nota_fin", pedido_id)
    return pedido_id


# ── 3. Lista ordenada por secciones ────────────────────────────────
def elegir_para_lista(productos, vendidos, orden_categorias):
    """Hasta 30 productos con existencia, los más vendidos primero, agrupados por categoría.
    productos = productos_catalogo(); vendidos = {id: veces}; orden_categorias = {nombre: orden}."""
    con_stock = [p for p in productos if p["en_stock"]]
    con_stock.sort(key=lambda p: (-vendidos.get(p["id"], 0), p["titulo"]))
    elegidos = con_stock[:MAX_LISTA]
    secciones = {}
    for p in elegidos:
        secciones.setdefault(p["categoria"], []).append(p)
    nombres = sorted(secciones, key=lambda c: (orden_categorias.get(c, 999), c))[:MAX_SECCIONES]
    return [{"title": c[:24], "product_items": [{"product_retailer_id": str(p["id"])}
                                                 for p in sorted(secciones[c], key=lambda x: x["titulo"])]}
            for c in nombres]


def _ya_mando_catalogo(cel8):
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""SELECT 1 FROM whatsapp_mensajes
                           WHERE plantilla = 'catalogo' AND telefono = %s AND wamid IS NOT NULL
                             AND recibido > NOW() - INTERVAL '10 minutes' LIMIT 1""", ("506" + cel8,))
            return cur.fetchone() is not None
    except Exception:
        return False


def mandar_catalogo(telefono):
    W = _web()
    cel8 = WA._cel8(telefono)
    if not cel8 or _ya_mando_catalogo(cel8):
        return None
    base = (os.environ.get("DOMINIO_PRINCIPAL") or "https://www.ecoltura.com").rstrip("/")
    productos = W.productos_catalogo(base)
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT d.producto_id, COUNT(*) FROM ventas_detalle d JOIN ventas v ON v.id = d.venta_id
                       WHERE v.fecha_venta >= NOW() - INTERVAL '60 days' AND v.estado <> 'Anulado'
                       GROUP BY d.producto_id""")
        vendidos = {r[0]: r[1] for r in cur.fetchall()}
        orden = {}
        try:
            cur.execute("SAVEPOINT oc")
            cur.execute("SELECT nombre, orden FROM categorias")
            orden = {r[0]: (r[1] if r[1] is not None else 999) for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT oc")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT oc")
    secciones = elegir_para_lista(productos, vendidos, orden)
    if not secciones:
        return None
    cuerpo = {
        "type": "interactive",
        "interactive": {
            "type": "product_list",
            "header": {"type": "text", "text": "Productos de Ecoltura"},
            "body": {"text": "Toque un producto para verlo, agréguelo al carrito y envíenos el carrito. "
                             "Ahí le preguntamos si lo quiere a domicilio o en la feria."},
            "footer": {"text": "Precios con IVA incluido"},
            "action": {"catalog_id": os.environ.get("WHATSAPP_CATALOG_ID", "").strip() or CATALOGO_ID_ECOLTURA,
                       "sections": secciones},
        },
    }
    if _mandar(telefono, cuerpo, "catalogo"):
        return True
    # Si Meta rechaza la lista (por ejemplo, un producto que todavía no está en el catálogo),
    # se manda el catálogo completo de WhatsApp.
    respaldo = {
        "type": "interactive",
        "interactive": {
            "type": "catalog_message",
            "body": {"text": "Aquí está nuestro catálogo. Agregue al carrito lo que guste y envíenoslo."},
            "action": {"name": "catalog_message",
                       "parameters": {"thumbnail_product_retailer_id": secciones[0]["product_items"][0]["product_retailer_id"]}},
        },
    }
    return _mandar(telefono, respaldo, "catalogo")
