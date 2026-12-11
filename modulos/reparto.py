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
            # Ruta iniciada: cuándo se le avisó al cliente, hora estimada vigente y la que se le dijo
            cur.execute("""ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS en_ruta_en TIMESTAMP,
                                              ADD COLUMN IF NOT EXISTS eta TIMESTAMP,
                                              ADD COLUMN IF NOT EXISTS eta_aviso VARCHAR(60)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS reparto_estado (
                               id        INTEGER PRIMARY KEY,
                               iniciada  TIMESTAMP,
                               lat       NUMERIC(9,6),
                               lng       NUMERIC(9,6),
                               calculado TIMESTAMP,
                               sugerido  TEXT,
                               ahorro_min INTEGER)""")
            cur.execute("INSERT INTO reparto_estado (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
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


def _matriz_carretera(todos, permitir_api=True):
    """(minutos[][], km[][]) manejando entre cada par de puntos, o None si no se puede.
    Se guarda en memoria: mientras no cambien las paradas no se vuelve a pedir."""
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

    # Orden: con ubicación (ruta optimizada) → sin ubicación → los que ya fallaron, al final
    con_ubic = [e for e in entregas if e["lat"] is not None and not e["fallida"]]
    sin_ubic = [e for e in entregas if e["lat"] is None and not e["fallida"]]
    fallidas = [e for e in entregas if e["fallida"]]
    puntos = [(e["lat"], e["lng"]) for e in con_ubic]
    orden, km, minutos, carretera = ordenar_ruta(puntos, permitir_api=permitir_api)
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
        _, kms, mins, _ = _medidas(puntos, permitir_api=False) if puntos else (None, None, None, False)
        if puntos:
            km = _recorrido(seguido, kms)
            minutos = _recorrido(seguido, mins) if mins else None
    ruta = automatica + fallidas
    if info is not None:
        info.update({"minutos": minutos, "carretera": carretera, "manual": manual})
    return ruta, km


@reparto_bp.route("/reparto")
def reparto():
    info = {}
    with obtener_conexion() as conn:
        cur = conn.cursor()
        ruta, km = armar_ruta(cur, info=info)
        est = _estado(cur)
    activa = ruta_activa(ruta)
    for e in ruta:
        e["llega"] = hora_corta(e["eta"]) if activa and e["eta"] and not e["fallida"] else ""
    return render_template("reparto.html", ruta=ruta, km=km, motivos=MOTIVOS,
                           minutos=info.get("minutos"), carretera=info.get("carretera"),
                           manual=info.get("manual"), total=sum(e["total"] for e in ruta),
                           activa=activa, iniciada=est["iniciada"] if activa else None,
                           sugerido=est["sugerido"] if activa else None, ahorro=est["ahorro"])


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
                _invalidar(cur)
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
        _invalidar(cur)
        conn.commit()
    return jsonify({"ok": True})


@reparto_bp.route("/reparto/recalcular", methods=["POST"])
def recalcular():
    """Vuelve al orden que calcula el sistema (borra el orden manual)."""
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE pedidos SET orden_reparto = NULL WHERE orden_reparto IS NOT NULL")
        _invalidar(cur)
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
        # El repartidor está en esa casa: desde ahí se recalculan las horas de los que siguen
        cur.execute("SELECT lat, lng FROM pedidos WHERE id = %s", (id,))
        donde = cur.fetchone() or (None, None)
        _invalidar(cur, *(donde if donde[0] is not None else (None, None)))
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
        cur.execute("SELECT lat, lng FROM pedidos WHERE id = %s", (id,))
        donde = cur.fetchone() or (None, None)
        _invalidar(cur, *(donde if donde[0] is not None else (None, None)))
        conn.commit()
    flash("Anotado. El pedido queda al final de la ruta y la oficina lo ve en el kanban.", "warning")
    return redirect(url_for("reparto_bp.reparto"))


# ─────────────────────────────────────────────
#  INICIAR RUTA: hora aproximada con tráfico y aviso al cliente
#
#  · El repartidor toca "Iniciar ruta". Se toma su ubicación (GPS del celular; si no
#    la da, la finca), se ordenan las paradas con tráfico (si no las acomodó a mano)
#    y se calcula la hora de llegada a cada casa: tiempo manejando + REPARTO_MIN_PARADA
#    minutos por cada entrega anterior.
#  · A cada cliente le sale el WhatsApp "pedido_en_ruta": imagen del comprobante,
#    "Llega aprox. entre 3:15 y 4:15 p. m." y el botón a su pedido.
#  · La hora se recalcula con el tráfico cada vez que se marca una entrega y cada
#    ~12 min mientras la pantalla de Reparto esté abierta. El orden no cambia solo:
#    si hay uno más rápido, al repartidor le sale "Hay una ruta más rápida · Cambiar".
#  · Pedidos que se alistan con la ruta ya iniciada entran solos y reciben su aviso.
#
#  Tráfico: Google Routes API con la variable GOOGLE_MAPS_KEY (plan Pro: 5.000 consultas
#  gratis al mes). Sin la llave se usa el tiempo por carretera sin tráfico (OpenRouteService)
#  o, si tampoco hay, la distancia en línea recta.
# ─────────────────────────────────────────────
GOOGLE_KEY = (os.environ.get("GOOGLE_MAPS_KEY") or "").strip()
GOOGLE_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
try:
    MIN_PARADA = max(0, int(os.environ.get("REPARTO_MIN_PARADA", "5")))
except ValueError:
    MIN_PARADA = 5
RECALCULO_MIN = 5          # no se consulta el tráfico más seguido que esto (salvo tras una entrega)
AHORRO_SUGERIR = 10        # minutos que tiene que ahorrar otra ruta para sugerirla


def _ahora():
    return datetime.utcnow() - timedelta(hours=6)          # hora de Costa Rica


def _punto(p):
    return {"location": {"latLng": {"latitude": float(p[0]), "longitude": float(p[1])}}}


def _google(origen, paradas, destino=None, optimizar=False):
    """Una consulta a Google Routes con tráfico.
    Sin destino: las paradas van en ese orden y la última es el destino.
    Con destino (la finca) y optimizar: Google ordena las paradas.
    Devuelve (orden de las paradas, [segundos de cada tramo]) o None."""
    if not GOOGLE_KEY or not paradas:
        return None
    if destino is None:
        inter, fin = list(paradas[:-1]), paradas[-1]
    else:
        inter, fin = list(paradas), destino
    if len(inter) > 25:
        return None
    cuerpo = {"origin": _punto(origen), "destination": _punto(fin),
              "intermediates": [_punto(p) for p in inter],
              "travelMode": "DRIVE", "routingPreference": "TRAFFIC_AWARE", "languageCode": "es"}
    if optimizar and len(inter) > 1:
        cuerpo["optimizeWaypointOrder"] = True
    req = urllib.request.Request(GOOGLE_URL, data=json.dumps(cuerpo).encode(), method="POST", headers={
        "Content-Type": "application/json", "X-Goog-Api-Key": GOOGLE_KEY,
        "X-Goog-FieldMask": "routes.legs.duration,routes.optimizedIntermediateWaypointIndex"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            datos = json.load(r)
        ruta = (datos.get("routes") or [None])[0]
        if not ruta:
            return None
        tramos = [int(str(l.get("duration", "0s")).rstrip("s") or 0) for l in ruta.get("legs", [])]
        orden = ruta.get("optimizedIntermediateWaypointIndex") or list(range(len(inter)))
        if destino is None:
            orden = list(range(len(paradas)))
        return orden, tramos
    except Exception as ex:
        print("Google Routes no respondió:", ex)
        return None


def _tramos(origen, paradas):
    """Segundos manejando de cada tramo: origen → parada 1 → parada 2 → …
    Con tráfico si hay llave de Google; si no, por carretera o en línea recta."""
    if not paradas:
        return [], False
    if GOOGLE_KEY:
        tramos, desde, ok = [], origen, True
        for i in range(0, len(paradas), 26):            # de a 26 puntos (25 intermedios + destino)
            r = _google(desde, paradas[i:i + 26])
            if not r or len(r[1]) != len(paradas[i:i + 26]):
                ok = False
                break
            tramos += r[1]
            desde = paradas[i:i + 26][-1]
        if ok:
            return tramos, True
    todos = [origen] + list(paradas)
    m = _matriz_carretera(todos)
    if m:
        minutos = m[0]
        return [minutos[i][i + 1] * 60 for i in range(len(paradas))], False
    # línea recta a ~30 km/h, con un 40 % extra por las curvas
    return [_km(todos[i], todos[i + 1]) * 1.4 / 30 * 3600 for i in range(len(paradas))], False


def _etas(origen, entregas, desde):
    """{id de pedido: hora estimada} para las entregas con ubicación, en el orden dado."""
    con = [e for e in entregas if e["lat"] is not None]
    tramos, con_trafico = _tramos(origen, [(e["lat"], e["lng"]) for e in con])
    etas, t = {}, desde
    for e, seg in zip(con, tramos):
        t = t + timedelta(seconds=seg)
        etas[e["id"]] = t
        t = t + timedelta(minutes=MIN_PARADA)
    return etas, tramos, con_trafico


def _hora(t):
    return f"{t.hour % 12 or 12}:{t.minute:02d}"


def _ampm(t):
    return "a. m." if t.hour < 12 else "p. m."


def ventana(eta):
    """"entre 3:15 y 4:15 p. m." (una hora, centrada en la estimación y redondeada a 15 min)."""
    if not eta:
        return "hoy durante el día"
    ini = eta - timedelta(minutes=30)
    medianoche = ini.replace(hour=0, minute=0, second=0, microsecond=0)
    minutos = round((ini - medianoche).total_seconds() / 60 / 15) * 15      # al cuarto de hora más cercano
    ini = medianoche + timedelta(minutes=minutos)
    fin = ini + timedelta(hours=1)
    if _ampm(ini) == _ampm(fin):
        return f"entre {_hora(ini)} y {_hora(fin)} {_ampm(fin)}"
    return f"entre {_hora(ini)} {_ampm(ini)} y {_hora(fin)} {_ampm(fin)}"


def hora_corta(eta):
    return f"{_hora(eta)} {_ampm(eta)}" if eta else ""


def _base_publica():
    for var in ("TIENDA_URL", "DOMINIO_PRINCIPAL"):
        v = (os.environ.get(var) or "").strip().rstrip("/")
        if v.startswith("http"):
            return v
    return "https://www.ecoltura.com"


def _estado(cur):
    cur.execute("SELECT iniciada, lat, lng, calculado, sugerido, ahorro_min FROM reparto_estado WHERE id = 1")
    f = cur.fetchone() or (None, None, None, None, None, None)
    return {"iniciada": f[0], "pos": (float(f[1]), float(f[2])) if f[1] is not None else None,
            "calculado": f[3], "sugerido": json.loads(f[4]) if f[4] else None, "ahorro": f[5]}


def ruta_activa(ruta):
    """Hay ruta en curso si alguna parada pendiente ya recibió el aviso hoy."""
    hoy = _ahora().date()
    return any(e["en_ruta"] and e["en_ruta"].date() == hoy and not e["fallida"] for e in ruta)


def _avisar_en_ruta(avisos):
    """avisos = [(pedido_id, token, eta)] → WhatsApp con imagen del comprobante y hora."""
    from modulos.whatsapp_avisos import avisar
    base = _base_publica()
    marca = int(time.time())
    for pid, token, eta in avisos:
        imagen = f"{base}/pedido/{token}/comprobante.png?v={marca}" if token else None
        avisar(pid, "pedido_en_ruta", extra=[ventana(eta)], imagen=imagen)


def _calcular(cur, origen, iniciar=False):
    """Recalcula horas (y la sugerencia de una ruta más rápida). Devuelve los avisos por mandar."""
    ahora = _ahora()
    ruta, _ = armar_ruta(cur, permitir_api=False)
    paradas = [e for e in ruta if not e["fallida"]]
    hoy = ahora.date()
    if not iniciar:
        # solo las que ya están en la ruta de hoy y las nuevas que se alistaron después
        paradas = [e for e in paradas if not e["en_ruta"] or e["en_ruta"].date() == hoy]
    etas, tramos, con_trafico = _etas(origen, paradas, ahora)
    avisos = []
    for e in paradas:
        eta = etas.get(e["id"])
        if not e["en_ruta"] or e["en_ruta"].date() != hoy:
            cur.execute("UPDATE pedidos SET en_ruta_en = %s, eta = %s, eta_aviso = %s WHERE id = %s",
                        (ahora, eta, ventana(eta)[:60], e["id"]))
            avisos.append((e["id"], e["token"], eta))
        else:
            cur.execute("UPDATE pedidos SET eta = %s WHERE id = %s", (eta, e["id"]))
    # ¿Otra ruta ahorra tiempo? Solo se sugiere; el repartidor decide.
    sugerido, ahorro = None, None
    con = [e for e in paradas if e["lat"] is not None]
    if GOOGLE_KEY and 2 < len(con) <= 25 and tramos:
        r = _google(origen, [(e["lat"], e["lng"]) for e in con], destino=FINCA, optimizar=True)
        if r and len(r[1]) == len(con) + 1:
            actual = sum(tramos)
            mejor = sum(r[1][:-1])                       # sin el regreso a la finca
            nuevo = [con[i]["id"] for i in r[0]]
            if nuevo != [e["id"] for e in con] and (actual - mejor) / 60 >= AHORRO_SUGERIR:
                sin = [e["id"] for e in paradas if e["lat"] is None]
                sugerido, ahorro = nuevo + sin, int(round((actual - mejor) / 60))
    cur.execute("""UPDATE reparto_estado SET calculado = %s, lat = %s, lng = %s, sugerido = %s, ahorro_min = %s
                   {} WHERE id = 1""".format(", iniciada = %s" if iniciar else ""),
                (ahora, origen[0], origen[1], json.dumps(sugerido) if sugerido else None, ahorro)
                + ((ahora,) if iniciar else ()))
    return avisos, {e["id"]: hora_corta(etas.get(e["id"])) for e in paradas}, con_trafico, sugerido, ahorro


def _pos(d):
    try:
        lat, lng = float(d.get("lat")), float(d.get("lng"))
        if 5.0 <= lat <= 11.5 and -87.5 <= lng <= -82.4:
            return (lat, lng)
    except (TypeError, ValueError):
        pass
    return None


@reparto_bp.route("/reparto/iniciar", methods=["POST"])
def iniciar_ruta():
    """El repartidor sale: se ordena con tráfico, se calcula la hora y se avisa a los clientes."""
    d = request.get_json(silent=True) or {}
    origen = _pos(d) or FINCA
    with obtener_conexion() as conn:
        cur = conn.cursor()
        ruta, _ = armar_ruta(cur, permitir_api=False)
        paradas = [e for e in ruta if not e["fallida"]]
        if not paradas:
            return jsonify({"ok": False, "error": "No hay entregas alistadas."}), 400
        # Si no las acomodó a mano, se ordenan con el tráfico de este momento
        manual = any(e["orden_manual"] is not None for e in paradas)
        con = [e for e in paradas if e["lat"] is not None]
        sin = [e for e in paradas if e["lat"] is None]
        if not manual and GOOGLE_KEY and 1 < len(con) <= 25:
            r = _google(origen, [(e["lat"], e["lng"]) for e in con], destino=FINCA, optimizar=True)
            if r and sorted(r[0]) == list(range(len(con))):
                con = [con[i] for i in r[0]]
        for i, e in enumerate(con + sin, start=1):
            cur.execute("UPDATE pedidos SET orden_reparto = %s WHERE id = %s", (i, e["id"]))
        avisos, horas, con_trafico, _, _ = _calcular(cur, origen, iniciar=True)
        conn.commit()
    _avisar_en_ruta(avisos)
    return jsonify({"ok": True, "avisados": len(avisos), "horas": horas, "trafico": con_trafico})


@reparto_bp.route("/reparto/posicion", methods=["POST"])
def posicion():
    """La pantalla de Reparto manda la ubicación cada ~12 min y al abrirse.
    Se recalculan las horas (como mucho cada RECALCULO_MIN, salvo justo después de una entrega)."""
    d = request.get_json(silent=True) or {}
    with obtener_conexion() as conn:
        cur = conn.cursor()
        ruta, _ = armar_ruta(cur, permitir_api=False)
        if not ruta_activa(ruta):
            return jsonify({"ok": True, "activa": False})
        est = _estado(cur)
        origen = _pos(d) or est["pos"] or FINCA
        reciente = est["calculado"] and _ahora() - est["calculado"] < timedelta(minutes=RECALCULO_MIN)
        nuevas = any(not e["fallida"] and (not e["en_ruta"] or e["en_ruta"].date() != _ahora().date()) for e in ruta)
        if reciente and not nuevas:
            horas = {e["id"]: hora_corta(e["eta"]) for e in ruta if not e["fallida"]}
            return jsonify({"ok": True, "activa": True, "horas": horas,
                            "sugerido": est["sugerido"], "ahorro": est["ahorro"]})
        avisos, horas, con_trafico, sugerido, ahorro = _calcular(cur, origen)
        conn.commit()
    _avisar_en_ruta(avisos)
    return jsonify({"ok": True, "activa": True, "horas": horas, "trafico": con_trafico,
                    "sugerido": sugerido, "ahorro": ahorro, "avisados": len(avisos)})


def _invalidar(cur, lat=None, lng=None):
    """Obliga a recalcular en la próxima consulta (tras una entrega o un cambio de orden).
    Si se sabe dónde está el repartidor (la casa que acaba de entregar), se guarda."""
    if lat is not None:
        cur.execute("UPDATE reparto_estado SET calculado = NULL, lat = %s, lng = %s, sugerido = NULL WHERE id = 1",
                    (lat, lng))
    else:
        cur.execute("UPDATE reparto_estado SET calculado = NULL, sugerido = NULL WHERE id = 1")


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
