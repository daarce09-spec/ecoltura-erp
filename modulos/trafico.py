# -*- coding: utf-8 -*-
"""
Visitas a la tienda (para medir la publicidad).

La tienda manda avisos cortos a /api/visita-tienda:
  tipo "evento"   → vista (entró), carrito (primer producto), checkout (abrió "Terminar tu
                    pedido"), pedido (lo mandó), mipedido (revisó su pedido en curso),
                    finca (reservó una visita a la finca)
  tipo "producto" → abrió (ver) o agregó (agregar) un producto
  tipo "busqueda" → lo que escribió en el buscador y cuántos resultados le salieron
  tipo "tiempo"   → segundos con la tienda a la vista (si cambia de app no cuenta)
Cada visitante es un código al azar guardado en su navegador. No se guarda la IP.
Se cuenta una vez por visitante, por día y por evento / producto / búsqueda.

Quién es: solo si ya es cliente conocido (inició sesión en su cuenta de la tienda, o ya
había hecho un pedido desde ese navegador y la tienda guardó su celular). Cuando se
identifica, se le asignan también sus visitas anteriores anónimas de ese navegador.

De dónde viene ("fuente"): etiqueta utm_source del enlace del anuncio
(www.ecoltura.com/?utm_source=instagram&utm_campaign=navidad) o la página de donde llegó.

Pantalla en el Admin: /ventas/visitas-tienda (Ventas → Visitas a la tienda)
"""
import re
import unicodedata
from datetime import date, datetime, timedelta
from flask import Blueprint, request, render_template, redirect
from db.conexion import obtener_conexion

trafico_bp = Blueprint("trafico_bp", __name__)

EVENTOS = ("vista", "carrito", "checkout", "pedido", "mipedido", "finca")
_LIMPIO = re.compile(r"[^a-z0-9_\-. ]+")
_BOTS = re.compile(r"bot|crawl|spider|slurp|facebookexternalhit|preview|headless|lighthouse", re.I)
SQL_CEL = "RIGHT(REGEXP_REPLACE(COALESCE(celular, ''), '[^0-9]', '', 'g'), 8)"
HOY_CR = "(NOW() AT TIME ZONE 'America/Costa_Rica')"
MESES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
DIAS_SEMANA = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]


def asegurar_tabla():
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trafico_web (
                    dia        DATE        NOT NULL,
                    visitante  VARCHAR(40) NOT NULL,
                    evento     VARCHAR(12) NOT NULL,
                    fuente     VARCHAR(40),
                    campana    VARCHAR(60),
                    creado     TIMESTAMP   NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (dia, visitante, evento)
                )
            """)
            cur.execute("""ALTER TABLE trafico_web
                           ADD COLUMN IF NOT EXISTS cliente_id INTEGER,
                           ADD COLUMN IF NOT EXISTS aparato    VARCHAR(12),
                           ADD COLUMN IF NOT EXISTS sistema    VARCHAR(12),
                           ADD COLUMN IF NOT EXISTS hora       SMALLINT""")
            cur.execute("CREATE INDEX IF NOT EXISTS ix_trafico_visitante ON trafico_web (visitante)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trafico_productos (
                    dia         DATE        NOT NULL,
                    visitante   VARCHAR(40) NOT NULL,
                    producto_id INTEGER     NOT NULL,
                    accion      VARCHAR(8)  NOT NULL,
                    PRIMARY KEY (dia, visitante, producto_id, accion)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trafico_tiempo (
                    dia        DATE        NOT NULL,
                    visitante  VARCHAR(40) NOT NULL,
                    segundos   INTEGER     NOT NULL DEFAULT 0,
                    PRIMARY KEY (dia, visitante)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trafico_busquedas (
                    dia         DATE        NOT NULL,
                    visitante   VARCHAR(40) NOT NULL,
                    texto       VARCHAR(60) NOT NULL,
                    resultados  INTEGER     NOT NULL DEFAULT 0,
                    PRIMARY KEY (dia, visitante, texto)
                )
            """)
            # Gente de la casa que no se cuenta (se marca desde el Admin con "No contar")
            cur.execute("CREATE TABLE IF NOT EXISTS trafico_excluir (cliente_id INTEGER PRIMARY KEY)")
            cur.execute("CREATE TABLE IF NOT EXISTS trafico_excluir_visitante (visitante VARCHAR(40) PRIMARY KEY)")
            conn.commit()
    except Exception as ex:
        print("No se pudo asegurar las tablas de visitas a la tienda:", ex)


TABLAS_TRAFICO = ("trafico_web", "trafico_productos", "trafico_busquedas", "trafico_tiempo")


def _borrar_visitantes(cur, visitantes):
    """Borra todo lo registrado de esos visitantes y los bloquea para lo que venga."""
    visitantes = [v for v in visitantes if v]
    if not visitantes:
        return
    for v in visitantes:
        cur.execute("INSERT INTO trafico_excluir_visitante (visitante) VALUES (%s) ON CONFLICT DO NOTHING", (v,))
    for t in TABLAS_TRAFICO:
        cur.execute(f"DELETE FROM {t} WHERE visitante = ANY(%s)", (visitantes,))


