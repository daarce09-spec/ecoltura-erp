# -*- coding: utf-8 -*-
"""
Web Pública ECOLTURA
Ubicación: modulos/tienda/web_publica.py
Blueprint registrado en app.py como: from modulos.tienda.web_publica import web_bp
"""
import os
import math
import time
import threading
from flask import Blueprint, render_template, jsonify, request, abort, make_response, send_from_directory, current_app
from db.conexion import obtener_conexion
from modulos.push import notificar_admins, vincular_suscripciones_huerfanas
from modulos.categorias import asegurar_categorias
from modulos.correo import correo_valido, enviar_confirmacion_pedido
from modulos.whatsapp_avisos import avisar as avisar_whatsapp
from modulos.listas_precios import precios_cliente, cliente_de_sesion, precio_efectivo
from datetime import datetime, timedelta


# Los viernes se reciben pedidos para la entrega de ESE día hasta la 1:00 p. m.
# Hasta esa hora todo funciona como cualquier día (editar, cancelar, sumar al pedido).
# Desde la 1:00 p. m. los pedidos en curso ya no se cambian y lo nuevo va para el
# viernes siguiente.
HORA_CORTE_VIERNES = 13


def _ahora_cr():
    return datetime.utcnow() - timedelta(hours=6)       # hora de Costa Rica (UTC-6)


def _es_viernes():
    """True los viernes DESDE la hora de corte (antes de esa hora es un día normal)."""
    ahora = _ahora_cr()
    return ahora.weekday() == 4 and ahora.hour >= HORA_CORTE_VIERNES


MSJ_VIERNES = "¡Ya estamos preparando tu pedido! 🌱 Para hacerle cambios, escribinos por WhatsApp y con gusto te ayudamos."

web_bp = Blueprint("web_bp", __name__)


# ── FOTOS DE PRODUCTO ──────────────────────────────────────────────
# Las fotos que se suben desde el Admin se guardan en la base (tabla producto_fotos),
# así no hace falta hacer push para cambiar una foto y entran en el backup diario.
# Si un producto no tiene foto en la base, se usa la de static/img/productos (la de siempre).
CARPETA_FOTOS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                             "static", "img", "productos")


