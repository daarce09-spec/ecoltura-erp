# -*- coding: utf-8 -*-
"""
Visitas a la tienda (para medir la publicidad).

La tienda manda un aviso corto a /api/visita-tienda cuando alguien:
  vista    → entra a la página
  carrito  → agrega el primer producto
  checkout → abre "Terminar tu pedido"
  pedido   → manda un pedido
Cada visitante es un código al azar guardado en su navegador (no se guarda IP, nombre ni
celular). Se cuenta una vez por visitante, por día y por evento.

De dónde viene ("fuente"): la etiqueta utm_source del enlace del anuncio
(www.ecoltura.com/?utm_source=instagram&utm_campaign=navidad) o, si no trae, la página
de donde llegó (Instagram, Facebook, Google, WhatsApp) o "directo".

Pantalla en el Admin: /ventas/visitas-tienda
"""
import re
from datetime import date, timedelta
from flask import Blueprint, request, jsonify, render_template
from db.conexion import obtener_conexion

trafico_bp = Blueprint("trafico_bp", __name__)

EVENTOS = ("vista", "carrito", "checkout", "pedido")
_LIMPIO = re.compile(r"[^a-z0-9_\-. ]+")
_BOTS = re.compile(r"bot|crawl|spider|slurp|facebookexternalhit|preview|headless|lighthouse", re.I)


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
            conn.commit()
    except Exception as ex:
        print("No se pudo asegurar la tabla trafico_web:", ex)


asegurar_tabla()


def _limpio(valor, largo):
    return _LIMPIO.sub("", str(valor or "").strip().lower())[:largo]


@trafico_bp.route("/api/visita-tienda", methods=["POST"])
def registrar():
    """Aviso de la tienda. Nunca falla hacia el cliente (siempre 204)."""
    if _BOTS.search(request.headers.get("User-Agent", "")):
        return "", 204
    d = request.get_json(silent=True) or {}
    visitante = _limpio(d.get("v"), 40)
    evento = _limpio(d.get("e"), 12)
    if len(visitante) < 8 or evento not in EVENTOS:
        return "", 204
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            cur.execute("""INSERT INTO trafico_web (dia, visitante, evento, fuente, campana)
                           VALUES ((NOW() AT TIME ZONE 'America/Costa_Rica')::date, %s, %s, %s, %s)
                           ON CONFLICT DO NOTHING""",
                        (visitante, evento, _limpio(d.get("f"), 40) or "directo", _limpio(d.get("c"), 60) or None))
            conn.commit()
    except Exception as ex:
        print("Visitas tienda: no se pudo guardar:", ex)
    return "", 204


def _resumen(desde, hasta):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT evento, COUNT(DISTINCT visitante) FROM trafico_web
                       WHERE dia BETWEEN %s AND %s GROUP BY evento""", (desde, hasta))
        totales = {e: 0 for e in EVENTOS}
        totales.update({r[0]: r[1] for r in cur.fetchall()})
        cur.execute("""SELECT dia,
                              COUNT(DISTINCT visitante) FILTER (WHERE evento = 'vista'),
                              COUNT(DISTINCT visitante) FILTER (WHERE evento = 'pedido')
                       FROM trafico_web WHERE dia BETWEEN %s AND %s
                       GROUP BY dia ORDER BY dia""", (desde, hasta))
        por_dia = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        cur.execute("""SELECT COALESCE(fuente, 'directo'), COALESCE(campana, ''),
                              COUNT(DISTINCT visitante) FILTER (WHERE evento = 'vista'),
                              COUNT(DISTINCT visitante) FILTER (WHERE evento = 'carrito'),
                              COUNT(DISTINCT visitante) FILTER (WHERE evento = 'pedido')
                       FROM trafico_web WHERE dia BETWEEN %s AND %s
                       GROUP BY 1, 2 ORDER BY 3 DESC, 5 DESC LIMIT 30""", (desde, hasta))
        fuentes = [{"fuente": r[0], "campana": r[1], "vistas": r[2], "carrito": r[3], "pedidos": r[4]}
                   for r in cur.fetchall()]
    dias, vistas, pedidos = [], [], []
    d = desde
    while d <= hasta:                                 # días sin visitas también salen (en cero)
        v, p = por_dia.get(d, (0, 0))
        dias.append(d.strftime("%d/%m"))
        vistas.append(v)
        pedidos.append(p)
        d += timedelta(days=1)
    return totales, {"dias": dias, "vistas": vistas, "pedidos": pedidos}, fuentes


@trafico_bp.route("/ventas/visitas-tienda")
def visitas_tienda():
    try:
        dias = int(request.args.get("dias", 30))
    except ValueError:
        dias = 30
    dias = dias if dias in (7, 30, 90) else 30
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT (NOW() AT TIME ZONE 'America/Costa_Rica')::date")
        hoy = cur.fetchone()[0]
    desde = hoy - timedelta(days=dias - 1)
    totales, serie, fuentes = _resumen(desde, hoy)
    vistas = totales["vista"] or 0

    def pct(n):
        return f"{(100.0 * n / vistas):.1f}%" if vistas else "—"

    return render_template("visitas_tienda.html", dias=dias, totales=totales, serie=serie,
                           fuentes=fuentes, pct_carrito=pct(totales["carrito"]),
                           pct_checkout=pct(totales["checkout"]), pct_pedido=pct(totales["pedido"]))
