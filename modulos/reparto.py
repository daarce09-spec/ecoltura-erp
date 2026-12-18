# -*- coding: utf-8 -*-
"""
Reparto: la pantalla del repartidor.

Flujo del pedido:  Preparando  →  Alistado  →  Entregado
  · La oficina marca "Alistado" en el kanban cuando el pedido está listo para salir.
  · El repartidor ve solo los Alistados, en el orden de la ruta, y marca:
      Entregado + cómo pagó (Efectivo / SINPE / No pagó)  → pasa a Entregados en el kanban
      No se pudo entregar + motivo                        → sigue Alistado, con aviso rojo
  · SINPE marcado por el repartidor queda "por confirmar" hasta que la oficina vea el dinero.
  · Cierre: resumen del dinero por rango de fecha y hora.

Orden de la ruta: sale de la finca y busca el recorrido más corto usando las
coordenadas que el cliente marcó en el mapa.
  · Con la variable ORS_API_KEY (OpenRouteService, gratis) se usa el TIEMPO REAL
    manejando por carretera entre cada par de puntos. Sin la llave, o si el servicio
    no responde, se usa la distancia en línea recta como antes.
  · El repartidor puede reordenar a mano (⬆ ⬇); ese orden se respeta hasta que toque
    "Recalcular ruta".
  · Hasta 11 paradas: ruta óptima exacta (programación dinámica, Held-Karp).
  · Más paradas: vecino más cercano + mejora 2-opt (casi óptima).
Los pedidos sin ubicación van después, y los que ya fallaron hoy van al final.
"""
import json
import math
import os
import time
import urllib.request
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from db.conexion import obtener_conexion
from modulos.pedidos import convertir_en_venta, avisar_entrega, METODOS_PAGO

reparto_bp = Blueprint("reparto_bp", __name__)

# Punto de salida del repartidor (la finca). Se puede cambiar con la variable REPARTO_SALIDA="lat,lng".
FINCA = (10.087484, -84.476671)
try:
    _lat, _lng = (float(x) for x in os.environ.get("REPARTO_SALIDA", "").split(","))
    FINCA = (_lat, _lng)
except ValueError:
    pass

MOTIVOS = ["No estaba nadie", "No contestó", "Dirección incorrecta", "Pidió otro día"]


def _asegurar_columnas():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            # Cómo pagó en la entrega (efectivo / sinpe / no): es lo que el repartidor rinde en el cierre,
            # aunque después la oficina cambie el estado de la venta.
            cur.execute("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS pago_reparto VARCHAR(12)")
            # Orden puesto a mano por el repartidor (NULL = el que calcula el sistema)
            cur.execute("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS orden_reparto INTEGER")
            # Entrega iniciada: cuándo se le avisó al cliente, hora estimada y lo que se le dijo
            cur.execute("""ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS en_ruta_en TIMESTAMP,
                                              ADD COLUMN IF NOT EXISTS eta TIMESTAMP,
                                              ADD COLUMN IF NOT EXISTS eta_aviso VARCHAR(60)""")
            # Limpieza: la versión de prueba con "Iniciar ruta" (todas a la vez) dejaba "entre X y Y".
            # Esas entregas vuelven a quedar sin iniciar; ahora se inicia cada una por separado.
            cur.execute("""UPDATE pedidos SET en_ruta_en = NULL, eta = NULL, eta_aviso = NULL
                           WHERE estado = 'Pendiente' AND eta_aviso LIKE 'entre %%'""")
            conn.commit()
    except Exception as ex:
        print("No se pudieron asegurar las columnas de reparto:", ex)

_asegurar_columnas()


# ─────────────────────────────────────────────
#  ORDEN DE LA RUTA
# ─────────────────────────────────────────────
def _km(a, b):
    """Distancia en km entre dos puntos (lat, lng) sobre la Tierra (fórmula de Haversine)."""
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


# ── Tiempos por carretera (OpenRouteService) ──
ORS_KEY = os.environ.get("ORS_API_KEY", "").strip()
# Dirección nueva del servicio (la vieja api.openrouteservice.org fue retirada en 2026).
# Se puede cambiar con la variable ORS_URL si el proveedor la mueve otra vez.
ORS_URLS = [u for u in [os.environ.get("ORS_URL", "").strip(),
            "https://api.heigit.org/openrouteservice/v2/matrix/driving-car",
            "https://api.openrouteservice.org/v2/matrix/driving-car"] if u]
_matrices = {}                 # puntos -> (hora, minutos[][], km[][])  (se guarda 6 h)


def _clave(todos):
    return tuple((round(a, 5), round(b, 5)) for a, b in todos)