@web_bp.route("/foto/producto/<int:pid>.jpg")
def foto_producto(pid):
    fila = None
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""SELECT imagen, mime, EXTRACT(EPOCH FROM actualizado)::bigint
                           FROM producto_fotos WHERE producto_id = %s""", (pid,))
            fila = cur.fetchone()
    except Exception:
        fila = None   # la tabla aún no existe: se usa la foto de siempre
    pedida = request.args.get("v", "")
    if fila and not fila[0]:
        abort(404)   # la foto se quitó desde el Admin
    if fila:
        version = str(fila[2])
        if request.if_none_match and version in request.if_none_match:
            resp = make_response("", 304)
        else:
            resp = make_response(bytes(fila[0]))
            resp.headers["Content-Type"] = fila[1] or "image/jpeg"
        resp.set_etag(version)
        # Con ?v= de la versión actual la foto no cambia nunca: Cloudflare y el celular la guardan
        resp.headers["Cache-Control"] = ("public, max-age=31536000, immutable" if pedida == version
                                         else "public, max-age=60")
        return resp
    if not os.path.isfile(os.path.join(CARPETA_FOTOS, f"{pid}.jpg")):
        abort(404)
    resp = send_from_directory(CARPETA_FOTOS, f"{pid}.jpg")
    resp.headers["Cache-Control"] = "public, max-age=600"
    return resp


# ─────────────────────────────────────────────
#  LÍMITE DE INTENTOS POR CONEXIÓN (anti-bots)
#  Un cliente normal busca su celular 1-2 veces y manda 1 pedido; un bot que
#  prueba cientos de celulares o manda pedidos falsos (y con ellos correos desde
#  nuestro dominio) queda frenado. Se guarda en memoria: al reiniciar se limpia.
# ─────────────────────────────────────────────
_LIMITES = {
    "cliente":  (10, 600),   # búsquedas por celular: 10 cada 10 min
    "pedido":   (6, 600),    # pedidos nuevos: 6 cada 10 min
    "editar":   (20, 600),   # editar / cancelar un pedido: 20 cada 10 min
    "visita":   (5, 600),    # reservas de visita: 5 cada 10 min
}
_usos = {}                    # (tipo, ip) -> [horas de cada intento]
_usos_candado = threading.Lock()


def _ip_cliente():
    """IP real: Railway la agrega AL FINAL de X-Forwarded-For (lo anterior lo puede inventar cualquiera)."""
    # Detrás de Cloudflare, Railway solo ve la IP del servidor de Cloudflare (compartida
    # por muchos clientes); Cloudflare manda la IP real del cliente en CF-Connecting-IP.
    cf = request.headers.get("CF-Connecting-IP", "").strip()
    if cf:
        return cf
    cadena = [x.strip() for x in request.headers.get("X-Forwarded-For", "").split(",") if x.strip()]
    return cadena[-1] if cadena else (request.remote_addr or "")


def _demasiados(tipo):
    """True si esta conexión ya pasó el límite de `tipo`; si no, cuenta este intento."""
    maximo, ventana = _LIMITES[tipo]
    ahora = time.time()
    clave = (tipo, _ip_cliente())
    with _usos_candado:
        if len(_usos) > 5000:                     # limpieza de vez en cuando
            for k in [k for k, v in _usos.items() if not v or ahora - v[-1] > 3600]:
                _usos.pop(k, None)
        horas = [t for t in _usos.get(clave, []) if ahora - t < ventana]
        if len(horas) >= maximo:
            _usos[clave] = horas
            return True
        horas.append(ahora)
        _usos[clave] = horas
    return False


# ─────────────────────────────────────────────
#  TURNSTILE (Cloudflare): comprueba que quien envía el pedido es una persona.
#  Se activa solo si en Railway existen TURNSTILE_SITE_KEY y TURNSTILE_SECRET_KEY.
#  Si Cloudflare no responde, el pedido pasa igual (nunca se bloquea a un cliente
#  por una falla de ellos).
# ─────────────────────────────────────────────
TURNSTILE_SITE_KEY = os.environ.get("TURNSTILE_SITE_KEY", "").strip()
TURNSTILE_SECRET = os.environ.get("TURNSTILE_SECRET_KEY", "").strip()


def _es_persona(token):
    """True si Turnstile confirma el token (o si Turnstile no está activo / no responde)."""
    if not TURNSTILE_SECRET:
        return True
    if not token:
        return False
    import json as _json
    import urllib.parse
    import urllib.request
    try:
        datos = urllib.parse.urlencode({"secret": TURNSTILE_SECRET, "response": token,
                                        "remoteip": _ip_cliente()}).encode()
        req = urllib.request.Request("https://challenges.cloudflare.com/turnstile/v0/siteverify", data=datos)
        with urllib.request.urlopen(req, timeout=6) as r:
            return bool(_json.load(r).get("success"))
    except Exception as ex:
        print("Turnstile no respondió; el pedido pasa igual:", ex)
        return True


# Freno general: si en 10 minutos llegan más pedidos que esto (lo normal son ~40 por
# SEMANA), se pausan los correos y avisos automáticos y se avisa una sola vez al equipo.
FRENO_PEDIDOS_10MIN = int(os.environ.get("FRENO_PEDIDOS_10MIN", "25"))


MSJ_LIMITE = "Recibimos muchos intentos desde esta conexión. Esperá unos minutos o escribinos por WhatsApp al 8993-5973."

# El orden de las categorías de la tienda sale de la tabla `categorias` (se administra desde el Admin)
asegurar_categorias()

# Columna "destacado" (la maneja el Admin); aquí se asegura por si la tienda arranca primero
def _asegurar_destacado():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS destacado BOOLEAN DEFAULT FALSE")
            cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS regenerativo BOOLEAN DEFAULT FALSE")
            # Correo opcional del cliente (para la confirmación del pedido)
            cur.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS correo VARCHAR(120)")
            # Ubicación de entrega marcada en el mapa (opcional)
            cur.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS lat NUMERIC(9,6), ADD COLUMN IF NOT EXISTS lng NUMERIC(9,6)")
            cur.execute("ALTER TABLE pedidos  ADD COLUMN IF NOT EXISTS lat NUMERIC(9,6), ADD COLUMN IF NOT EXISTS lng NUMERIC(9,6)")
            conn.commit()
    except Exception as ex:
        print("No se pudo asegurar la columna destacado:", ex)

_asegurar_destacado()


def normalizar_celular(valor):
    """Deja solo los 8 dígitos del número: ignora guiones, espacios, paréntesis y el +506."""
    digitos = "".join(c for c in str(valor or "") if c.isdigit())
    if len(digitos) > 8 and digitos.startswith("506"):
        digitos = digitos[3:]
    return digitos

# Compara contra los últimos 8 dígitos de lo guardado (aunque esté como 8888-7777 o +506 8888 7777)
SQL_CEL_LIMPIO = "RIGHT(REGEXP_REPLACE(COALESCE(celular, ''), '[^0-9]', '', 'g'), 8)"

# ─────────────────────────────────────────────
#  PÁGINA PRINCIPAL (sirve el HTML de la web)
# ─────────────────────────────────────────────
@web_bp.route("/")
def index():
    return render_template("tienda/web_index.html", viernes_cerrado=_es_viernes(),
                           es_viernes_hoy=_ahora_cr().weekday() == 4,
                           turnstile_site_key=TURNSTILE_SITE_KEY if TURNSTILE_SECRET else "",
                           # Píxel de Meta (publicidad): solo si existe la variable en Railway
                           meta_pixel_id="".join(c for c in os.environ.get("META_PIXEL_ID", "") if c.isdigit()))


# ─────────────────────────────────────────────
#  CATÁLOGO PARA WHATSAPP (Meta Commerce Manager)
#  Meta lee esta dirección cada hora ("fuente de datos programada") y copia los productos
#  al catálogo de WhatsApp. Sale de la misma base que la tienda: si se agrega un producto,
#  cambia un precio, se oculta o se agota, WhatsApp se actualiza solo.
#  El "id" es el id del producto en Ecoltura: así, cuando un cliente manda un carrito
#  por WhatsApp, se sabe exactamente qué producto pidió.
# ─────────────────────────────────────────────
# Categorías que Meta no permite en el catálogo (Políticas de comercio: "animales y productos de
# origen animal" incluye huevos, carne y pescado crudos). Se siguen vendiendo en la tienda y por
# mensaje; solo no se publican en WhatsApp, para no acumular rechazos en la cuenta de comercio.
CATEGORIAS_FUERA_DE_META = {"huevos"}


def productos_catalogo(base):
    """Productos que van al catálogo de WhatsApp (los mismos que lee Meta cada hora).
    Lista de dicts: id, titulo, detalle, en_stock, precio (por kg si se vende por gramo),
    link, imagen, categoria."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT p.id, p.nombre, COALESCE(p.categoria, 'General'), COALESCE(p.unidad, ''),
                   COALESCE(to_jsonb(p)->>'descripcion', ''), p.precio, p.grupo_id,
                   (SELECT COALESCE(SUM(cantidad), 0) FROM inventario_movimientos
                     WHERE producto_id = p.id AND tipo = 'C')
                 - (SELECT COALESCE(SUM(CASE WHEN tipo = 'F' THEN cantidad
                                             WHEN tipo = 'A' THEN -cantidad ELSE 0 END), 0)
                      FROM inventario_movimientos WHERE producto_id = p.id) AS stock,
                   COALESCE(to_jsonb(p)->>'nombre_variante', ''),
                   COALESCE(to_jsonb(p)->>'destacado', 'false') = 'true'
            FROM productos p
            WHERE p.visible_web = TRUE AND p.id <> 118 AND COALESCE(p.precio, 0) > 0
            ORDER BY p.nombre
        """)
        filas = cur.fetchall()
        # Productos con foto subida desde el Admin (y no quitada)
        con_foto = set()
        try:
            cur.execute("SAVEPOINT cw")
            cur.execute("SELECT producto_id FROM producto_fotos WHERE imagen IS NOT NULL")
            con_foto = {r[0] for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT cw")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT cw")
        # Foto del grupo (la de la opción más cara), para variantes sin foto propia
        foto_grupo = {}
        try:
            cur.execute("SAVEPOINT cg")
            cur.execute("""SELECT DISTINCT ON (grupo_id) grupo_id, id FROM productos
                           WHERE grupo_id IS NOT NULL ORDER BY grupo_id, precio DESC, id""")
            foto_grupo = {r[0]: r[1] for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT cg")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT cg")

    def tiene_foto(pid):
        return pid in con_foto or os.path.exists(os.path.join(CARPETA_FOTOS, f"{pid}.jpg"))

    salida = []
    for pid, nombre, categoria, unidad, descripcion, precio, grupo_id, stock, variante, destacado in filas:
        if (categoria or "").strip().lower() in CATEGORIAS_FUERA_DE_META:
            continue                     # Meta no permite venderlos en su catálogo (ver arriba)
        foto = pid if tiene_foto(pid) else foto_grupo.get(grupo_id)
        if not foto or not tiene_foto(foto):
            continue                     # Meta no acepta productos sin foto
        titulo = (nombre or "").strip()[:150]
        # Lo que se vende por gramo se publica por kilo (si no, WhatsApp mostraría ₡2,50).
        # Al convertir un carrito de WhatsApp en pedido: cantidad × 1000 gramos.
        por_gramo = unidad.strip().lower() in ("gramo", "gramos", "g")
        if por_gramo:
            precio, unidad = float(precio) * 1000, "kg"
        detalle = (descripcion or "").strip() or f"{titulo} · Ecoltura, agricultura regenerativa."
        if unidad and unidad.lower() not in detalle.lower():
            detalle = f"Por {unidad}. {detalle}"
        salida.append({"id": pid, "titulo": titulo, "detalle": detalle[:5000],
                       "en_stock": float(stock or 0) > 0, "precio": float(precio),
                       "link": f"{base}/?producto={pid}", "imagen": f"{base}/foto/producto/{foto}.jpg",
                       "categoria": categoria,
                       # Opciones de un mismo producto (papaya pequeña / mediana / grande): Meta las
                       # agrupa por item_group_id y muestra la opción (size) para elegir
                       "grupo": f"g{grupo_id}" if grupo_id else "",
                       "variante": (variante or "").strip()[:100] if grupo_id else "",
                       # Los que Sandoval marca como destacados: conjunto "Destacados" en Meta
                       "destacado": bool(destacado)})
    return salida


@web_bp.route("/catalogo-whatsapp.csv")
def catalogo_whatsapp():
    import csv
    import io
    base = (os.environ.get("DOMINIO_PRINCIPAL") or request.url_root).rstrip("/")
    salida = io.StringIO()
    w = csv.writer(salida)
    w.writerow(["id", "title", "description", "availability", "condition", "price",
                "link", "image_link", "brand", "product_type", "item_group_id", "size", "custom_label_0"])
    for p in productos_catalogo(base):
        w.writerow([str(p["id"]), p["titulo"], p["detalle"],
                    "in stock" if p["en_stock"] else "out of stock", "new",
                    f"{p['precio']:.2f} CRC", p["link"], p["imagen"], "Ecoltura", p["categoria"],
                    p["grupo"], p["variante"] or (p["titulo"] if p["grupo"] else ""),
                    "destacado" if p["destacado"] else ""])
    resp = make_response(salida.getvalue())
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp


# ─────────────────────────────────────────────
#  API: PRODUCTOS VISIBLES EN LA WEB
# ─────────────────────────────────────────────
@web_bp.route("/api/productos")
def api_productos():
    """
    Devuelve productos con visible_web=TRUE y stock > 0.
    Incluye: id, nombre, categoria, unidad, precio, stock_real.
    El frontend construye la URL de la foto como /static/img/productos/{id}.jpg
    """
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT
                p.id,
                p.nombre,
                COALESCE(p.categoria, 'General')  AS categoria,
                p.unidad,
                p.precio,
                -- Stock real por kardex (mismo cálculo que el app interno)
                (
                    SELECT COALESCE(SUM(cantidad), 0)
                    FROM inventario_movimientos
                    WHERE producto_id = p.id AND tipo = 'C'
                ) -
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
                ) AS stock_real,
                p.grupo_id,
                p.grupo_nombre,
                p.nombre_variante,
                COALESCE(p.destacado, FALSE),
                COALESCE(p.regenerativo, FALSE)
            FROM productos p
            WHERE p.visible_web = TRUE OR p.id = 118   -- Express (envío) va siempre
            ORDER BY
                COALESCE((SELECT c.orden FROM categorias c
                          WHERE LOWER(c.nombre) = LOWER(REGEXP_REPLACE(TRIM(COALESCE(p.categoria, '')), '\\s+', ' ', 'g'))
                          LIMIT 1), 999),
                p.nombre
        """)
        rows = cur.fetchall()

        # "Más vendidos": cuántas ventas tuvo cada producto en los últimos 60 días.
        # Si algo falla aquí, la tienda sigue funcionando sin ese dato.
        ventas_por_producto = {}
        try:
            cur.execute("SAVEPOINT rk")
            cur.execute("""
                SELECT vd.producto_id, COUNT(DISTINCT v.id)
                FROM ventas_detalle vd JOIN ventas v ON v.id = vd.venta_id
                WHERE v.fecha_venta::timestamp >= NOW() - INTERVAL '60 days'
                  AND COALESCE(v.estado, '') NOT ILIKE 'anul%'
                GROUP BY vd.producto_id
            """)
            ventas_por_producto = {r[0]: int(r[1]) for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT rk")
        except Exception as ex:
            print("No se pudo calcular más vendidos:", ex)
            cur.execute("ROLLBACK TO SAVEPOINT rk")

        # Pesos preestablecidos (kg/g) por producto — parametrizables desde
        # la tabla producto_pesos, sin necesidad de tocar código para
        # agregar o quitar opciones.
        # Foto de cada grupo: la de su opción más cara, contando TODAS las opciones del grupo
        # (aunque estén agotadas u ocultas). Así, si se acaba el sabor que tiene la foto,
        # la tarjeta del grupo no se queda sin imagen.
        foto_grupo = {}
        try:
            cur.execute("SAVEPOINT fg")
            cur.execute("""
                SELECT DISTINCT ON (grupo_id) grupo_id, id
                FROM productos WHERE grupo_id IS NOT NULL
                ORDER BY grupo_id, precio DESC, id
            """)
            foto_grupo = {r[0]: r[1] for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT fg")
        except Exception as ex:
            print("No se pudo leer la foto de los grupos:", ex)
            cur.execute("ROLLBACK TO SAVEPOINT fg")

        # Versión de la foto subida desde el Admin (cambia cada vez que se sube una nueva)
        foto_v = {}
        try:
            cur.execute("SAVEPOINT fv")
            cur.execute("SELECT producto_id, EXTRACT(EPOCH FROM actualizado)::bigint FROM producto_fotos")
            foto_v = {r[0]: int(r[1]) for r in cur.fetchall()}
            cur.execute("RELEASE SAVEPOINT fv")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT fv")   # tabla aún no creada: fotos de siempre

        cur.execute("SELECT producto_id, gramos FROM producto_pesos ORDER BY producto_id, gramos")
        pesos_por_producto = {}
        for producto_id, gramos in cur.fetchall():
            pesos_por_producto.setdefault(producto_id, []).append(gramos)

        # Cliente con sesión iniciada y lista de precios: ve sus precios especiales
        especiales = {}
        try:
            cur.execute("SAVEPOINT lp")
            _, especiales = precios_cliente(cur, cliente_de_sesion(cur))
            cur.execute("RELEASE SAVEPOINT lp")
        except Exception as ex:
            print("No se pudieron leer los precios especiales:", ex)
            cur.execute("ROLLBACK TO SAVEPOINT lp")

    productos = [
        {
            "id":        r[0],
            "nombre":    r[1],
            "categoria": " ".join(str(r[2] or "General").split()) or "General",
            "unidad":    r[3],
            "precio":    float(r[4]),
            "stock":     float(r[5]),
            "pesos":     pesos_por_producto.get(r[0], []),
            "grupo_id":       r[6],
            "grupo_nombre":   r[7],
            "nombre_variante": r[8],
            "destacado": bool(r[9]),
            "regenerativo": bool(r[10]),
            "ventas": ventas_por_producto.get(r[0], 0),
            "foto_v": foto_v.get(r[0], 0),
        }
        for r in rows
        if float(r[5]) > 0 or r[0] == 118   # solo con stock; Express (118) siempre, aunque su stock llegue a 0
    ]
    # Lista de precios del cliente: el precio fijo reemplaza al normal (sin marca);
    # el % general se muestra como descuento (precio normal tachado y "−10%")
    for p in productos:
        if p["id"] in especiales:
            precio, pct = especiales[p["id"]]
            p["precio"] = precio_efectivo(precio, pct)
            if pct:
                p["precio_normal"] = precio
                p["desc"] = pct

    # Agrupar productos que comparten grupo_id en una sola tarjeta con
    # variantes (ej. "Miel de abeja" con 1.4kg / 750g / 360g) — parametrizable
    # desde las columnas grupo_id/grupo_nombre/nombre_variante, sin tocar código.
    grupos = {}
    resultado = []
    for p in productos:
        gid = p.pop("grupo_id")
        gnom = p.pop("grupo_nombre")
        p["nombre_variante"] = p.pop("nombre_variante")
        if gid:
            if gid not in grupos:
                entrada = {
                    "esGrupo": True,
                    "id": f"g{gid}",
                    "nombre": gnom or p["nombre"],
                    "categoria": p["categoria"],
                    "variantes": [],
                    "destacado": False,
                    "regenerativo": False,
                    "ventas": 0,
                    "foto_id": foto_grupo.get(gid),
                    "foto_v": foto_v.get(foto_grupo.get(gid), 0),
                }
                grupos[gid] = entrada
                resultado.append(entrada)
            grupos[gid]["variantes"].append(p)
            grupos[gid]["destacado"] = grupos[gid]["destacado"] or p["destacado"]
            grupos[gid]["regenerativo"] = grupos[gid]["regenerativo"] or p["regenerativo"]
            grupos[gid]["ventas"] += p["ventas"]
        else:
            del p["nombre_variante"]
            resultado.append(p)

    return jsonify(resultado)


# ─────────────────────────────────────────────
#  API: ENVIAR PEDIDO
# ─────────────────────────────────────────────
#  API: BUSCAR CLIENTE POR CELULAR (precarga)
# ─────────────────────────────────────────────
@web_bp.route("/api/cliente/<celular>")
def api_cliente_por_celular(celular):
    """Si el celular ya existe, devuelve nombre, dirección Y el historial combinado
    de TODOS los clientes que comparten ese celular (familia que comparte teléfono)."""
    celular = normalizar_celular(celular)
    if len(celular) < 8:
        return jsonify({"existe": False})
    if _demasiados("cliente"):
        return jsonify({"existe": False})        # sin aviso: para el cliente normal no cambia nada

    with obtener_conexion() as conn:
        cur = conn.cursor()

        # 1. Todos los clientes con ese celular (puede haber varios: familia)
        cur.execute(
            f"SELECT id, nombre, direccion FROM clientes WHERE {SQL_CEL_LIMPIO} = %s ORDER BY id",
            (celular,)
        )
        clientes = cur.fetchall()
        if not clientes:
            return jsonify({"existe": False})

        ids = [c[0] for c in clientes]
        # Nombre y dirección: usar el del registro más reciente (último id)
        nombre    = clientes[-1][1]
        direccion = clientes[-1][2] or ""

        # 2. Última compra — la venta más reciente entre TODOS los registros del celular
        cur.execute("""
            SELECT p.id, p.nombre, p.unidad, p.precio, d.cantidad,
                   (
                       (SELECT COALESCE(SUM(cantidad),0) FROM inventario_movimientos
                        WHERE producto_id = p.id AND tipo = 'C')
                       -
                       (SELECT COALESCE(SUM(CASE WHEN tipo='F' THEN cantidad
                                                 WHEN tipo='A' THEN -cantidad ELSE 0 END),0)
                        FROM inventario_movimientos WHERE producto_id = p.id)
                   ) AS stock
            FROM ventas v
            JOIN ventas_detalle d ON d.venta_id = v.id
            JOIN productos p      ON p.id = d.producto_id
            WHERE v.cliente_id = ANY(%s)
              AND v.estado != 'Anulado'
              AND p.visible_web = TRUE
              AND v.id = (
                  SELECT v2.id FROM ventas v2
                  WHERE v2.cliente_id = ANY(%s) AND v2.estado != 'Anulado'
                  ORDER BY v2.fecha_venta DESC, v2.id DESC
                  LIMIT 1
              )
            ORDER BY p.nombre
        """, (ids, ids))

        ultima_compra = []
        for r in cur.fetchall():
            stock = float(r[5] or 0)
            if stock > 0:   # solo productos que aún se pueden comprar
                ultima_compra.append({
                    "id": r[0],
                    "nombre": r[1],
                    "unidad": r[2],
                    "precio": float(r[3]),
                    "cantidad": float(r[4]),
                    "stock": stock
                })

        # 3. Frecuencia de compra — historial COMBINADO, solo productos visibles en web
        cur.execute("""
            SELECT d.producto_id, COUNT(DISTINCT v.id) AS veces
            FROM ventas v
            JOIN ventas_detalle d ON d.venta_id = v.id
            JOIN productos p      ON p.id = d.producto_id
            WHERE v.cliente_id = ANY(%s)
              AND v.estado != 'Anulado'
              AND p.visible_web = TRUE
            GROUP BY d.producto_id
            ORDER BY veces DESC, d.producto_id
        """, (ids,))
        productos_frecuentes = [r[0] for r in cur.fetchall()]

    return jsonify({
        "existe": True,
        "nombre": nombre,
        # La dirección escrita ya no se devuelve: la tienda usa el mapa y es el dato más delicado
        "ultima_compra": ultima_compra,
        "productos_frecuentes": productos_frecuentes
    })


# ─────────────────────────────────────────────
@web_bp.route("/api/pedidos", methods=["POST"])
def api_pedidos():
    """
    Recibe el pedido de la web.
    Body JSON:
    {
        "nombre":  "María García",
        "cedula":  "123456789",
        "celular": "88887777",
        "notas":   "...",
        "items": [
            {"producto_id": 1, "cantidad": 2},
            ...
        ]
    }
    1. Busca al cliente por cédula; si no existe lo crea.
    2. Inserta en pedidos + pedidos_detalle.
    3. Retorna {"ok": true, "pedido_id": N}.
    """
    if _demasiados("pedido"):
        return jsonify({"ok": False, "error": MSJ_LIMITE}), 429
    data = request.get_json(force=True)
    if not _es_persona(data.get("turnstile")):
        return jsonify({"ok": False, "turnstile": True,
                        "error": "No pudimos confirmar que sos una persona. Esperá unos segundos e intentá de nuevo."}), 400

    nombre    = (data.get("nombre")    or "").strip()
    celular   = normalizar_celular(data.get("celular"))
    direccion = (data.get("direccion") or "").strip()
    notas     = (data.get("notas")     or "").strip()
    items     = data.get("items", [])
    agregar_a = (data.get("agregar_a") or "").strip()   # token del pedido en curso que ve el cliente
    correo    = correo_valido(data.get("correo"))           # opcional: si viene mal escrito se ignora
    lat, lng  = _coordenadas(data)                         # opcional: punto de entrega en el mapa
    # Cómo lo recibe: a domicilio (con envío y mapa) o en la feria (lo recoge, sin envío)
    entrega   = "feria" if (data.get("entrega") or "").strip().lower() == "feria" else "domicilio"
    if entrega == "feria":
        lat, lng = None, None
    # "No logro marcar mi casa": se acepta el pedido sin punto y la oficina lo pide por WhatsApp
    sin_ubicacion = entrega == "domicilio" and bool(data.get("sin_ubicacion"))

    if not nombre or not celular:
        return jsonify({"ok": False, "error": "Nombre y celular son obligatorios."}), 400
    if len(celular) != 8:
        return jsonify({"ok": False, "error": "El celular debe tener 8 dígitos."}), 400
    # A domicilio, lo que manda es el punto en el mapa (la dirección escrita ya no se pide)
    if not items:
        return jsonify({"ok": False, "error": "El pedido está vacío."}), 400

    with obtener_conexion() as conn:
        cur = conn.cursor()

        # 1. Buscar o crear cliente — MATCH POR CELULAR
        cliente_id = None
        cur.execute(f"SELECT id FROM clientes WHERE {SQL_CEL_LIMPIO} = %s ORDER BY id LIMIT 1", (celular,))
        row = cur.fetchone()
        if row:
            cliente_id = row[0]
            # Actualizar nombre y dirección con los datos más recientes.
            # Si recoge en la feria, la dirección de su casa NO se toca.
            if direccion:
                cur.execute(
                    "UPDATE clientes SET nombre=%s, direccion=%s WHERE id=%s",
                    (nombre, direccion, cliente_id)
                )
            else:
                cur.execute("UPDATE clientes SET nombre=%s WHERE id=%s", (nombre, cliente_id))
        else:
            # Cliente nuevo desde la web: cédula vacía (se completa luego desde el app),
            # marcado como cliente_domicilio = TRUE (la web siempre es entrega a domicilio)
            cur.execute("""
                INSERT INTO clientes
                    (nombre, cedula, celular, direccion,
                     cliente_feria, cliente_domicilio,
                     cliente_suscripcion, cliente_sin_modelo_venta)
                VALUES (%s, NULL, %s, %s, FALSE, TRUE, FALSE, FALSE)
                RETURNING id
            """, (nombre, celular, direccion))
            cliente_id = cur.fetchone()[0]

        if entrega == "feria":
            cur.execute("UPDATE clientes SET cliente_feria = TRUE WHERE id = %s", (cliente_id,))

        # 1c. Ubicación: si la marcó, queda guardada en su ficha para el próximo pedido
        if lat is not None:
            cur.execute("UPDATE clientes SET lat = %s, lng = %s WHERE id = %s", (lat, lng, cliente_id))

        # 1b. Correo: si lo escribió se guarda; si no, se usa el que ya teníamos
        if correo:
            cur.execute("UPDATE clientes SET correo = %s WHERE id = %s", (correo, cliente_id))
        else:
            cur.execute("SELECT correo FROM clientes WHERE id = %s", (cliente_id,))
            correo = correo_valido((cur.fetchone() or [None])[0])

        # 1a. Si este celular activó antes la campana sin ser cliente, se vincula ahora
        vincular_suscripciones_huerfanas(cur)

        # 2. Validar productos y agrupar cantidades (si un producto viene repetido, se suma)
        try:
            nuevos = _agrupar_items(items)
        except (ValueError, KeyError, TypeError):
            return jsonify({"ok": False, "error": "El pedido tiene datos inválidos."}), 400
        nuevos.pop(ID_EXPRESS, None)
        if not nuevos:
            return jsonify({"ok": False, "error": "El pedido está vacío."}), 400
        precios = _precios_disponibles(cur, list(nuevos.keys()))
        if precios is None:
            return jsonify({"ok": False, "error": "Uno o más productos no están disponibles."}), 400
        # Precios especiales: solo si inició sesión con su cuenta (no por escribir un celular)
        # y el pedido queda a nombre de esa misma ficha de cliente.
        sesion = cliente_de_sesion(cur)
        lista, especiales = precios_cliente(cur, sesion if sesion == cliente_id else None, list(nuevos.keys()))
        descs = _aplicar_condiciones(precios, especiales)
        usa_lista = lista[0] if especiales else None

        # 3. ¿Ya tiene un pedido abierto? Entonces se une a ese: así el cliente nunca
        #    tiene dos pedidos pendientes a la vez. Primero el pedido en curso que la
        #    tienda le muestra (por su enlace privado); si no, el de este celular.
        #    Los viernes no se une: se crea uno aparte.
        abierto = None
        if not _es_viernes():
            if agregar_a:
                cur.execute("SELECT id, token, lat FROM pedidos WHERE token = %s AND estado = 'Pendiente'", (agregar_a,))
                abierto = cur.fetchone()
            if not abierto:
                cur.execute(f"""
                    SELECT id, token, lat FROM pedidos
                    WHERE estado = 'Pendiente' AND {SQL_CEL_LIMPIO} = %s
                    ORDER BY id DESC LIMIT 1
                """, (celular,))
                abierto = cur.fetchone()

        # La ubicación en el mapa es obligatoria: sin ella el repartidor no puede armar la ruta.
        # Solo se acepta sin punto si se agrega a un pedido en curso que ya lo tiene.
        if entrega == "domicilio" and lat is not None and _en_centro_por_defecto(lat, lng):
            lat, lng = None, None   # pin sin mover: se le vuelve a pedir el punto
        if entrega == "domicilio" and lat is None and not sin_ubicacion:
            conn.rollback()
            return jsonify({"ok": False, "falta_ubicacion": True,
                            "error": "Marcá en el mapa dónde te llevamos el pedido."}), 400

        if abierto:
            pedido_id, token = abierto[0], abierto[1]
            existentes = _leer_lineas(cur, pedido_id)
            for pid, cant in nuevos.items():
                if pid in existentes:
                    cant_vieja, precio, tipo, valor = existentes[pid]
                    cur.execute("""UPDATE pedidos_detalle SET cantidad = %s
                                   WHERE pedido_id = %s AND producto_id = %s""",
                                (cant_vieja + cant, pedido_id, pid))
                else:
                    _insertar_linea(cur, pedido_id, pid, cant, precios[pid], descs.get(pid))
            # La forma de entrega que elige ahora vale para todo el pedido
            cur.execute("SELECT COALESCE(entrega, 'domicilio'), notas FROM pedidos WHERE id = %s", (pedido_id,))
            entrega_antes, notas_antes = cur.fetchone()
            if entrega != entrega_antes:
                prefijo = PREFIJO_FERIA if entrega == "feria" else f"📍 {direccion or (PUNTO_MAPA if lat is not None else SIN_PUNTO)}"
                cur.execute("UPDATE pedidos SET entrega = %s, notas = %s WHERE id = %s",
                            (entrega, _cambiar_prefijo(notas_antes, prefijo), pedido_id))
            _asegurar_express(cur, pedido_id)
            total = _recalcular_total_pedido(cur, pedido_id)
            if usa_lista:
                cur.execute("UPDATE pedidos SET lista_precios_id = %s WHERE id = %s", (usa_lista, pedido_id))
            extra = f" ➕ {notas}" if notas else ""
            cur.execute("""UPDATE pedidos SET modificado = TRUE, modificado_en = NOW(), creado = NOW(),
                                  notas = COALESCE(notas, '') || %s,
                                  lat = COALESCE(%s, lat), lng = COALESCE(%s, lng)
                           WHERE id = %s""", (extra, lat, lng, pedido_id))
            conn.commit()
            unido = True
        else:
            # 4. Pedido nuevo (la dirección va en notas para que el admin la vea)
            prefijo = PREFIJO_FERIA if entrega == "feria" else f"📍 {direccion or (PUNTO_MAPA if lat is not None else SIN_PUNTO)}"
            notas_completa = prefijo + (f" — {notas}" if notas else "")
            cur.execute("""
                INSERT INTO pedidos
                    (cliente_id, nombre_contacto, cedula, celular, notas, total_estimado, estado, creado, lat, lng, entrega,
                 lista_precios_id)
                VALUES (%s, %s, '', %s, %s, 0, 'Pendiente', NOW(), %s, %s, %s, %s)
                RETURNING id, token
            """, (cliente_id, nombre, celular, notas_completa, lat, lng, entrega, usa_lista))
            pedido_id, token = cur.fetchone()
            for pid, cant in nuevos.items():
                _insertar_linea(cur, pedido_id, pid, cant, precios[pid], descs.get(pid))
            _asegurar_express(cur, pedido_id)
            total = _recalcular_total_pedido(cur, pedido_id)
            conn.commit()
            unido = False

    # Freno general: ¿llegaron demasiados pedidos en los últimos 10 minutos?
    freno, recientes = False, 0
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM pedidos WHERE creado >= NOW() - INTERVAL '10 minutes'")
            recientes = cur.fetchone()[0]
        freno = recientes > FRENO_PEDIDOS_10MIN
    except Exception as ex:
        print("No se pudo revisar el freno de pedidos:", ex)
    if freno:
        if recientes == FRENO_PEDIDOS_10MIN + 1:          # se avisa una sola vez
            try:
                notificar_admins("⚠️ Demasiados pedidos seguidos",
                                 f"Llegaron {recientes} pedidos en 10 minutos. Se pausaron los correos y avisos. Revisá la bandeja.",
                                 "/admin/pedidos")
            except Exception:
                pass
        print(f"Freno activo: {recientes} pedidos en 10 min; pedido #{pedido_id} sin correo ni aviso.")
        return jsonify({"ok": True, "pedido_id": pedido_id, "token": token, "unido": unido,
                        "proximo_viernes": _es_viernes() and not unido, "correo": "", "total": total})

    # Aviso al celular de quienes tienen activadas las notificaciones del admin
    try:
        if unido:
            notificar_admins(f"🛒 Pedido #{pedido_id} actualizado", f"{nombre} agregó productos · ₡{total:,.0f}", f"/admin/pedidos/{pedido_id}")
        else:
            notificar_admins("🛒 Nuevo pedido web", f"{nombre} · ₡{total:,.0f}", f"/admin/pedidos/{pedido_id}")
    except Exception as ex:
        print(f"No se pudo avisar del pedido #{pedido_id}: {ex}")

    # Correo de confirmación al cliente (en segundo plano; nunca frena el pedido)
    try:
        enviar_confirmacion_pedido(correo, token, _base_tienda(), unido)
    except Exception as ex:
        print(f"No se pudo preparar el correo del pedido #{pedido_id}: {ex}")

    # Aviso por WhatsApp al cliente (en segundo plano)
    avisar_whatsapp(pedido_id, "pedido_actualizado" if unido else "pedido_recibido")

    return jsonify({"ok": True, "pedido_id": pedido_id, "token": token, "unido": unido,
                    "proximo_viernes": _es_viernes() and not unido,
                    "correo": correo if os.environ.get("RESEND_API_KEY") else "", "total": total})


# ─────────────────────────────────────────────
#  SEGUIMIENTO DEL PEDIDO (lo que ve el cliente)
#  El enlace privado lleva un código largo (token) que solo conoce el cliente.
#  Preparando = Pendiente · Entregado = Resuelto · Cancelado = Rechazado
# ─────────────────────────────────────────────
ID_EXPRESS = 118
ESTADO_CLIENTE = {"Pendiente": "Preparando", "Resuelto": "Entregado", "Rechazado": "Cancelado"}


# Punto donde arranca el mapa de la tienda cuando no logra la ubicación del celular
# (centro de San Ramón). Un pedido con el pin ahí es alguien que confirmó sin mover el mapa.
MAPA_INICIO = (10.0874, -84.4703)


def _en_centro_por_defecto(lat, lng):
    return math.hypot((lat - MAPA_INICIO[0]) * 111000, (lng - MAPA_INICIO[1]) * 109500) < 60


def _coordenadas(data):
    """(lat, lng) si el cliente marcó su casa en el mapa y el punto está en Costa Rica; si no, (None, None)."""
    try:
        lat, lng = float(data.get("lat")), float(data.get("lng"))
    except (TypeError, ValueError):
        return None, None
    if 5.0 <= lat <= 11.5 and -86.5 <= lng <= -82.4:
        return round(lat, 6), round(lng, 6)
    return None, None


def _base_tienda():
    """Dirección de la tienda desde donde llegó el pedido (para los enlaces del correo)."""
    base = request.url_root.rstrip("/")
    if base.startswith("http://") and "localhost" not in base and "127.0.0.1" not in base:
        base = "https://" + base[len("http://"):]
    return base


def _agrupar_items(items):
    """{producto_id: cantidad} sumando repetidos; ignora cantidades <= 0."""
    out = {}
    for i in items:
        pid = int(i["producto_id"])
        cant = float(i["cantidad"])
        if cant > 0:
            out[pid] = out.get(pid, 0.0) + cant
    return out


def _precios_disponibles(cur, ids):
    """{id: precio} si TODOS están visibles en la web; None si alguno no lo está."""
    if not ids:
        return {}
    cur.execute("SELECT id, precio FROM productos WHERE id = ANY(%s) AND visible_web = TRUE", (ids,))
    precios = {r[0]: float(r[1]) for r in cur.fetchall()}
    return precios if set(ids).issubset(precios.keys()) else None


def _aplicar_condiciones(precios, especiales):
    """Pone en `precios` el precio de la lista y devuelve {producto_id: % de descuento}."""
    descs = {}
    for pid, (precio, pct) in especiales.items():
        if pid in precios:
            precios[pid] = precio
            if pct:
                descs[pid] = pct
    return descs


def _insertar_linea(cur, pedido_id, pid, cant, precio, pct=None):
    """Línea nueva del pedido; el % de la lista de precios va como descuento de la línea."""
    cur.execute("""INSERT INTO pedidos_detalle (pedido_id, producto_id, cantidad, precio_unitario,
                                                descuento_tipo, descuento_valor)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (pedido_id, pid, cant, precio, "porcentaje" if pct else "monto", pct or 0))


def _leer_lineas(cur, pedido_id):
    cur.execute("""SELECT producto_id, cantidad, precio_unitario,
                          COALESCE(descuento_tipo, 'monto'), COALESCE(descuento_valor, 0)
                   FROM pedidos_detalle WHERE pedido_id = %s""", (pedido_id,))
    return {r[0]: (float(r[1]), float(r[2]), r[3], float(r[4])) for r in cur.fetchall()}


PREFIJO_FERIA = "🧺 Recoger en la Feria San Ramón"
PUNTO_MAPA = "Punto marcado en el mapa"
SIN_PUNTO = "Ubicación pendiente: pedirla por WhatsApp"


def _cambiar_prefijo(notas, prefijo):
    """Cambia la primera parte de las notas ("📍 dirección" o "🧺 feria") y deja el resto."""
    texto = (notas or "").strip()
    if texto.startswith("📍") or texto.startswith("🧺"):
        corte = len(texto)
        for sep in (" — ", " ➕ "):
            i = texto.find(sep)
            if i != -1:
                corte = min(corte, i)
        texto = texto[corte:]
    else:
        texto = (" — " + texto) if texto else ""
    return prefijo + texto


def _asegurar_express(cur, pedido_id):
    """El envío (Express) va siempre una vez, al precio actual de la base.
    Si el pedido es para recoger en la feria, no lleva envío (se quita si estaba)."""
    cur.execute("SELECT COALESCE(entrega, 'domicilio') FROM pedidos WHERE id = %s", (pedido_id,))
    fila = cur.fetchone()
    if fila and fila[0] == "feria":
        cur.execute("DELETE FROM pedidos_detalle WHERE pedido_id = %s AND producto_id = %s", (pedido_id, ID_EXPRESS))
        return
    cur.execute("SELECT precio FROM productos WHERE id = %s", (ID_EXPRESS,))
    fila = cur.fetchone()
    if not fila:
        return
    cur.execute("SELECT 1 FROM pedidos_detalle WHERE pedido_id = %s AND producto_id = %s", (pedido_id, ID_EXPRESS))
    if not cur.fetchone():
        cur.execute("""INSERT INTO pedidos_detalle (pedido_id, producto_id, cantidad, precio_unitario)
                       VALUES (%s, %s, 1, %s)""", (pedido_id, ID_EXPRESS, float(fila[0])))


def _desc(subtotal, tipo, valor):
    valor = float(valor or 0)
    if valor <= 0 or subtotal <= 0:
        return 0.0
    if tipo == 'porcentaje':
        return float(round(subtotal * min(valor, 100.0) / 100.0))
    return float(round(min(valor, subtotal)))


def _recalcular_total_pedido(cur, pedido_id):
    """Igual que el Admin: suma de líneas (con su descuento) menos el descuento general."""
    subtotal = 0.0
    for cant, precio, tipo, valor in _leer_lineas(cur, pedido_id).values():
        base = float(round(cant * precio))
        subtotal += float(round(base - _desc(base, tipo, valor)))
    cur.execute("SELECT COALESCE(descuento_tipo, 'monto'), COALESCE(descuento_valor, 0) FROM pedidos WHERE id = %s", (pedido_id,))
    tipo, valor = cur.fetchone()
    total = float(round(subtotal - _desc(subtotal, tipo, valor)))
    cur.execute("UPDATE pedidos SET total_estimado = %s WHERE id = %s", (total, pedido_id))
    return total


@web_bp.route("/pedido/<token>")
def pagina_pedido(token):
    return render_template("tienda/web_pedido.html", token=token)


@web_bp.route("/pedido/<token>/comprobante.png")
def comprobante_png(token):
    """Imagen del comprobante (va arriba del WhatsApp "va en camino"). El código largo del
    enlace es la llave: solo quien lo tiene la ve. Si no se puede dibujar, sale el logo,
    para que WhatsApp siempre reciba una imagen."""
    from modulos.comprobante_img import png_de_pedido
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pedidos WHERE token = %s", (token,))
        if not cur.fetchone():
            abort(404)
        datos = png_de_pedido(cur, token)
    if not datos:
        return send_from_directory(os.path.join(current_app.static_folder, "img"), "ecoltura-logo.png")
    resp = make_response(datos)
    resp.headers["Content-Type"] = "image/png"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@web_bp.route("/api/pedido/<token>")
def api_pedido_estado(token):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT p.id, p.estado, p.nombre_contacto, p.total_estimado, p.creado, v.metodo_pago,
                   COALESCE(p.entrega, 'domicilio'), p.lat, p.lng, COALESCE(p.seguimiento, 'Preparando'),
                   p.en_ruta_en, p.eta
            FROM pedidos p LEFT JOIN ventas v ON v.id = p.venta_id
            WHERE p.token = %s
        """, (token,))
        fila = cur.fetchone()
        if not fila:
            return jsonify({"ok": False, "error": "No encontramos este pedido."}), 404
        pid, estado, nombre, total, creado, metodo, entrega, lat, lng, seguimiento, en_ruta_en, eta = fila
        # En camino: el repartidor inició hoy la entrega hacia esta casa
        from modulos.reparto import llega_texto, _ahora
        ahora = _ahora()
        en_ruta = (estado == "Pendiente" and entrega == "domicilio" and seguimiento in ("Alistado", "Listo")
                   and en_ruta_en is not None and en_ruta_en.date() == ahora.date())
        casi = bool(en_ruta and eta and ahora >= eta - timedelta(minutes=3))
        cur.execute("""
            SELECT d.producto_id, pr.nombre, pr.unidad, d.cantidad, d.precio_unitario,
                   COALESCE(d.descuento_tipo, 'monto'), COALESCE(d.descuento_valor, 0)
            FROM pedidos_detalle d JOIN productos pr ON pr.id = d.producto_id
            WHERE d.pedido_id = %s ORDER BY (d.producto_id = %s), pr.nombre
        """, (pid, ID_EXPRESS))
        items, suma = [], 0.0
        for prod, nom, uni, cant, precio, tipo, valor in cur.fetchall():
            base = float(round(float(cant) * float(precio)))
            neto = float(round(base - _desc(base, tipo, valor)))
            suma += neto
            items.append({"producto_id": prod, "nombre": nom, "unidad": uni, "cantidad": float(cant),
                          "subtotal": neto, "envio": prod == ID_EXPRESS,
                          # % de descuento de la línea (lista de precios del cliente), para mostrarlo
                          "desc": float(valor) if tipo == "porcentaje" and float(valor or 0) > 0 else 0})
    total = float(total or 0)
    return jsonify({
        "ok": True,
        "numero": pid,
        "estado": ESTADO_CLIENTE.get(estado, "Preparando"),
        # Alistado = ya se pasó a Reparto (va en camino, o listo para recoger en la feria)
        "alistado": estado == "Pendiente" and seguimiento in ("Alistado", "Listo"),
        "en_ruta": en_ruta,
        "llega": llega_texto(eta) if en_ruta else "",
        "casi": casi,
        "editable": estado == "Pendiente" and not _es_viernes(),
        "viernes": estado == "Pendiente" and _es_viernes(),
        "pagado": bool(metodo) and metodo != "Por cobrar",
        "entrega": entrega,
        # Punto donde se entregó (solo pedidos ya entregados a domicilio). Solo lo ve quien
        # tiene el enlace privado; la tienda lo guarda para ofrecer "la dirección de mi última entrega".
        "entregado_en": ({"lat": float(lat), "lng": float(lng)}
                         if estado == "Resuelto" and entrega == "domicilio" and lat is not None else None),
        "nombre": nombre,
        "total": total,
        "descuento": max(0.0, suma - total),
        "items": items,
    })


@web_bp.route("/api/pedido/activo", methods=["POST"])
def api_pedido_activo():
    """Recupera el pedido en preparación cuando el celular no lo tiene guardado
    (lo hizo en otro navegador, en Safari y no en la app instalada, o lo registró el Admin).
    La prueba de identidad es la suscripción de notificaciones de ESTE celular: su
    dirección (endpoint) es larga y secreta, solo la conocen el navegador y el servidor.
    Por eso no se busca solo por número de celular: cualquiera podría escribir uno ajeno."""
    data = request.get_json(silent=True) or {}
    endpoint = (data.get("endpoint") or "").strip()
    if not endpoint:
        return jsonify({"ok": False})
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT cliente_id, celular FROM push_subscriptions
                       WHERE endpoint = %s AND tipo = 'cliente' AND COALESCE(activo, TRUE)""", (endpoint,))
        fila = cur.fetchone()
        if not fila:
            return jsonify({"ok": False})
        cliente_id, cel = fila[0], normalizar_celular(fila[1])
        cur.execute(f"""SELECT id, token FROM pedidos
                        WHERE estado = 'Pendiente'
                          AND (cliente_id = %s OR (%s <> '' AND {SQL_CEL_LIMPIO} = %s))
                        ORDER BY id DESC LIMIT 1""", (cliente_id, cel, cel))
        pedido = cur.fetchone()
    if not pedido:
        return jsonify({"ok": False})
    return jsonify({"ok": True, "numero": pedido[0], "token": pedido[1]})


@web_bp.route("/api/pedido/<token>/editar", methods=["POST"])
def api_pedido_editar(token):
    """Reemplaza las líneas del pedido por las que manda el cliente (mientras siga Preparando)."""
    if _demasiados("editar"):
        return jsonify({"ok": False, "error": MSJ_LIMITE}), 429
    data = request.get_json(force=True)
    try:
        nuevos = _agrupar_items(data.get("items", []))
    except (ValueError, KeyError, TypeError):
        return jsonify({"ok": False, "error": "El pedido tiene datos inválidos."}), 400
    nuevos.pop(ID_EXPRESS, None)
    if not nuevos:
        return jsonify({"ok": False, "error": "El pedido no puede quedar vacío. Si ya no lo querés, podés cancelarlo."}), 400

    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, estado, nombre_contacto, cliente_id FROM pedidos WHERE token = %s FOR UPDATE", (token,))
        fila = cur.fetchone()
        if not fila:
            return jsonify({"ok": False, "error": "No encontramos este pedido."}), 404
        pedido_id, estado, nombre, cliente_pedido = fila
        if estado != "Pendiente":
            return jsonify({"ok": False, "error": "Este pedido ya no se puede modificar."}), 409
        if _es_viernes():
            return jsonify({"ok": False, "error": MSJ_VIERNES}), 409

        # Los productos que ya estaban en el pedido se pueden dejar aunque hoy no estén en la tienda
        existentes = _leer_lineas(cur, pedido_id)
        por_validar = [p for p in nuevos if p not in existentes]
        precios = _precios_disponibles(cur, por_validar)
        if precios is None:
            return jsonify({"ok": False, "error": "Uno o más productos no están disponibles."}), 400
        # Productos nuevos con precio especial: solo si quien edita es el dueño del pedido con sesión
        sesion = cliente_de_sesion(cur)
        descs = {}
        if sesion and sesion == cliente_pedido and por_validar:
            lista, especiales = precios_cliente(cur, sesion, por_validar)
            descs = _aplicar_condiciones(precios, especiales)
            if especiales:
                cur.execute("UPDATE pedidos SET lista_precios_id = %s WHERE id = %s", (lista[0], pedido_id))

        for pid in list(existentes.keys()):
            if pid != ID_EXPRESS and pid not in nuevos:
                cur.execute("DELETE FROM pedidos_detalle WHERE pedido_id = %s AND producto_id = %s", (pedido_id, pid))
        for pid, cant in nuevos.items():
            if pid in existentes:
                cur.execute("UPDATE pedidos_detalle SET cantidad = %s WHERE pedido_id = %s AND producto_id = %s",
                            (cant, pedido_id, pid))
            else:
                _insertar_linea(cur, pedido_id, pid, cant, precios[pid], descs.get(pid))
        _asegurar_express(cur, pedido_id)
        total = _recalcular_total_pedido(cur, pedido_id)
        cur.execute("UPDATE pedidos SET modificado = TRUE, modificado_en = NOW() WHERE id = %s", (pedido_id,))
        # Correo guardado del cliente de este pedido (para mandarle el pedido actualizado)
        cur.execute("SELECT c.correo FROM pedidos p JOIN clientes c ON c.id = p.cliente_id WHERE p.id = %s", (pedido_id,))
        correo = correo_valido((cur.fetchone() or [None])[0])
        conn.commit()

    try:
        notificar_admins(f"✏️ Pedido #{pedido_id} modificado", f"{nombre} cambió su pedido · ₡{total:,.0f}", f"/admin/pedidos/{pedido_id}")
    except Exception as ex:
        print(f"No se pudo avisar de la edición del pedido #{pedido_id}: {ex}")
    try:
        enviar_confirmacion_pedido(correo, token, _base_tienda(), "editado")
    except Exception as ex:
        print(f"No se pudo preparar el correo del pedido #{pedido_id}: {ex}")
    avisar_whatsapp(pedido_id, "pedido_actualizado")
    return jsonify({"ok": True, "pedido_id": pedido_id, "total": total,
                    "correo": correo if os.environ.get("RESEND_API_KEY") else ""})


@web_bp.route("/api/pedido/<token>/cancelar", methods=["POST"])
def api_pedido_cancelar(token):
    if _demasiados("editar"):
        return jsonify({"ok": False, "error": MSJ_LIMITE}), 429
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, estado, nombre_contacto FROM pedidos WHERE token = %s FOR UPDATE", (token,))
        fila = cur.fetchone()
        if not fila:
            return jsonify({"ok": False, "error": "No encontramos este pedido."}), 404
        pedido_id, estado, nombre = fila
        if estado != "Pendiente":
            return jsonify({"ok": False, "error": "Este pedido ya no se puede cancelar."}), 409
        if _es_viernes():
            return jsonify({"ok": False, "error": MSJ_VIERNES}), 409
        cur.execute("UPDATE pedidos SET estado = 'Rechazado', gestionado = NOW() WHERE id = %s", (pedido_id,))
        cur.execute("SELECT c.correo FROM pedidos p JOIN clientes c ON c.id = p.cliente_id WHERE p.id = %s", (pedido_id,))
        correo = correo_valido((cur.fetchone() or [None])[0])
        conn.commit()
    try:
        notificar_admins(f"❌ Pedido #{pedido_id} cancelado", f"{nombre} canceló su pedido", f"/admin/pedidos/{pedido_id}")
    except Exception as ex:
        print(f"No se pudo avisar de la cancelación del pedido #{pedido_id}: {ex}")
    try:
        enviar_confirmacion_pedido(correo, token, _base_tienda(), "cancelado")
    except Exception as ex:
        print(f"No se pudo preparar el correo de cancelación del pedido #{pedido_id}: {ex}")
    avisar_whatsapp(pedido_id, "pedido_cancelado")
    return jsonify({"ok": True})


# ─────────────────────────────────────────────
#  API: FECHAS DE VISITA DISPONIBLES
# ─────────────────────────────────────────────
@web_bp.route("/api/visitas/fechas")
def api_visitas_fechas():
    """
    Retorna fechas habilitadas con cupos disponibles (cupos - reservas confirmadas/pendientes).
    Solo fechas futuras.
    """
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT
                vf.id,
                vf.fecha,
                vf.cupos,
                vf.cupos - COALESCE(SUM(
                    CASE WHEN vr.estado IN ('Pendiente','Confirmada') THEN vr.personas ELSE 0 END
                ), 0) AS cupos_libres
            FROM visitas_fechas vf
            LEFT JOIN visitas_reservas vr ON vr.fecha_id = vf.id
            WHERE vf.activa = TRUE AND vf.fecha >= CURRENT_DATE
            GROUP BY vf.id, vf.fecha, vf.cupos
            HAVING vf.cupos - COALESCE(SUM(
                CASE WHEN vr.estado IN ('Pendiente','Confirmada') THEN vr.personas ELSE 0 END
            ), 0) > 0
            ORDER BY vf.fecha ASC
        """)
        rows = cur.fetchall()

    return jsonify([
        {
            "id":           r[0],
            "fecha":        r[1].strftime("%Y-%m-%d"),
            "cupos_libres": int(r[3]),
        }
        for r in rows
    ])


# ─────────────────────────────────────────────
#  API: CREAR RESERVA DE VISITA
# ─────────────────────────────────────────────
@web_bp.route("/api/visitas/reservar", methods=["POST"])
def api_visitas_reservar():
    """
    Body JSON:
    {
        "fecha_id": 3,
        "nombre":   "Ana López",
        "celular":  "88887777",
        "personas": 4
    }
    """
    if _demasiados("visita"):
        return jsonify({"ok": False, "error": MSJ_LIMITE}), 429
    data = request.get_json(force=True)

    fecha_id = data.get("fecha_id")
    nombre   = (data.get("nombre")  or "").strip()
    celular  = normalizar_celular(data.get("celular"))
    personas = int(data.get("personas", 1))

    if not all([fecha_id, nombre, celular]):
        return jsonify({"ok": False, "error": "Datos incompletos."}), 400

    with obtener_conexion() as conn:
        cur = conn.cursor()

        # Verificar cupos disponibles
        cur.execute("""
            SELECT
                vf.cupos - COALESCE(SUM(
                    CASE WHEN vr.estado IN ('Pendiente','Confirmada') THEN vr.personas ELSE 0 END
                ), 0) AS libres
            FROM visitas_fechas vf
            LEFT JOIN visitas_reservas vr ON vr.fecha_id = vf.id
            WHERE vf.id = %s AND vf.activa = TRUE
            GROUP BY vf.cupos
        """, (fecha_id,))
        row = cur.fetchone()

        if not row or int(row[0]) < personas:
            return jsonify({"ok": False, "error": "No hay suficientes cupos para esa fecha."}), 400

        cur.execute("""
            INSERT INTO visitas_reservas (fecha_id, nombre, celular, personas, estado, creado)
            VALUES (%s, %s, %s, %s, 'Pendiente', NOW())
            RETURNING id
        """, (fecha_id, nombre, celular, personas))
        reserva_id = cur.fetchone()[0]
        conn.commit()

    return jsonify({"ok": True, "reserva_id": reserva_id})
