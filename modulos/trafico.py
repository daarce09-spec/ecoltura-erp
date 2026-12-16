# -*- coding: utf-8 -*-
"""
Visitas a la tienda (para medir la publicidad).

La tienda manda avisos cortos a /api/visita-tienda:
  tipo "evento"   → vista (entró), carrito (primer producto), checkout (abrió "Terminar tu
                    pedido"), pedido (lo mandó), mipedido (revisó su pedido en curso),
                    finca (reservó una visita a la finca)
  tipo "producto" → abrió (ver) o agregó (agregar) un producto
  tipo "busqueda" → lo que escribió en el buscador y cuántos resultados le salieron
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
from datetime import date, timedelta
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
                CREATE TABLE IF NOT EXISTS trafico_busquedas (
                    dia         DATE        NOT NULL,
                    visitante   VARCHAR(40) NOT NULL,
                    texto       VARCHAR(60) NOT NULL,
                    resultados  INTEGER     NOT NULL DEFAULT 0,
                    PRIMARY KEY (dia, visitante, texto)
                )
            """)
            conn.commit()
    except Exception as ex:
        print("No se pudo asegurar las tablas de visitas a la tienda:", ex)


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
            if tipo == "producto":
                try:
                    pid = int(d.get("p"))
                except (TypeError, ValueError):
                    return "", 204
                accion = "agregar" if d.get("a") == "agregar" else "ver"
                cur.execute(f"""INSERT INTO trafico_productos (dia, visitante, producto_id, accion)
                                VALUES ({HOY_CR}::date, %s, %s, %s) ON CONFLICT DO NOTHING""",
                            (visitante, pid, accion))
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
    if agrupar == "semana":
        return d + timedelta(days=7)
    if agrupar == "mes":
        return (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return d + timedelta(days=1)


def _etiqueta(d, agrupar):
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


def datos(desde, hasta, agrupar):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        rango = (desde, hasta)

        cur.execute("""SELECT evento, COUNT(DISTINCT visitante) FROM trafico_web
                       WHERE dia BETWEEN %s AND %s GROUP BY evento""", rango)
        totales = {e: 0 for e in EVENTOS}
        totales.update({r[0]: r[1] for r in cur.fetchall()})

        trunc = {"dia": "day", "semana": "week", "mes": "month"}[agrupar]
        cur.execute(f"""SELECT date_trunc('{trunc}', dia)::date,
                               COUNT(DISTINCT visitante) FILTER (WHERE evento = 'vista'),
                               COUNT(DISTINCT visitante) FILTER (WHERE evento = 'carrito'),
                               COUNT(DISTINCT visitante) FILTER (WHERE evento = 'pedido')
                        FROM trafico_web WHERE dia BETWEEN %s AND %s GROUP BY 1""", rango)
        por_periodo = {r[0]: r[1:] for r in cur.fetchall()}

        # Nuevos: su primera visita (en toda la historia) cae dentro del período
        cur.execute("""WITH v AS (SELECT DISTINCT visitante FROM trafico_web
                                  WHERE evento = 'vista' AND dia BETWEEN %s AND %s),
                            p AS (SELECT t.visitante, MIN(t.dia) AS primera FROM trafico_web t
                                  JOIN v ON v.visitante = t.visitante GROUP BY t.visitante)
                       SELECT COUNT(*) FILTER (WHERE primera >= %s), COUNT(*) FILTER (WHERE primera < %s) FROM p""",
                    (desde, hasta, desde, desde))
        nuevos, volvieron = cur.fetchone()

        cur.execute("""SELECT COALESCE(aparato, 'computadora'), COALESCE(sistema, 'Otro'), COUNT(DISTINCT visitante)
                       FROM trafico_web WHERE evento = 'vista' AND dia BETWEEN %s AND %s
                       GROUP BY 1, 2 ORDER BY 3 DESC""", rango)
        aparatos = [{"aparato": r[0], "sistema": r[1], "n": r[2]} for r in cur.fetchall()]

        cur.execute("""SELECT hora, COUNT(*) FROM trafico_web
                       WHERE evento = 'vista' AND hora IS NOT NULL AND dia BETWEEN %s AND %s
                       GROUP BY hora""", rango)
        horas = {r[0]: r[1] for r in cur.fetchall()}
        cur.execute("""SELECT EXTRACT(ISODOW FROM dia)::int, COUNT(*) FROM trafico_web
                       WHERE evento = 'vista' AND dia BETWEEN %s AND %s GROUP BY 1""", rango)
        dias_sem = {r[0]: r[1] for r in cur.fetchall()}

        cur.execute("""SELECT COALESCE(fuente, 'directo'), COALESCE(campana, ''),
                              COUNT(DISTINCT visitante) FILTER (WHERE evento = 'vista'),
                              COUNT(DISTINCT visitante) FILTER (WHERE evento = 'carrito'),
                              COUNT(DISTINCT visitante) FILTER (WHERE evento = 'pedido')
                       FROM trafico_web WHERE dia BETWEEN %s AND %s
                       GROUP BY 1, 2 ORDER BY 3 DESC, 5 DESC LIMIT 30""", rango)
        fuentes = [{"fuente": r[0], "campana": r[1], "vistas": r[2], "carrito": r[3], "pedidos": r[4]}
                   for r in cur.fetchall()]

        cur.execute("""SELECT p.nombre,
                              COUNT(DISTINCT t.visitante) FILTER (WHERE t.accion = 'ver'),
                              COUNT(DISTINCT t.visitante) FILTER (WHERE t.accion = 'agregar')
                       FROM trafico_productos t JOIN productos p ON p.id = t.producto_id
                       WHERE t.dia BETWEEN %s AND %s
                       GROUP BY p.nombre ORDER BY 3 DESC, 2 DESC LIMIT 15""", rango)
        productos = [{"nombre": r[0], "ver": r[1], "agregar": r[2]} for r in cur.fetchall()]

        cur.execute("""SELECT texto, COUNT(DISTINCT visitante), MIN(resultados) FROM trafico_busquedas
                       WHERE dia BETWEEN %s AND %s GROUP BY texto
                       ORDER BY (MIN(resultados) = 0) DESC, 2 DESC LIMIT 20""", rango)
        busquedas = [{"texto": r[0], "veces": r[1], "sin_resultados": r[2] == 0} for r in cur.fetchall()]

        cur.execute("""SELECT c.id, c.nombre,
                              COUNT(DISTINCT t.dia) FILTER (WHERE t.evento = 'vista'),
                              MAX(t.creado),
                              BOOL_OR(t.evento = 'carrito'), BOOL_OR(t.evento = 'pedido')
                       FROM trafico_web t JOIN clientes c ON c.id = t.cliente_id
                       WHERE t.dia BETWEEN %s AND %s
                       GROUP BY c.id, c.nombre
                       ORDER BY (BOOL_OR(t.evento = 'carrito') AND NOT BOOL_OR(t.evento = 'pedido')) DESC,
                                MAX(t.creado) DESC LIMIT 60""", rango)
        clientes = [{"id": r[0], "nombre": r[1], "dias": r[2], "ultima": _cuando(r[3]),
                     "carrito": r[4], "pedido": r[5]} for r in cur.fetchall()]
        cur.execute("""SELECT COUNT(DISTINCT visitante) FROM trafico_web
                       WHERE evento = 'vista' AND cliente_id IS NULL AND dia BETWEEN %s AND %s""", rango)
        anonimos = cur.fetchone()[0]

        # Qué vino a hacer cada persona (lo más importante que hizo en el período)
        cur.execute("""SELECT BOOL_OR(evento = 'pedido'), BOOL_OR(evento = 'checkout'), BOOL_OR(evento = 'carrito'),
                              BOOL_OR(evento = 'mipedido'), BOOL_OR(evento = 'finca')
                       FROM trafico_web WHERE dia BETWEEN %s AND %s GROUP BY visitante""", rango)
        motivos = {"pidio": 0, "no_termino": 0, "carrito": 0, "mipedido": 0, "finca": 0, "miro": 0}
        for pidio, checkout, carrito, mipedido, finca in cur.fetchall():
            if pidio:
                motivos["pidio"] += 1
            elif checkout:
                motivos["no_termino"] += 1
            elif carrito:
                motivos["carrito"] += 1
            elif finca:
                motivos["finca"] += 1
            elif mipedido:
                motivos["mipedido"] += 1
            else:
                motivos["miro"] += 1

    etiquetas, vistas, carrito, pedidos = [], [], [], []
    p = _inicio(desde, agrupar)
    while p <= hasta:                                 # períodos sin visitas también salen (en cero)
        v, c, pe = por_periodo.get(p, (0, 0, 0))
        etiquetas.append(_etiqueta(p, agrupar))
        vistas.append(v)
        carrito.append(c)
        pedidos.append(pe)
        p = _siguiente(p, agrupar)
    return {
        "totales": totales, "nuevos": nuevos, "volvieron": volvieron,
        "serie": {"etiquetas": etiquetas, "vistas": vistas, "carrito": carrito, "pedidos": pedidos},
        "horas": [horas.get(h, 0) for h in range(24)],
        "dias_semana": {"etiquetas": DIAS_SEMANA, "valores": [dias_sem.get(i, 0) for i in range(1, 8)]},
        "aparatos": aparatos, "fuentes": fuentes, "productos": productos, "busquedas": busquedas,
        "clientes": clientes, "anonimos": anonimos, "motivos": motivos,
    }


@trafico_bp.route("/ventas/visitas-tienda")
def visitas_tienda():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT {HOY_CR}::date")
        hoy = cur.fetchone()[0]
    rapido = request.args.get("r", "")
    desde, hasta = _fecha(request.args.get("desde")), _fecha(request.args.get("hasta"))
    if rapido == "hoy":
        desde = hasta = hoy
    elif rapido == "7":
        desde, hasta = hoy - timedelta(days=6), hoy
    elif rapido == "mes":
        desde, hasta = hoy.replace(day=1), hoy
    elif rapido == "90":
        desde, hasta = hoy - timedelta(days=89), hoy
    elif not (desde and hasta):
        rapido, desde, hasta = "30", hoy - timedelta(days=29), hoy
    if desde > hasta:
        desde, hasta = hasta, desde
    if (hasta - desde).days > 366:
        desde = hasta - timedelta(days=366)
    agrupar = request.args.get("agrupar", "")
    if agrupar not in ("dia", "semana", "mes"):
        dias = (hasta - desde).days + 1
        agrupar = "dia" if dias <= 45 else ("semana" if dias <= 180 else "mes")
    d = datos(desde, hasta, agrupar)
    vistas = d["totales"]["vista"] or 0

    def pct(n):
        return f"{(100.0 * n / vistas):.0f}%" if vistas else "—"

    return render_template("visitas_tienda.html", d=d, rapido=rapido, agrupar=agrupar,
                           desde=desde.isoformat(), hasta=hasta.isoformat(), pct=pct)