def limpiar_excluidos(cur):
    """Saca de las estadísticas a los clientes marcados con "No contar" (en cualquier aparato)."""
    cur.execute("""SELECT DISTINCT t.visitante FROM trafico_web t
                   JOIN trafico_excluir e ON e.cliente_id = t.cliente_id""")
    _borrar_visitantes(cur, [r[0] for r in cur.fetchall()])


asegurar_tabla()


def _limpio(valor, largo):
    return _LIMPIO.sub("", str(valor or "").strip().lower())[:largo]


def _texto_busqueda(valor):
    t = unicodedata.normalize("NFD", str(valor or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return " ".join(t.split())[:60]


def _aparato(ua):
    """(aparato, sistema) a partir del navegador."""
    ua = ua or ""
    if "iPad" in ua:
        return "tablet", "iPhone/iPad"
    if "iPhone" in ua or "iPod" in ua:
        return "celular", "iPhone/iPad"
    if "Android" in ua:
        return ("celular" if "Mobile" in ua else "tablet"), "Android"
    if "Windows" in ua:
        return "computadora", "Windows"
    if "Macintosh" in ua or "Mac OS" in ua:
        return "computadora", "Mac"
    return "computadora", "Otro"


def _cliente(cur, cel):
    """Ficha del cliente: la de su cuenta (si inició sesión) o la de su celular guardado."""
    try:
        from modulos.listas_precios import cliente_de_sesion
        cid = cliente_de_sesion(cur)
        if cid:
            return cid
    except Exception:
        pass
    cel = "".join(c for c in str(cel or "") if c.isdigit())[-8:]
    if len(cel) != 8:
        return None
    cur.execute(f"SELECT id FROM clientes WHERE {SQL_CEL} = %s ORDER BY id LIMIT 1", (cel,))
    fila = cur.fetchone()
    return fila[0] if fila else None


@trafico_bp.route("/api/visita-tienda", methods=["POST"])
def registrar():
    """Aviso de la tienda. Nunca falla hacia el cliente (siempre 204)."""
    ua = request.headers.get("User-Agent", "")
    if _BOTS.search(ua):
        return "", 204
    d = request.get_json(silent=True, force=True) or {}
    visitante = _limpio(d.get("v"), 40)
    if len(visitante) < 8:
        return "", 204
    tipo = d.get("tipo") or "evento"
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM trafico_excluir_visitante WHERE visitante = %s", (visitante,))
            if cur.fetchone():
                return "", 204                                  # aparato de alguien de la casa
            if tipo == "producto":
                try:
                    pid = int(d.get("p"))
                except (TypeError, ValueError):
                    return "", 204
                accion = "agregar" if d.get("a") == "agregar" else "ver"
                cur.execute(f"""INSERT INTO trafico_productos (dia, visitante, producto_id, accion)
                                VALUES ({HOY_CR}::date, %s, %s, %s) ON CONFLICT DO NOTHING""",
                            (visitante, pid, accion))
            elif tipo == "tiempo":
                # Segundos con la tienda a la vista desde el último aviso (máx. 2 h por día)
                try:
                    seg = max(0, min(int(d.get("s") or 0), 1800))
                except (TypeError, ValueError):
                    seg = 0
                if not seg:
                    return "", 204
                cur.execute(f"""INSERT INTO trafico_tiempo (dia, visitante, segundos)
                                VALUES ({HOY_CR}::date, %s, %s)
                                ON CONFLICT (dia, visitante) DO UPDATE
                                SET segundos = LEAST(trafico_tiempo.segundos + EXCLUDED.segundos, 7200)""",
                            (visitante, seg))
            elif tipo == "busqueda":
                texto = _texto_busqueda(d.get("t"))
                if len(texto) < 3:
                    return "", 204
                try:
                    n = max(0, min(int(d.get("n") or 0), 999))
                except (TypeError, ValueError):
                    n = 0
                cur.execute(f"""INSERT INTO trafico_busquedas (dia, visitante, texto, resultados)
                                VALUES ({HOY_CR}::date, %s, %s, %s)
                                ON CONFLICT (dia, visitante, texto) DO UPDATE SET resultados = EXCLUDED.resultados""",
                            (visitante, texto, n))
            else:
                evento = _limpio(d.get("e"), 12)
                if evento not in EVENTOS:
                    return "", 204
                aparato, sistema = _aparato(ua)
                cliente_id = _cliente(cur, d.get("cel"))
                if cliente_id:
                    cur.execute("SELECT 1 FROM trafico_excluir WHERE cliente_id = %s", (cliente_id,))
                    if cur.fetchone():
                        _borrar_visitantes(cur, [visitante])     # es de la casa: se borra y no se cuenta
                        conn.commit()
                        return "", 204
                cur.execute(f"""INSERT INTO trafico_web (dia, visitante, evento, fuente, campana,
                                                         cliente_id, aparato, sistema, hora)
                                VALUES ({HOY_CR}::date, %s, %s, %s, %s, %s, %s, %s,
                                        EXTRACT(HOUR FROM {HOY_CR})::int)
                                ON CONFLICT (dia, visitante, evento) DO UPDATE
                                SET cliente_id = COALESCE(trafico_web.cliente_id, EXCLUDED.cliente_id)""",
                            (visitante, evento, _limpio(d.get("f"), 40) or "directo",
                             _limpio(d.get("c"), 60) or None, cliente_id, aparato, sistema))
                if cliente_id:
                    # Las visitas anónimas anteriores de este navegador también son de él
                    cur.execute("UPDATE trafico_web SET cliente_id = %s WHERE visitante = %s AND cliente_id IS NULL",
                                (cliente_id, visitante))
            conn.commit()
    except Exception as ex:
        print("Visitas tienda: no se pudo guardar:", ex)
    return "", 204


# ─────────────────────────────────────────────
#  Enlaces cortos para redes y anuncios
#  ecoltura.com/ig            → Instagram (perfil)
#  ecoltura.com/ig/navidad    → Instagram, campaña "navidad"
#  (fb = Facebook, wa = WhatsApp, go = Google, tk = TikTok)
#  Llevan a la tienda con la etiqueta; la tienda la lee y la quita de la barra de direcciones.
# ─────────────────────────────────────────────
REDES = {"ig": "instagram", "fb": "facebook", "wa": "whatsapp", "go": "google", "tk": "tiktok"}


def _ir(red, campana="perfil"):
    campana = _limpio(campana, 60).replace(" ", "-") or "perfil"
    return redirect(f"/?utm_source={REDES[red]}&utm_campaign={campana}", code=302)


for _red in REDES:
    trafico_bp.add_url_rule(f"/{_red}", f"ir_{_red}", lambda _r=_red: _ir(_r))
    trafico_bp.add_url_rule(f"/{_red}/<campana>", f"ir_{_red}_campana", lambda campana, _r=_red: _ir(_r, campana))


# ─────────────────────────────────────────────
#  Pantalla del Admin
# ─────────────────────────────────────────────
def _fecha(valor):
    try:
        return date.fromisoformat((valor or "").strip())
    except ValueError:
        return None


def _inicio(d, agrupar):
    if agrupar == "semana":
        return d - timedelta(days=d.weekday())          # semanas de lunes a domingo
    if agrupar == "mes":
        return d.replace(day=1)
    return d


def _siguiente(d, agrupar):
    if agrupar == "hora":
        return d + timedelta(hours=1)
    if agrupar == "semana":
        return d + timedelta(days=7)
    if agrupar == "mes":
        return (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return d + timedelta(days=1)


def _hora_txt(h):
    return f"{h % 12 or 12}{'a' if h < 12 else 'p'}"


def _etiqueta(d, agrupar, varios_dias=False):
    if agrupar == "hora":
        return (f"{d.day:02d}/{d.month:02d} " if varios_dias else "") + _hora_txt(d.hour)
    if agrupar == "mes":
        return f"{MESES[d.month - 1]} {d.year}"
    if agrupar == "semana":
        return f"Sem {d.day:02d}/{d.month:02d}"
    return f"{d.day:02d}/{d.month:02d}"


def _cuando(t):
    """16/12 · 2:35 p. m. (la hora guardada ya es la de Costa Rica)."""
    if not t:
        return ""
    h = t.hour % 12 or 12
    return f"{t.day:02d}/{t.month:02d} · {h}:{t.minute:02d} {'a. m.' if t.hour < 12 else 'p. m.'}"


def _duracion(seg):
    seg = int(round(seg or 0))
    if seg < 60:
        return f"{seg} s"
    m, s = divmod(seg, 60)
    return f"{m} min {s} s" if m < 10 and s else f"{m} min"


def _mediana(valores):
    v = sorted(x for x in valores if x)
    if not v:
        return 0
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


# Qué vino a hacer cada visitante (lo más importante que hizo en el período)
MOTIVOS = [
    ("pidio", "Hicieron un pedido", ""),
    ("no_termino", "Empezaron a pedir y no terminaron", "llegaron hasta sus datos"),
    ("carrito", "Agregaron al carrito y se fueron", ""),
    ("finca", "Reservaron una visita a la finca", ""),
    ("mipedido", "Revisaron su pedido en curso", "clientes viendo cómo va su pedido"),
    ("miro", "Solo miraron", "entraron y no tocaron nada"),
]
NOMBRE_MOTIVO = {m[0]: m[1] for m in MOTIVOS}
SQL_MOTIVOS = """
    SELECT visitante,
           CASE WHEN BOOL_OR(evento = 'pedido')   THEN 'pidio'
                WHEN BOOL_OR(evento = 'checkout') THEN 'no_termino'
                WHEN BOOL_OR(evento = 'carrito')  THEN 'carrito'
                WHEN BOOL_OR(evento = 'finca')    THEN 'finca'
                WHEN BOOL_OR(evento = 'mipedido') THEN 'mipedido'
                ELSE 'miro' END AS motivo
    FROM trafico_web WHERE dia BETWEEN %s AND %s GROUP BY visitante
"""
TIEMPOS = [(0, 10, "Menos de 10 s"), (10, 60, "10 s a 1 min"), (60, 180, "1 a 3 min"),
           (180, 600, "3 a 10 min"), (600, 10 ** 9, "Más de 10 min")]


def _resumen_basico(cur, desde, hasta, cl_sql="", cl_par=()):
    """Visitantes, pedidos y tiempo típico de un período (para comparar con el anterior)."""
    cur.execute(f"""SELECT COUNT(DISTINCT visitante) FILTER (WHERE evento = 'vista'),
                           COUNT(DISTINCT visitante) FILTER (WHERE evento = 'pedido')
                    FROM trafico_web WHERE dia BETWEEN %s AND %s {cl_sql}""", (desde, hasta) + cl_par)
    vistas, pedidos = cur.fetchone()
    cur.execute(f"""SELECT SUM(segundos) FROM trafico_tiempo WHERE dia BETWEEN %s AND %s {cl_sql}
                    GROUP BY visitante""", (desde, hasta) + cl_par)
    tiempo = _mediana([r[0] for r in cur.fetchall()])
    return {"vistas": vistas or 0, "pedidos": pedidos or 0, "tiempo": tiempo,
            "conversion": (100.0 * pedidos / vistas) if vistas else 0.0}


def _cambio(actual, antes, puntos=False):
    """Texto y dirección del cambio contra el período anterior."""
    if puntos:
        dif = actual - antes
        if abs(dif) < 0.05:
            return {"txt": "igual", "dir": "igual"}
        return {"txt": f"{'+' if dif > 0 else '−'}{abs(dif):.1f} pts", "dir": "sube" if dif > 0 else "baja"}
    if not antes:
        return {"txt": "nuevo" if actual else "—", "dir": "igual"}
    pct = 100.0 * (actual - antes) / antes
    if abs(pct) < 0.5:
        return {"txt": "igual", "dir": "igual"}
    return {"txt": f"{'+' if pct > 0 else '−'}{abs(pct):.0f}%", "dir": "sube" if pct > 0 else "baja"}


TEXTO_EVENTO = {"vista": "Entró a la tienda", "carrito": "Agregó al carrito", "checkout": "Empezó a pedir",
                "pedido": "Hizo el pedido", "mipedido": "Revisó su pedido", "finca": "Reservó visita a la finca"}


def _recorrido(cur, cliente_id, desde, hasta):
    """Lo que hizo un cliente, día por día: entradas, productos, búsquedas y tiempo."""
    cur.execute("""SELECT dia, creado, evento, fuente, campana, aparato, sistema FROM trafico_web
                   WHERE cliente_id = %s AND dia BETWEEN %s AND %s
                   ORDER BY creado, ARRAY_POSITION(ARRAY['vista','mipedido','carrito','checkout','pedido','finca']::varchar[], evento)""",
                (cliente_id, desde, hasta))
    dias = {}
    for dia, creado, evento, fuente, campana, aparato, sistema in cur.fetchall():
        d = dias.setdefault(dia, {"dia": dia, "eventos": [], "agrego": [], "abrio": [], "busco": [], "segundos": 0})
        origen = " · ".join(x for x in ((fuente or "").capitalize(), campana or "") if x)
        d["eventos"].append({"hora": _cuando(creado).split(" · ")[-1], "texto": TEXTO_EVENTO.get(evento, evento),
                             "detalle": (f"desde {origen}" if evento == "vista" and origen else "") +
                                        (f" · {aparato} {sistema}" if evento == "vista" and aparato else "")})
    if not dias:
        return []
    cur.execute("""SELECT DISTINCT visitante FROM trafico_web WHERE cliente_id = %s""", (cliente_id,))
    vis = [r[0] for r in cur.fetchall()]
    cur.execute("""SELECT t.dia, t.accion, p.nombre FROM trafico_productos t JOIN productos p ON p.id = t.producto_id
                   WHERE t.visitante = ANY(%s) AND t.dia BETWEEN %s AND %s ORDER BY p.nombre""", (vis, desde, hasta))
    for dia, accion, nombre in cur.fetchall():
        if dia in dias:
            dias[dia]["agrego" if accion == "agregar" else "abrio"].append(nombre)
    cur.execute("""SELECT dia, texto, resultados FROM trafico_busquedas
                   WHERE visitante = ANY(%s) AND dia BETWEEN %s AND %s""", (vis, desde, hasta))
    for dia, texto, n in cur.fetchall():
        if dia in dias:
            dias[dia]["busco"].append(texto + (" (no lo tenemos)" if not n else ""))
    cur.execute("""SELECT dia, SUM(segundos) FROM trafico_tiempo
                   WHERE visitante = ANY(%s) AND dia BETWEEN %s AND %s GROUP BY dia""", (vis, desde, hasta))
    for dia, seg in cur.fetchall():
        if dia in dias:
            dias[dia]["segundos"] = seg
    salida = []
    for dia in sorted(dias, reverse=True):
        d = dias[dia]
        d["fecha"] = f"{DIAS_SEMANA[dia.weekday()]} {dia.day:02d}/{dia.month:02d}"
        d["tiempo"] = _duracion(d["segundos"]) if d["segundos"] else ""
        d["abrio"] = [x for x in d["abrio"] if x not in d["agrego"]]
        salida.append(d)
    return salida


ESTADO_PEDIDO = {"Pendiente": "En preparación", "Resuelto": "Entregado", "Rechazado": "Cancelado"}


def _colones(x):
    return "₡" + f"{float(x or 0):,.0f}".replace(",", ".")


def _historial(cur, cliente_id):
    """Todas sus compras (de siempre, no solo del período): resumen, lo que más compra y sus pedidos."""
    cur.execute("""SELECT COUNT(*), COALESCE(SUM(total), 0), MIN(fecha_venta), MAX(fecha_venta)
                   FROM ventas WHERE cliente_id = %s AND COALESCE(estado, '') <> 'Anulado'""", (cliente_id,))
    n, total, primera, ultima = cur.fetchone()
    cada = ""
    if n and n > 1 and primera and ultima:
        dias = (ultima - primera).days / (n - 1)
        cada = f"cada {round(dias)} días" if dias >= 1 else "varias veces por día"
    cur.execute("""SELECT p.nombre, COUNT(DISTINCT v.id) FROM ventas v
                   JOIN ventas_detalle d ON d.venta_id = v.id JOIN productos p ON p.id = d.producto_id
                   WHERE v.cliente_id = %s AND COALESCE(v.estado, '') <> 'Anulado' AND p.id <> 118
                   GROUP BY p.nombre ORDER BY 2 DESC, 1 LIMIT 6""", (cliente_id,))
    favoritos = [{"nombre": r[0], "veces": r[1]} for r in cur.fetchall()]
    cur.execute("""SELECT id, creado, total_estimado, estado, COALESCE(entrega, 'domicilio'), COALESCE(notas, '')
                   FROM pedidos WHERE cliente_id = %s ORDER BY creado DESC NULLS LAST, id DESC LIMIT 12""", (cliente_id,))
    pedidos = [{"id": r[0], "fecha": _cuando(r[1]) if r[1] else "", "total": _colones(r[2]),
                "estado": ESTADO_PEDIDO.get(r[3], r[3] or ""), "cancelado": r[3] == "Rechazado",
                "entrega": {"feria": "Feria", "directa": "Directa"}.get(r[4], "Domicilio"),
                "origen": "WhatsApp" if "Carrito de WhatsApp" in r[5] else "Tienda"} for r in cur.fetchall()]
    return {"compras": n or 0, "total": _colones(total), "promedio": _colones((total or 0) / n) if n else "—",
            "primera": primera.strftime("%d/%m/%Y") if primera else "—",
            "ultima": primera and ultima.strftime("%d/%m/%Y") or "—", "cada": cada,
            "favoritos": favoritos, "pedidos": pedidos}


def datos(desde, hasta, agrupar, segmento="", cliente_id=None):
    rango = (desde, hasta)
    # Filtros del detalle: segmento ("solo los que pidieron"...) y/o un cliente
    conds, f_par = [], ()
    if segmento in NOMBRE_MOTIVO:
        conds.append(f"visitante IN (SELECT visitante FROM ({SQL_MOTIVOS}) m WHERE motivo = %s)")
        f_par += (desde, hasta, segmento)
    else:
        segmento = ""
    if cliente_id:
        conds.append("visitante IN (SELECT visitante FROM trafico_web WHERE cliente_id = %s)")
        f_par += (cliente_id,)
    f_sql = "".join(" AND " + c for c in conds)
    ft_sql = "".join(" AND t." + c for c in conds)

    with obtener_conexion() as conn:
        cur = conn.cursor()

        # ── Cifras principales y comparación con el período anterior
        #    (de todos, o solo del cliente elegido)
        cl_sql, cl_par = ("", ())
        if cliente_id:
            cl_sql = " AND visitante IN (SELECT visitante FROM trafico_web WHERE cliente_id = %s)"
            cl_par = (cliente_id,)
        actual = _resumen_basico(cur, desde, hasta, cl_sql, cl_par)
        largo = (hasta - desde).days + 1
        antes = _resumen_basico(cur, desde - timedelta(days=largo), desde - timedelta(days=1), cl_sql, cl_par)
        kpis = {
            "vistas": {"valor": actual["vistas"], "cambio": _cambio(actual["vistas"], antes["vistas"])},
            "pedidos": {"valor": actual["pedidos"], "cambio": _cambio(actual["pedidos"], antes["pedidos"])},
            "conversion": {"valor": f"{actual['conversion']:.1f}%",
                           "cambio": _cambio(actual["conversion"], antes["conversion"], puntos=True)},
            "tiempo": {"valor": _duracion(actual["tiempo"]) if actual["tiempo"] else "—",
                       "cambio": _cambio(actual["tiempo"], antes["tiempo"])},
        }

        # ── Embudo
        cur.execute(f"""SELECT evento, COUNT(DISTINCT visitante) FROM trafico_web
                        WHERE dia BETWEEN %s AND %s {cl_sql} GROUP BY evento""", rango + cl_par)
        totales = {e: 0 for e in EVENTOS}
        totales.update({r[0]: r[1] for r in cur.fetchall()})

        # ── Qué vinieron a hacer
        sql_mot = SQL_MOTIVOS.replace("GROUP BY visitante", cl_sql + " GROUP BY visitante")
        cur.execute(f"SELECT motivo, COUNT(*) FROM ({sql_mot}) m GROUP BY motivo", rango + cl_par)
        conteo = {r[0]: r[1] for r in cur.fetchall()}
        total_m = sum(conteo.values())
        motivos = [{"clave": c, "texto": t, "ayuda": a, "n": conteo.get(c, 0),
                    "pct": round(100.0 * conteo.get(c, 0) / total_m) if total_m else 0} for c, t, a in MOTIVOS]

        # ── Desde aquí, todo respeta el segmento elegido
        if agrupar == "hora":
            cur.execute(f"""SELECT date_trunc('hour', creado),
                                   COUNT(DISTINCT visitante) FILTER (WHERE evento = 'vista'),
                                   COUNT(DISTINCT visitante) FILTER (WHERE evento = 'carrito'),
                                   COUNT(DISTINCT visitante) FILTER (WHERE evento = 'pedido')
                            FROM trafico_web WHERE dia BETWEEN %s AND %s {f_sql} GROUP BY 1""", rango + f_par)
        else:
            trunc = {"dia": "day", "semana": "week", "mes": "month"}[agrupar]
            cur.execute(f"""SELECT date_trunc('{trunc}', dia)::date,
                                   COUNT(DISTINCT visitante) FILTER (WHERE evento = 'vista'),
                                   COUNT(DISTINCT visitante) FILTER (WHERE evento = 'carrito'),
                                   COUNT(DISTINCT visitante) FILTER (WHERE evento = 'pedido')
                            FROM trafico_web WHERE dia BETWEEN %s AND %s {f_sql} GROUP BY 1""", rango + f_par)
        por_periodo = {r[0]: r[1:] for r in cur.fetchall()}

        cur.execute(f"""WITH v AS (SELECT DISTINCT visitante FROM trafico_web
                                   WHERE evento = 'vista' AND dia BETWEEN %s AND %s {f_sql}),
                             p AS (SELECT t.visitante, MIN(t.dia) AS primera FROM trafico_web t
                                   JOIN v ON v.visitante = t.visitante GROUP BY t.visitante)
                        SELECT COUNT(*) FILTER (WHERE primera >= %s), COUNT(*) FILTER (WHERE primera < %s) FROM p""",
                    rango + f_par + (desde, desde))
        nuevos, volvieron = cur.fetchone()

        cur.execute(f"""SELECT COALESCE(aparato, 'computadora'), COALESCE(sistema, 'Otro'), COUNT(DISTINCT visitante)
                        FROM trafico_web WHERE evento = 'vista' AND dia BETWEEN %s AND %s {f_sql}
                        GROUP BY 1, 2 ORDER BY 3 DESC""", rango + f_par)
        aparatos = [{"aparato": r[0], "sistema": r[1], "n": r[2]} for r in cur.fetchall()]
        total_ap = sum(a["n"] for a in aparatos)
        for a in aparatos:
            a["pct"] = round(100.0 * a["n"] / total_ap) if total_ap else 0

        cur.execute(f"""SELECT hora, COUNT(*) FROM trafico_web
                        WHERE evento = 'vista' AND hora IS NOT NULL AND dia BETWEEN %s AND %s {f_sql}
                        GROUP BY hora""", rango + f_par)
        horas = {r[0]: r[1] for r in cur.fetchall()}
        cur.execute(f"""SELECT EXTRACT(ISODOW FROM dia)::int, COUNT(*) FROM trafico_web
                        WHERE evento = 'vista' AND dia BETWEEN %s AND %s {f_sql} GROUP BY 1""", rango + f_par)
        dias_sem = {r[0]: r[1] for r in cur.fetchall()}

        cur.execute(f"""SELECT COALESCE(fuente, 'directo'), COALESCE(campana, ''),
                               COUNT(DISTINCT visitante) FILTER (WHERE evento = 'vista'),
                               COUNT(DISTINCT visitante) FILTER (WHERE evento = 'carrito'),
                               COUNT(DISTINCT visitante) FILTER (WHERE evento = 'pedido')
                        FROM trafico_web WHERE dia BETWEEN %s AND %s {f_sql}
                        GROUP BY 1, 2 ORDER BY 3 DESC, 5 DESC LIMIT 30""", rango + f_par)
        fuentes = [{"fuente": r[0], "campana": r[1], "vistas": r[2], "carrito": r[3], "pedidos": r[4],
                    "conv": f"{100.0 * r[4] / r[2]:.0f}%" if r[2] else "—"} for r in cur.fetchall()]

        cur.execute(f"""SELECT p.nombre,
                               COUNT(DISTINCT t.visitante) FILTER (WHERE t.accion = 'ver'),
                               COUNT(DISTINCT t.visitante) FILTER (WHERE t.accion = 'agregar')
                        FROM trafico_productos t JOIN productos p ON p.id = t.producto_id
                        WHERE t.dia BETWEEN %s AND %s {ft_sql}
                        GROUP BY p.nombre ORDER BY 3 DESC, 2 DESC LIMIT 15""", rango + f_par)
        productos = [{"nombre": r[0], "ver": r[1], "agregar": r[2]} for r in cur.fetchall()]

        cur.execute(f"""SELECT texto, COUNT(DISTINCT visitante), MIN(resultados) FROM trafico_busquedas
                        WHERE dia BETWEEN %s AND %s {f_sql} GROUP BY texto
                        ORDER BY (MIN(resultados) = 0) DESC, 2 DESC LIMIT 20""", rango + f_par)
        busquedas = [{"texto": r[0], "veces": r[1], "sin_resultados": r[2] == 0} for r in cur.fetchall()]

        # ── Tiempo en la tienda
        cur.execute(f"""SELECT t.visitante, SUM(t.segundos), COALESCE(m.motivo, 'miro')
                        FROM trafico_tiempo t LEFT JOIN ({SQL_MOTIVOS}) m ON m.visitante = t.visitante
                        WHERE t.dia BETWEEN %s AND %s {ft_sql}
                        GROUP BY t.visitante, m.motivo""", rango + rango + f_par)
        filas_t = cur.fetchall()
        seg = [r[1] for r in filas_t]
        tiempo = {
            "tipico": _duracion(_mediana(seg)) if seg else "—",
            "grupos": [sum(1 for x in seg if a <= x < b) for a, b, _ in TIEMPOS],
            "etiquetas": [t[2] for t in TIEMPOS],
            "pidieron": _duracion(_mediana([r[1] for r in filas_t if r[2] == "pidio"])) if any(r[2] == "pidio" for r in filas_t) else "—",
            "no_pidieron": _duracion(_mediana([r[1] for r in filas_t if r[2] != "pidio"])) if any(r[2] != "pidio" for r in filas_t) else "—",
        }

        # ── Clientes conocidos
        cur.execute(f"""SELECT c.id, c.nombre,
                               COUNT(DISTINCT t.dia) FILTER (WHERE t.evento = 'vista'),
                               MAX(t.creado),
                               BOOL_OR(t.evento = 'carrito'), BOOL_OR(t.evento = 'pedido')
                        FROM trafico_web t JOIN clientes c ON c.id = t.cliente_id
                        WHERE t.dia BETWEEN %s AND %s {ft_sql}
                        GROUP BY c.id, c.nombre
                        ORDER BY (BOOL_OR(t.evento = 'carrito') AND NOT BOOL_OR(t.evento = 'pedido')) DESC,
                                 MAX(t.creado) DESC LIMIT 60""", rango + f_par)
        clientes = [{"id": r[0], "nombre": r[1], "dias": r[2], "ultima": _cuando(r[3]),
                     "carrito": r[4], "pedido": r[5]} for r in cur.fetchall()]
        cur.execute(f"""SELECT COUNT(DISTINCT visitante) FROM trafico_web
                        WHERE evento = 'vista' AND cliente_id IS NULL AND dia BETWEEN %s AND %s {f_sql}""",
                    rango + f_par)
        anonimos = cur.fetchone()[0]
        cur.execute("""SELECT DISTINCT c.id, c.nombre FROM trafico_web t JOIN clientes c ON c.id = t.cliente_id
                       WHERE t.dia BETWEEN %s AND %s ORDER BY c.nombre""", rango)
        lista_clientes = [{"id": r[0], "nombre": r[1]} for r in cur.fetchall()]
        cliente = None
        if cliente_id:
            cur.execute("SELECT nombre FROM clientes WHERE id = %s", (cliente_id,))
            fila = cur.fetchone()
            cliente = {"id": cliente_id, "nombre": fila[0] if fila else "Cliente",
                       "recorrido": _recorrido(cur, cliente_id, desde, hasta),
                       "historial": _historial(cur, cliente_id)}
        cur.execute(f"SELECT {HOY_CR}")
        ahora = cur.fetchone()[0]

    # ── Serie del gráfico (los períodos sin visitas también salen, en cero)
    etiquetas, vistas, carrito, pedidos = [], [], [], []
    if agrupar == "hora":
        p = datetime.combine(desde, datetime.min.time())
        fin = min(datetime.combine(hasta, datetime.min.time()) + timedelta(hours=23), ahora.replace(minute=0, second=0, microsecond=0))
        varios = desde != hasta
    else:
        p, fin, varios = _inicio(desde, agrupar), hasta, False
    while p <= fin:
        v, c, pe = por_periodo.get(p, (0, 0, 0))
        etiquetas.append(_etiqueta(p, agrupar, varios))
        vistas.append(v)
        carrito.append(c)
        pedidos.append(pe)
        p = _siguiente(p, agrupar)

    embudo = []
    base = totales["vista"] or 0
    anterior = None
    for clave, texto in (("vista", "Entraron a la tienda"), ("carrito", "Agregaron al carrito"),
                         ("checkout", "Empezaron a pedir"), ("pedido", "Hicieron pedido")):
        n = totales[clave]
        embudo.append({"texto": texto, "n": n, "pct": round(100.0 * n / base) if base else 0,
                       "paso": (f"{round(100.0 * n / anterior)}% del paso anterior" if anterior else "")})
        anterior = n or None

    return {
        "kpis": kpis, "embudo": embudo, "motivos": motivos, "segmento": segmento, "cliente": cliente, "lista_clientes": lista_clientes,
        "segmento_nombre": NOMBRE_MOTIVO.get(segmento, ""),
        "nuevos": nuevos, "volvieron": volvieron,
        "serie": {"etiquetas": etiquetas, "vistas": vistas, "carrito": carrito, "pedidos": pedidos},
        "horas": {"etiquetas": [_hora_txt(h) for h in range(24)], "valores": [horas.get(h, 0) for h in range(24)]},
        "dias_semana": {"etiquetas": DIAS_SEMANA, "valores": [dias_sem.get(i, 0) for i in range(1, 8)]},
        "aparatos": aparatos, "fuentes": fuentes, "productos": productos, "busquedas": busquedas,
        "tiempo": tiempo, "clientes": clientes, "anonimos": anonimos,
    }


@trafico_bp.route("/ventas/visitas-tienda/no-contar/<int:cliente_id>", methods=["POST"])
def no_contar_cliente(cliente_id):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO trafico_excluir (cliente_id) VALUES (%s) ON CONFLICT DO NOTHING", (cliente_id,))
        limpiar_excluidos(cur)
        conn.commit()
    return redirect(request.referrer or "/ventas/visitas-tienda")


@trafico_bp.route("/ventas/visitas-tienda/contar/<int:cliente_id>", methods=["POST"])
def contar_cliente(cliente_id):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM trafico_excluir WHERE cliente_id = %s", (cliente_id,))
        conn.commit()
    return redirect(request.referrer or "/ventas/visitas-tienda")


@trafico_bp.route("/ventas/visitas-tienda")
def visitas_tienda():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT {HOY_CR}::date")
        hoy = cur.fetchone()[0]
        limpiar_excluidos(cur)          # por si un excluido entró desde otro aparato
        cur.execute("""SELECT c.id, c.nombre FROM trafico_excluir e JOIN clientes c ON c.id = e.cliente_id
                       ORDER BY c.nombre""")
        excluidos = [{"id": r[0], "nombre": r[1]} for r in cur.fetchall()]
        conn.commit()
    rapido = request.args.get("r", "")
    desde, hasta = _fecha(request.args.get("desde")), _fecha(request.args.get("hasta"))
    if rapido == "hoy":
        desde = hasta = hoy
    elif rapido == "ayer":
        desde = hasta = hoy - timedelta(days=1)
    elif rapido == "7":
        desde, hasta = hoy - timedelta(days=6), hoy
    elif rapido == "mes":
        desde, hasta = hoy.replace(day=1), hoy
    elif rapido == "90":
        desde, hasta = hoy - timedelta(days=89), hoy
    elif rapido == "30" or not (desde and hasta):
        rapido, desde, hasta = "30", hoy - timedelta(days=29), hoy
    else:
        rapido = ""
    if desde > hasta:
        desde, hasta = hasta, desde
    if (hasta - desde).days > 366:
        desde = hasta - timedelta(days=366)
    dias = (hasta - desde).days + 1
    agrupar = request.args.get("agrupar", "")
    if agrupar not in ("hora", "dia", "semana", "mes") or (agrupar == "hora" and dias > 7):
        agrupar = "hora" if dias <= 2 else ("dia" if dias <= 45 else ("semana" if dias <= 180 else "mes"))
    segmento = request.args.get("seg", "")
    try:
        cliente_id = int(request.args.get("cli") or 0) or None
    except ValueError:
        cliente_id = None
    d = datos(desde, hasta, agrupar, segmento, cliente_id)
    # Parámetros para armar los enlaces sin perder lo elegido
    base = {"desde": desde.isoformat(), "hasta": hasta.isoformat()}
    if rapido:
        base = {"r": rapido}
    def url_con(**cambios):
        """Enlace a esta misma pantalla cambiando solo lo indicado (período, agrupación o segmento)."""
        from urllib.parse import urlencode
        q = dict(base, agrupar=agrupar, seg=d["segmento"], cli=(d["cliente"] or {}).get("id"))
        if "r" in cambios or "desde" in cambios:
            q.pop("r", None), q.pop("desde", None), q.pop("hasta", None)
            q.pop("agrupar", None)                      # al cambiar el período se elige la agrupación sola
        q.update(cambios)
        return "?" + urlencode({k: v for k, v in q.items() if v})

    return render_template("visitas_tienda.html", d=d, rapido=rapido, agrupar=agrupar, dias=dias, url_con=url_con,
                           excluidos=excluidos,
                           desde=desde.isoformat(), hasta=hasta.isoformat(), base=base,
                           periodo_txt=("hoy" if rapido == "hoy" else f"{desde.strftime('%d/%m/%Y')} al {hasta.strftime('%d/%m/%Y')}"))