# ── Tiempos con TRÁFICO (Google Route Matrix) ────────────────────
# Se guarda cada par de puntos por 30 min: al entregar un pedido la ruta se recalcula
# desde esa casa y casi todo ya está guardado, así se gasta poco (plan gratis de Google).
GOOGLE_MATRIZ_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
_pares = {}                    # ((lat,lng),(lat,lng)) -> (hora, minutos, km)
_PAR_VIGENCIA = 10 * 60   # tráfico guardado: vence en 10 min


def _wp(p):
    return {"waypoint": {"location": {"latLng": {"latitude": p[0], "longitude": p[1]}}}}


def _pedir_google(origenes, destinos):
    """Pide a Google los pares origen→destino (con tráfico) y los guarda. True si funcionó."""
    cuerpo = json.dumps({"origins": [_wp(o) for o in origenes], "destinations": [_wp(d) for d in destinos],
                         "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE"}).encode()
    req = urllib.request.Request(GOOGLE_MATRIZ_URL, data=cuerpo, method="POST", headers={
        "X-Goog-Api-Key": GOOGLE_KEY, "Content-Type": "application/json",
        "X-Goog-FieldMask": "originIndex,destinationIndex,duration,distanceMeters,condition"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            datos = json.load(r)
    except Exception as ex:
        print("Google (ruta con tráfico) no disponible:", ex)
        return False
    ahora = time.time()
    for el in datos if isinstance(datos, list) else []:
        o, d = origenes[el.get("originIndex", 0)], destinos[el.get("destinationIndex", 0)]
        if el.get("condition") == "ROUTE_EXISTS" and el.get("duration"):
            minutos = float(str(el["duration"]).rstrip("s")) / 60
            km = float(el.get("distanceMeters") or 0) / 1000
        else:                                   # sin calle: línea recta x1,5 a 35 km/h
            km = _km(o, d) * 1.5
            minutos = km / 35 * 60
        _pares[(o, d)] = (ahora, minutos, km)
    return True


def _matriz_google(todos, permitir_api=True):
    """(minutos[][], km[][]) con el tráfico de ahora, o None."""
    if not GOOGLE_KEY or len(todos) < 2:
        return None
    pts = [(round(a, 5), round(b, 5)) for a, b in todos]
    ahora = time.time()
    if len(_pares) > 5000:
        _pares.clear()

    def vigente(o, d):
        v = _pares.get((o, d))
        return v and ahora - v[0] < _PAR_VIGENCIA

    faltan = [o for o in dict.fromkeys(pts) if any(o != d and not vigente(o, d) for d in pts)]
    if faltan:
        if not permitir_api:
            return None
        destinos = list(dict.fromkeys(pts))
        por_vez = max(1, 600 // len(destinos))          # Google: hasta 625 pares por consulta
        for i in range(0, len(faltan), por_vez):
            if not _pedir_google(faltan[i:i + por_vez], destinos):
                return None
    n = len(pts)
    minutos = [[0.0] * n for _ in range(n)]
    kms = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if pts[i] != pts[j]:
                _, minutos[i][j], kms[i][j] = _pares[(pts[i], pts[j])]
    return minutos, kms


def _matriz_carretera(todos, permitir_api=True):
    """(minutos[][], km[][]) manejando entre cada par de puntos, o None si no se puede.
    Primero Google con tráfico; si no hay llave o falla, OpenRouteService (sin tráfico).
    Se guarda en memoria: mientras no cambien las paradas no se vuelve a pedir."""
    m = _matriz_google(todos, permitir_api)
    if m:
        return m
    if not ORS_KEY or len(todos) < 2:
        return None
    clave = _clave(todos)
    guardada = _matrices.get(clave)
    if guardada and time.time() - guardada[0] < 6 * 3600:
        return guardada[1], guardada[2]
    if not permitir_api:
        return None
    cuerpo = json.dumps({"locations": [[lng, lat] for lat, lng in todos],
                         "metrics": ["duration", "distance"], "units": "km"}).encode()
    datos, ultimo_error = None, None
    for url in ORS_URLS:                      # la nueva primero; la vieja solo de respaldo
        try:
            req = urllib.request.Request(url, data=cuerpo, headers={
                "Authorization": ORS_KEY, "Content-Type": "application/json", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=8) as r:
                datos = json.load(r)
            break
        except Exception as ex:
            ultimo_error = ex
    if not datos:
        print("Ruta por carretera no disponible, se usa línea recta:", ultimo_error)
        return None
    try:
        seg, km = datos["durations"], datos["distances"]
        n = len(todos)
        minutos = [[0.0] * n for _ in range(n)]
        kms = [[0.0] * n for _ in range(n)]
        for i in range(n):
            for j in range(n):
                if seg[i][j] is None or km[i][j] is None:
                    # Punto lejos de una calle: se estima con la línea recta (x1,5, a 35 km/h)
                    recta = _km(todos[i], todos[j]) * 1.5
                    kms[i][j], minutos[i][j] = recta, recta / 35 * 60
                else:
                    kms[i][j], minutos[i][j] = float(km[i][j]), float(seg[i][j]) / 60
        if len(_matrices) > 30:
            _matrices.clear()
        _matrices[clave] = (time.time(), minutos, kms)
        return minutos, kms
    except Exception as ex:
        print("Ruta por carretera no disponible, se usa línea recta:", ex)
        return None


def _orden_exacto(dist):
    """Held-Karp para un camino abierto que sale del punto 0. dist es una matriz (n+1)x(n+1)."""
    n = len(dist) - 1
    INF = float("inf")
    # costo[mascara][j] = menor distancia saliendo de 0, visitando 'mascara' y terminando en j
    costo = [[INF] * n for _ in range(1 << n)]
    previo = [[-1] * n for _ in range(1 << n)]
    for j in range(n):
        costo[1 << j][j] = dist[0][j + 1]
    for mascara in range(1 << n):
        for j in range(n):
            c = costo[mascara][j]
            if c == INF or not (mascara >> j) & 1:
                continue
            for k in range(n):
                if (mascara >> k) & 1:
                    continue
                nueva = mascara | (1 << k)
                d = c + dist[j + 1][k + 1]
                if d < costo[nueva][k]:
                    costo[nueva][k] = d
                    previo[nueva][k] = j
    completa = (1 << n) - 1
    fin = min(range(n), key=lambda j: costo[completa][j])
    orden, mascara = [], completa
    while fin != -1:
        orden.append(fin)
        mascara, fin = mascara ^ (1 << fin), previo[mascara][fin]
    return orden[::-1]


def _orden_aproximado(dist):
    """Vecino más cercano y luego 2-opt (deshace cruces mientras mejore)."""
    n = len(dist) - 1
    pendientes, actual, orden = set(range(n)), -1, []
    while pendientes:
        sig = min(pendientes, key=lambda k: dist[actual + 1][k + 1])
        orden.append(sig); pendientes.remove(sig); actual = sig

    def largo(o):
        return dist[0][o[0] + 1] + sum(dist[o[i] + 1][o[i + 1] + 1] for i in range(len(o) - 1))

    mejor, mejoro = largo(orden), True
    while mejoro:
        mejoro = False
        for i in range(len(orden) - 1):
            for k in range(i + 1, len(orden)):
                prueba = orden[:i] + orden[i:k + 1][::-1] + orden[k + 1:]
                lp = largo(prueba)
                if lp + 1e-9 < mejor:
                    orden, mejor, mejoro = prueba, lp, True
    return orden


def _medidas(puntos, salida=FINCA, permitir_api=True):
    """Matrices para ordenar: (costo[][], km[][], minutos[][] o None, por_carretera)."""
    todos = [salida] + list(puntos)
    m = _matriz_carretera(todos, permitir_api)
    # ¿Los tiempos salieron de Google (con tráfico)? Solo si ya están todos guardados
    _medidas.con_trafico = len(todos) >= 2 and _matriz_google(todos, permitir_api=False) is not None
    if m:
        minutos, kms = m
        return minutos, kms, minutos, True
    kms = [[_km(a, b) for b in todos] for a in todos]
    return kms, kms, None, False


def _recorrido(orden, matriz):
    """Suma de la matriz siguiendo el orden (sale del punto 0 = la finca)."""
    if not orden:
        return 0.0
    return matriz[0][orden[0] + 1] + sum(matriz[orden[i] + 1][orden[i + 1] + 1] for i in range(len(orden) - 1))


def ordenar_ruta(puntos, salida=FINCA, permitir_api=True):
    """Recibe [(lat, lng), ...] y devuelve (orden de índices, km, minutos o None, por_carretera).
    Por carretera se minimiza el TIEMPO manejando; sin la llave, la distancia en línea recta."""
    if not puntos:
        return [], 0.0, None, False
    costo, kms, minutos, carretera = _medidas(puntos, salida, permitir_api)
    orden = _orden_exacto(costo) if len(puntos) <= 11 else _orden_aproximado(costo)
    return orden, _recorrido(orden, kms), (_recorrido(orden, minutos) if minutos else None), carretera


# ─────────────────────────────────────────────
#  PANTALLA DEL REPARTIDOR
# ─────────────────────────────────────────────
def _ultimos_8(celular):
    return "".join(ch for ch in str(celular or "") if ch.isdigit())[-8:]


def _direccion(notas, dir_cliente):
    """Separa la dirección de las notas del cliente.
    Formato guardado: "📍 dirección — nota" y, si el cliente agregó productos
    después, " ➕ otra nota" al final. Devuelve (dirección, [notas])."""
    texto = (notas or "").strip()
    direccion = (dir_cliente or "").strip()
    if texto.startswith("📍"):
        texto = texto[1:].strip()
        corte = len(texto)
        for sep in (" — ", " ➕ "):
            i = texto.find(sep)
            if i != -1:
                corte = min(corte, i)
        direccion, texto = texto[:corte].strip(), texto[corte:].strip()
        if texto.startswith("—"):
            texto = texto[1:].strip()
    lista = [n.strip() for n in texto.replace("➕", "\n").split("\n") if n.strip()]
    return direccion, lista


def armar_ruta(cur, permitir_api=True, info=None):
    """Pedidos alistados en el orden de la ruta. Devuelve (ruta, km). La usan la
    pantalla de Reparto y el Inicio del Admin. Si se pasa `info` (dict), se llena con
    minutos, si es por carretera y si el orden es manual."""
    cur.execute("""
        SELECT p.id, COALESCE(c.nombre, p.nombre_contacto), p.celular, p.total_estimado,
               p.notas, c.direccion, p.lat, p.lng, p.entrega_fallida, p.creado, p.orden_reparto,
               p.eta, p.en_ruta_en, p.token
        FROM pedidos p LEFT JOIN clientes c ON c.id = p.cliente_id
        WHERE p.estado = 'Pendiente' AND p.seguimiento IN ('Alistado', 'Listo')
          AND COALESCE(p.entrega, 'domicilio') <> 'feria'
        ORDER BY p.creado
    """)
    filas = cur.fetchall()
    ids = [f[0] for f in filas]
    productos = {}
    huevos = {}
    if ids:
        cur.execute("""
            SELECT d.pedido_id, pr.nombre, pr.unidad, d.cantidad
            FROM pedidos_detalle d JOIN productos pr ON pr.id = d.producto_id
            WHERE d.pedido_id = ANY(%s) AND d.producto_id <> 118
            ORDER BY pr.nombre
        """, (ids,))
        for pid, nom, uni, cant in cur.fetchall():
            linea = _cantidad(cant, uni) + " · " + nom
            productos.setdefault(pid, []).append(linea)
            if "huevo" in (nom or "").lower():          # cualquier tipo de huevos
                huevos.setdefault(pid, []).append(linea)

    entregas = []
    for pid, nombre, cel, total, notas, dir_cli, lat, lng, fallida, creado, orden_manual, eta, en_ruta, token in filas:
        direccion, nota = _direccion(notas, dir_cli)
        entregas.append({
            "id": pid, "nombre": nombre or "", "cel8": _ultimos_8(cel), "total": float(total or 0),
            "direccion": direccion, "nota": nota, "fallida": (fallida or "").strip(),
            "lat": float(lat) if lat is not None else None, "lng": float(lng) if lng is not None else None,
            "productos": productos.get(pid, []),
            "huevos": huevos.get(pid, []),
            "orden_manual": orden_manual,
            "eta": eta, "en_ruta": en_ruta, "token": token,
        })

    # Orden: en camino → con ubicación (ruta optimizada) → sin ubicación → los que ya fallaron
    hoy = _ahora().date()
    activas = [e for e in entregas if not e["fallida"]]
    camino = sorted([e for e in activas if e["en_ruta"] and e["en_ruta"].date() == hoy],
                    key=lambda e: e["en_ruta"])
    con_ubic = [e for e in activas if e["lat"] is not None and e not in camino]
    sin_ubic = [e for e in activas if e["lat"] is None and e not in camino]
    fallidas = [e for e in entregas if e["fallida"]]
    # La ruta se calcula desde donde está el repartidor: la casa a la que va ahora,
    # o la última que entregó hoy; si no ha salido, desde la finca.
    salida = next(((e["lat"], e["lng"]) for e in reversed(camino) if e["lat"] is not None), None)
    if salida is None:
        cur.execute("""SELECT lat, lng FROM pedidos
                       WHERE estado = 'Resuelto' AND pago_reparto IS NOT NULL AND lat IS NOT NULL
                         AND gestionado::date = %s
                       ORDER BY gestionado DESC LIMIT 1""", (hoy,))
        ult = cur.fetchone()
        salida = (float(ult[0]), float(ult[1])) if ult else FINCA
    puntos = [(e["lat"], e["lng"]) for e in con_ubic]
    orden, km, minutos, carretera = ordenar_ruta(puntos, salida=salida, permitir_api=permitir_api)
    automatica = [con_ubic[i] for i in orden] + sin_ubic
    # Orden manual del repartidor: primero los que acomodó (en su orden), después los
    # nuevos que llegaron, en el orden calculado. Los fallidos siempre al final.
    manual = any(e["orden_manual"] is not None for e in automatica)
    if manual:
        pos = {id(e): i for i, e in enumerate(automatica)}
        automatica.sort(key=lambda e: (e["orden_manual"] is None, e["orden_manual"] or 0, pos[id(e)]))
        # km y minutos del recorrido tal como quedó
        idx = {id(e): i for i, e in enumerate(con_ubic)}
        seguido = [idx[id(e)] for e in automatica if id(e) in idx]
        _, kms, mins, _ = _medidas(puntos, salida, permitir_api=False) if puntos else (None, None, None, False)
        if puntos:
            km = _recorrido(seguido, kms)
            minutos = _recorrido(seguido, mins) if mins else None
    ruta = camino + automatica + fallidas
    if info is not None:
        info.update({"minutos": minutos, "carretera": carretera, "manual": manual,
                     "trafico": bool(puntos) and getattr(_medidas, "con_trafico", False),
                     "desde_finca": salida == FINCA})
    return ruta, km


@reparto_bp.route("/reparto")
def reparto():
    info = {}
    with obtener_conexion() as conn:
        cur = conn.cursor()
        ruta, km = armar_ruta(cur, info=info)
        # Clientes que ya recibieron el WhatsApp "va en camino" (no se les vuelve a mandar)
        avisados = set()
        if ruta:
            cur.execute("""SELECT DISTINCT pedido_id FROM whatsapp_mensajes
                           WHERE pedido_id = ANY(%s) AND plantilla IN ('pedido_en_ruta', 'pedido_en_camino')
                             AND wamid IS NOT NULL AND recibido::date = %s""",
                        ([e["id"] for e in ruta], _ahora().date()))
            avisados = {f[0] for f in cur.fetchall()}
        # Lo que ya se entregó hoy (para el avance "3 de 5" y la lista plegada de abajo)
        cur.execute("""SELECT COALESCE(c.nombre, p.nombre_contacto), p.total_estimado, p.pago_reparto
                       FROM pedidos p LEFT JOIN clientes c ON c.id = p.cliente_id
                       WHERE p.estado = 'Resuelto' AND p.pago_reparto IS NOT NULL AND p.gestionado::date = %s
                       ORDER BY p.gestionado""", (_ahora().date(),))
        pagos = {"efectivo": "Efectivo", "sinpe": "SINPE", "no": "Por cobrar"}
        entregados = [{"nombre": n or "", "total": float(t or 0), "pago": pagos.get(pg, pg)}
                      for n, t, pg in cur.fetchall()]
    hoy = _ahora().date()
    for e in ruta:
        # Entrega iniciada hoy: "En camino · llega aprox. 3:40 p. m."
        e["en_camino"] = bool(e["en_ruta"] and e["en_ruta"].date() == hoy)
        e["avisado"] = e["id"] in avisados
        e["llega"] = llega_texto(e["eta"]).replace("a las ", "") if e["en_camino"] and e["eta"] else ""
    return render_template("reparto.html", ruta=ruta, km=km, motivos=MOTIVOS,
                           minutos=info.get("minutos"), carretera=info.get("carretera"),
                           manual=info.get("manual"), trafico=info.get("trafico"),
                           total=sum(e["total"] for e in ruta), entregados=entregados)


@reparto_bp.route("/reparto/<int:id>/mover", methods=["POST"])
def mover(id):
    """Sube o baja una parada. Guarda el orden completo que ve el repartidor."""
    direccion = request.form.get("dir")
    with obtener_conexion() as conn:
        cur = conn.cursor()
        ruta, _ = armar_ruta(cur)
        ids = [e["id"] for e in ruta if not e["fallida"]]
        if id in ids:
            i = ids.index(id)
            j = i - 1 if direccion == "arriba" else i + 1
            if 0 <= j < len(ids):
                ids[i], ids[j] = ids[j], ids[i]
                for pos, pid in enumerate(ids, start=1):
                    cur.execute("UPDATE pedidos SET orden_reparto = %s WHERE id = %s", (pos, pid))
                conn.commit()
    return redirect(url_for("reparto_bp.reparto"))


@reparto_bp.route("/reparto/ordenar", methods=["POST"])
def ordenar():
    """Guarda el orden de la ruta tal como lo dejó el repartidor al arrastrar las tarjetas."""
    datos = request.get_json(silent=True) or {}
    try:
        nuevos = [int(x) for x in datos.get("ids", [])]
    except (TypeError, ValueError):
        return jsonify({"ok": False}), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        ruta, _ = armar_ruta(cur, permitir_api=False)
        actuales = [e["id"] for e in ruta if not e["fallida"]]
        # Solo se acepta si trae exactamente las mismas paradas (pudo cambiar mientras tanto)
        if sorted(nuevos) != sorted(actuales):
            return jsonify({"ok": False, "recargar": True}), 409
        for pos, pid in enumerate(nuevos, start=1):
            cur.execute("UPDATE pedidos SET orden_reparto = %s WHERE id = %s", (pos, pid))
        conn.commit()
    return jsonify({"ok": True})


@reparto_bp.route("/reparto/recalcular", methods=["POST"])
def recalcular():
    """Vuelve al orden que calcula el sistema (borra el orden manual)."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE pedidos SET orden_reparto = NULL WHERE orden_reparto IS NOT NULL")
        conn.commit()
    flash("Ruta recalculada.", "success")
    return redirect(url_for("reparto_bp.reparto"))


def _cantidad(cant, unidad):
    cant = float(cant)
    u = (unidad or "").strip().lower()
    if u in ("gramo", "gramos", "g"):
        return f"{cant / 1000:g} kg".replace(".", ",") if cant >= 1000 else f"{cant:g} g"
    return f"{cant:g} {u}".strip().replace(".", ",")


@reparto_bp.route("/reparto/<int:id>/entregar", methods=["POST"])
def entregar(id):
    _pares.clear()   # al entregar, la ruta que falta se recalcula con el tráfico de ESTE momento
    pago = request.form.get("pago")
    if pago not in ("efectivo", "sinpe", "no"):
        flash("Elegí cómo pagó el cliente.", "danger")
        return redirect(url_for("reparto_bp.reparto"))
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT celular, COALESCE(nombre_contacto, '') FROM pedidos WHERE id = %s", (id,))
        fila = cur.fetchone()
        venta_id, error = convertir_en_venta(cur, id, METODOS_PAGO[pago],
                                             sinpe_pendiente=(pago == "sinpe"), por_reparto=True)
        if error:
            flash(error, "warning")
            return redirect(url_for("reparto_bp.reparto"))
        cur.execute("UPDATE pedidos SET pago_reparto = %s WHERE id = %s", (pago, id))
        conn.commit()
    avisar_entrega(fila[0] if fila else None, id)
    texto = {"efectivo": "pagó en efectivo", "sinpe": "pagó por SINPE (por confirmar)", "no": "queda por cobrar"}[pago]
    flash(f"✓ {fila[1] if fila else 'Pedido'} entregado, {texto}.", "success")
    return redirect(url_for("reparto_bp.reparto"))


@reparto_bp.route("/reparto/<int:id>/no-entregado", methods=["POST"])
def no_entregado(id):
    motivo = (request.form.get("motivo") or "").strip()
    otro = (request.form.get("otro") or "").strip()
    motivo = (otro if motivo == "otro" else motivo)[:200] or "Sin motivo"
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""UPDATE pedidos SET entrega_fallida = %s, entrega_fallida_en = NOW()
                       WHERE id = %s AND estado = 'Pendiente'""", (motivo, id))
        conn.commit()
    flash("Anotado. El pedido queda al final de la ruta y la oficina lo ve en el kanban.", "warning")
    return redirect(url_for("reparto_bp.reparto"))


# ─────────────────────────────────────────────
#  INICIAR ENTREGA: aviso al cliente cuando el repartidor sale hacia SU casa
#
#  · En cada tarjeta, "Iniciar entrega". Se toma la ubicación del repartidor (GPS del
#    celular; si no la da, la finca) y se calcula cuánto tarda en llegar a esa casa
#    (con tráfico si está la llave de Google).
#  · A ese cliente le sale el WhatsApp "pedido_en_ruta": imagen del comprobante,
#    "Llega aprox. a las 3:40 p. m." y el botón a su pedido. Una sola vez por pedido.
#  · Después se abre Maps con la dirección.
#
#  Tráfico: Google Routes API con la variable GOOGLE_MAPS_KEY (plan Pro: 5.000 consultas
#  gratis al mes; aquí es una consulta por entrega). Sin la llave se usa el tiempo por
#  carretera sin tráfico (OpenRouteService) o, si tampoco hay, la distancia en línea recta.
# ─────────────────────────────────────────────
GOOGLE_KEY = (os.environ.get("GOOGLE_MAPS_KEY") or "").strip()
GOOGLE_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"


def _ahora():
    return datetime.utcnow() - timedelta(hours=6)          # hora de Costa Rica


def _punto(p):
    return {"location": {"latLng": {"latitude": float(p[0]), "longitude": float(p[1])}}}


def _segundos_google(origen, destino):
    """Segundos manejando de origen a destino con el tráfico de ahora, o None."""
    if not GOOGLE_KEY:
        return None
    cuerpo = {"origin": _punto(origen), "destination": _punto(destino),
              "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE"}
    req = urllib.request.Request(GOOGLE_URL, data=json.dumps(cuerpo).encode(), method="POST", headers={
        "Content-Type": "application/json", "X-Goog-Api-Key": GOOGLE_KEY,
        "X-Goog-FieldMask": "routes.duration"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            ruta = (json.load(r).get("routes") or [None])[0]
        return int(str(ruta["duration"]).rstrip("s")) if ruta else None
    except Exception as ex:
        print("Google Routes no respondió:", ex)
        return None


def segundos_hasta(origen, destino):
    """(segundos, con_trafico) de origen a destino: Google con tráfico, si no por
    carretera (OpenRouteService) y si no en línea recta a ~30 km/h con 40 % extra por curvas."""
    seg = _segundos_google(origen, destino)
    if seg is not None:
        return seg, True
    m = _matriz_carretera([origen, destino])
    if m:
        return m[0][0][1] * 60, False
    return _km(origen, destino) * 1.4 / 30 * 3600, False


def hora_corta(t):
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'a. m.' if t.hour < 12 else 'p. m.'}" if t else ""


def llega_texto(eta):
    """Lo que va en el WhatsApp después de "Llega aprox.": "a las 3:40 p. m." (redondeado a 5 min)."""
    if not eta:
        return "en un rato"
    faltan = (eta - _ahora()).total_seconds() / 60
    if faltan <= 2:                        # al lado
        return "en un par de minutos"
    if faltan < 15:                        # cerca: minutos exactos (hacia arriba) y no una hora
        return f"en unos {-(-int(faltan * 10) // 10) if faltan != int(faltan) else int(faltan)} minutos"
    minutos = round((eta.minute + eta.second / 60) / 5) * 5
    eta = eta.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=minutos)
    return "a las " + hora_corta(eta)


def _base_publica():
    for var in ("TIENDA_URL", "DOMINIO_PRINCIPAL"):
        v = (os.environ.get(var) or "").strip().rstrip("/")
        if v.startswith("http"):
            return v
    return "https://www.ecoltura.com"


def _pos(d):
    try:
        if d.get("acc") is not None and float(d["acc"]) > 200:   # GPS poco preciso: no se usa
            return None
        lat, lng = float(d.get("lat")), float(d.get("lng"))
        if 5.0 <= lat <= 11.5 and -87.5 <= lng <= -82.4:
            return (lat, lng)
    except (TypeError, ValueError):
        pass
    return None


@reparto_bp.route("/reparto/<int:id>/iniciar", methods=["POST"])
def iniciar_entrega(id):
    """El repartidor sale hacia esta casa: se calcula la hora y se le avisa al cliente."""
    d = request.get_json(silent=True) or {}
    origen = _pos(d)
    with obtener_conexion() as conn:
        cur = conn.cursor()
        if not origen:   # sin GPS: desde la última entrega de hoy, no desde la finca
            cur.execute("""SELECT lat, lng FROM pedidos WHERE lat IS NOT NULL AND en_ruta_en::date = %s
                           AND id <> %s ORDER BY en_ruta_en DESC LIMIT 1""", (_ahora().date(), id))
            u = cur.fetchone()
            origen = (float(u[0]), float(u[1])) if u else FINCA
        cur.execute("""SELECT lat, lng, token, en_ruta_en, eta FROM pedidos
                       WHERE id = %s AND estado = 'Pendiente' AND seguimiento IN ('Alistado', 'Listo')
                         AND COALESCE(entrega, 'domicilio') = 'domicilio'""", (id,))
        fila = cur.fetchone()
        if not fila:
            return jsonify({"ok": False, "error": "Este pedido ya no está en reparto."}), 404
        lat, lng, token, en_ruta_en, eta_antes = fila
        ahora = _ahora()
        eta, con_trafico = None, False
        if lat is not None:
            seg, con_trafico = segundos_hasta(origen, (float(lat), float(lng)))
            eta = ahora + timedelta(seconds=seg)
        texto = llega_texto(eta)
        # Ya se le avisó HOY (mensaje que de verdad salió): no se repite
        cur.execute("""SELECT 1 FROM whatsapp_mensajes
                       WHERE pedido_id = %s AND plantilla IN ('pedido_en_ruta', 'pedido_en_camino')
                         AND wamid IS NOT NULL AND recibido::date = %s LIMIT 1""", (id, ahora.date()))
        ya_avisado = cur.fetchone() is not None
        cur.execute("UPDATE pedidos SET en_ruta_en = %s, eta = %s, eta_aviso = %s WHERE id = %s",
                    (en_ruta_en if en_ruta_en is not None and en_ruta_en.date() == ahora.date() else ahora,
                     eta, texto[:60], id))
        conn.commit()
    if ya_avisado:
        flash("Ya se le había avisado hoy por WhatsApp; no se le mandó otro.", "info")
    else:
        from modulos.whatsapp_avisos import avisar, motivo_sin_envio
        motivo = motivo_sin_envio(id)
        flash(motivo or "Se le avisó al cliente por WhatsApp que va en camino.", "warning" if motivo else "success")
        imagen = f"{_base_publica()}/pedido/{token}/comprobante.png?v={int(time.time())}" if token else None
        # WhatsApp: la plantilla de Meta ya dice "llega…", así que va la HORA exacta al minuto
        texto_wa = ("a las " + hora_corta(eta)) if eta else texto
        avisar(id, "pedido_en_ruta", extra=[texto_wa], imagen=imagen)
    return jsonify({"ok": True, "llega": texto, "trafico": con_trafico, "avisado": not ya_avisado})


@reparto_bp.route("/reparto/<int:id>/deshacer", methods=["POST"])
def deshacer_entrega(id):
    """Se inició la entrega por error: vuelve a "sin iniciar". No se manda nada por WhatsApp
    (si hace falta, el repartidor le escribe al cliente). El aviso ya enviado no se repite
    cuando se vuelva a iniciar."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""UPDATE pedidos SET en_ruta_en = NULL, eta = NULL, eta_aviso = NULL
                       WHERE id = %s AND estado = 'Pendiente'""", (id,))
        conn.commit()
    flash("Listo, la entrega quedó sin iniciar. Al cliente no se le mandó nada.", "success")
    return redirect(url_for("reparto_bp.reparto"))


# ─────────────────────────────────────────────
#  CIERRE: resumen del dinero por rango de fecha y hora
#  (la base guarda la hora de Costa Rica, así que se compara directo)
# ─────────────────────────────────────────────
def _leer_fecha(valor, por_defecto):
    try:
        return datetime.strptime(valor, "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        return por_defecto


@reparto_bp.route("/reparto/cierre")
def cierre():
    ahora = datetime.utcnow() - timedelta(hours=6)
    desde = _leer_fecha(request.args.get("desde"), ahora.replace(hour=0, minute=0, second=0, microsecond=0))
    hasta = _leer_fecha(request.args.get("hasta"), ahora.replace(second=0, microsecond=0))
    if hasta < desde:
        desde, hasta = hasta, desde

    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT p.id, COALESCE(c.nombre, p.nombre_contacto), v.total, p.pago_reparto,
                   v.metodo_pago, COALESCE(v.sinpe_pendiente, FALSE), p.gestionado
            FROM pedidos p
            JOIN ventas v ON v.id = p.venta_id
            LEFT JOIN clientes c ON c.id = p.cliente_id
            WHERE p.entregado_reparto AND p.estado = 'Resuelto'
              AND p.gestionado BETWEEN %s AND %s
              AND COALESCE(v.estado, '') NOT ILIKE 'anul%%'
            ORDER BY p.gestionado
        """, (desde, hasta + timedelta(seconds=59)))
        entregas = cur.fetchall()
        cur.execute("""
            SELECT p.id, COALESCE(c.nombre, p.nombre_contacto), p.total_estimado, p.entrega_fallida,
                   p.entrega_fallida_en
            FROM pedidos p LEFT JOIN clientes c ON c.id = p.cliente_id
            WHERE p.entrega_fallida_en BETWEEN %s AND %s AND p.estado = 'Pendiente'
            ORDER BY p.entrega_fallida_en
        """, (desde, hasta + timedelta(seconds=59)))
        fallidas = cur.fetchall()

    filas, tot = [], {"efectivo": 0.0, "sinpe": 0.0, "sinpe_pend": 0.0, "no": 0.0}
    for pid, nombre, total, pago, metodo, sinpe_pend, cuando in entregas:
        total = float(total or 0)
        pago = pago or ("sinpe" if metodo == "SINPE Móvil" else "no" if metodo == "Por cobrar" else "efectivo")
        tot[pago] += total
        if pago == "sinpe" and sinpe_pend:
            tot["sinpe_pend"] += total
        filas.append({"id": pid, "nombre": nombre or "", "total": total, "pago": pago,
                      "sinpe_pend": bool(sinpe_pend), "cobrado_luego": pago == "no" and metodo != "Por cobrar",
                      "hora": cuando})
    resumen = {
        "entregas": len(filas), "facturado": tot["efectivo"] + tot["sinpe"] + tot["no"],
        "efectivo": tot["efectivo"], "sinpe": tot["sinpe"], "sinpe_pend": tot["sinpe_pend"],
        "no": tot["no"], "fallidas": len(fallidas),
    }
    return render_template("reparto_cierre.html", filas=filas, fallidas=fallidas, resumen=resumen,
                           desde=desde.strftime("%Y-%m-%dT%H:%M"), hasta=hasta.strftime("%Y-%m-%dT%H:%M"),
                           desde_txt=desde.strftime("%d/%m/%Y %I:%M %p"), hasta_txt=hasta.strftime("%d/%m/%Y %I:%M %p"))
