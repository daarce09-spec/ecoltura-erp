import math
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
import psycopg2
from db.conexion import obtener_conexion
from modulos.categorias import asegurar_categorias, limpiar_categoria

productos_bp = Blueprint("productos_bp", __name__)

asegurar_categorias()


# Columna "destacado": los productos marcados salen primero en el carrusel de la tienda
def _asegurar_destacado():
    try:
        conn = obtener_conexion()
        cur = conn.cursor()
        cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS destacado BOOLEAN DEFAULT FALSE")
        # Producto de agricultura regenerativa: lleva el sello en la foto de la tienda
        cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS regenerativo BOOLEAN DEFAULT FALSE")
        # Precio: la columna "precio" sigue siendo lo que paga el cliente (CON IVA), así la tienda
        # no cambia. En pantalla se trabaja con el precio SIN IVA y el % de IVA de cada producto.
        cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS iva_pct NUMERIC(5,2) NOT NULL DEFAULT 13")
        # Costo escrito a mano (solo se usa si el producto no tiene compras registradas) y margen sobre el costo
        cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS costo_manual NUMERIC(14,2)")
        cur.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS margen_pct NUMERIC(7,2)")
        conn.commit()
        cur.close()
        conn.close()
    except Exception as ex:
        print("No se pudo asegurar la columna destacado:", ex)

_asegurar_destacado()

IVA_DEFECTO = 13.0
REDONDEOS = (0, 10, 50, 100)


def _numero(valor):
    """Número del formulario (acepta coma decimal) o None si viene vacío o inválido."""
    try:
        x = float(str(valor).replace(",", ".").strip())
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _leer_iva(form, sufijo=""):
    """% de IVA del formulario: una de las tarifas de la lista, u "otro" con el número escrito."""
    sel = (form.get("iva_sel" + sufijo) or "").strip()
    iva = _numero(form.get("iva_otro" + sufijo) if sel == "otro" else sel)
    return iva if iva is not None and 0 <= iva <= 100 else IVA_DEFECTO


def es_gramo(unidad):
    """Productos por peso: su precio y su costo se guardan POR GRAMO (la tienda multiplica por los gramos)."""
    return (unidad or "").strip().lower() in ("gramo", "gramos")


UNIDADES_KG = ("kg", "kgs", "kilo", "kilos", "kilogramo", "kilogramos")


def es_kg(unidad):
    return (unidad or "").strip().lower().rstrip(".") in UNIDADES_KG


def normalizar_peso(cur, pid=None):
    """Productos con pesos (botones 500 g / 1 kg en la tienda) se venden POR GRAMO.
    Si su unidad dice kg / kilo, el precio y el costo están por kg: se pasan a gramo (÷1000).
    Devuelve cuántos productos convirtió."""
    filtro = "AND p.id = %s" if pid else ""
    cur.execute(f"""SELECT p.id, p.unidad FROM productos p
                    WHERE EXISTS (SELECT 1 FROM producto_pesos w WHERE w.producto_id = p.id) {filtro}""",
                (pid,) if pid else ())
    ids = [r[0] for r in cur.fetchall() if es_kg(r[1])]
    for i in ids:
        cur.execute("""UPDATE productos SET unidad = 'gramo', precio = ROUND(precio / 1000.0, 4),
                              costo_manual = costo_manual / 1000.0 WHERE id = %s""", (i,))
    return len(ids)


def _normalizar_al_arrancar():
    """Una vez al arrancar: productos con pesos que quedaron con unidad kg/kilo pasan a gramo."""
    try:
        with obtener_conexion() as conn:
            cur = conn.cursor()
            n = normalizar_peso(cur)
            conn.commit()
            if n:
                print(f"Productos por peso pasados de kg a gramo: {n}")
    except Exception as ex:
        print("No se pudieron revisar los productos por peso:", ex)


_normalizar_al_arrancar()


def factor_unidad(unidad):
    """En pantalla, los productos por gramo se muestran y se escriben por kg."""
    return 1000.0 if es_gramo(unidad) else 1.0


def _leer_costeo(form, sufijo="", unidad=""):
    """(precio con IVA, iva %, costo manual o None, margen % o None) del formulario.
    Para productos por gramo, lo escrito viene por kg y se guarda por gramo."""
    f = factor_unidad(unidad)
    iva = _leer_iva(form, sufijo)
    sin_iva = max(_numero(form.get("precio_siniva" + sufijo)) or 0.0, 0) / f
    con_iva = sin_iva * (1 + iva / 100)
    precio = round(con_iva, 4) if f > 1 else float(round(con_iva))
    costo = _numero(form.get("costo_manual" + sufijo))
    costo = costo / f if costo and costo > 0 else None
    margen = _numero(form.get("margen" + sufijo))
    return precio, iva, costo, margen


def redondear(valor, paso):
    return float(round(valor / paso) * paso) if paso else float(round(valor))


def costos_actuales(cur):
    """{producto_id: (costo, origen)}: promedio de compras si hay, si no el costo manual."""
    from modulos.compras import costos_promedio
    try:
        cur.execute("SAVEPOINT cst")
        promedio = costos_promedio(cur)
        cur.execute("RELEASE SAVEPOINT cst")
    except Exception as ex:
        print("No se pudieron leer los costos de compras:", ex)
        cur.execute("ROLLBACK TO SAVEPOINT cst")
        promedio = {}
    cur.execute("SELECT id, costo_manual FROM productos WHERE costo_manual IS NOT NULL")
    costos = {pid: (float(c), "manual") for pid, c in cur.fetchall()}
    costos.update({pid: (c, "compras") for pid, c in promedio.items()})
    return costos


def precio_sugerido(costo, margen, iva, paso=50, factor=1.0):
    """(sin IVA, con IVA) sugeridos: costo + margen sobre el costo, más IVA, redondeado.
    factor=1000 en productos por gramo: se redondea el precio por kg y se devuelve por gramo."""
    if not costo or margen is None:
        return None, None
    total = redondear(costo * factor * (1 + margen / 100) * (1 + iva / 100), paso) / factor
    return total / (1 + iva / 100), round(total, 4)


def precios_pendientes(cur, paso=50):
    """Cuántos productos con costo y margen tienen un precio distinto al sugerido (para el Inicio)."""
    costos = costos_actuales(cur)
    cur.execute("SELECT id, precio, COALESCE(iva_pct, 13), margen_pct, unidad FROM productos WHERE margen_pct IS NOT NULL")
    n = 0
    for pid, precio, iva, margen, unidad in cur.fetchall():
        costo = costos.get(pid, (None, None))[0]
        f = factor_unidad(unidad)
        _, total = precio_sugerido(costo, float(margen), float(iva), paso, f)
        if total and abs(total * f - float(precio or 0) * f) >= 1:
            n += 1
    return n


# Misma limpieza de categoría del lado de la base: sin espacios de más y sin distinguir mayúsculas
SQL_CAT = "LOWER(REGEXP_REPLACE(TRIM(COALESCE(categoria, '')), '\\s+', ' ', 'g'))"


def _asegurar_categoria(cur, nombre):
    """Si la categoría no está en la lista oficial, la agrega al final."""
    if not nombre:
        return
    cur.execute("SELECT 1 FROM categorias WHERE LOWER(nombre) = LOWER(%s)", (nombre,))
    if not cur.fetchone():
        cur.execute("SELECT COALESCE(MAX(orden), 0) + 1 FROM categorias")
        orden = cur.fetchone()[0]
        cur.execute("INSERT INTO categorias (nombre, orden) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (nombre, orden))


# =====================================================
# LISTAR Y AGREGAR PRODUCTOS
# =====================================================
@productos_bp.route("/productos", methods=["GET", "POST"])
def productos():
    if request.method == "POST":
        nombre    = request.form["nombre"]
        categoria = limpiar_categoria(request.form.get("categoria"))
        unidad    = request.form["unidad"]
        precio, iva, costo, margen = _leer_costeo(request.form, "", unidad)

        conn = obtener_conexion()
        cur  = conn.cursor()
        _asegurar_categoria(cur, categoria)
        cur.execute(
            """INSERT INTO productos (nombre, categoria, unidad, precio, iva_pct, costo_manual, margen_pct)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (nombre, categoria, unidad, precio, iva, costo, margen)
        )
        conn.commit()
        cur.close()
        conn.close()

        flash("✅ Producto agregado correctamente.", "success")
        return redirect(url_for("productos_bp.productos"))

    conn = obtener_conexion()
    cur  = conn.cursor()
    cur.execute(
        """SELECT id, nombre, categoria, unidad, precio, visible_web,
                  grupo_id, grupo_nombre, nombre_variante, COALESCE(destacado, FALSE),
                  COALESCE(regenerativo, FALSE), COALESCE(iva_pct, 13), margen_pct
           FROM productos ORDER BY nombre ASC"""
    )
    lista = cur.fetchall()
    costos = costos_actuales(cur)
    # Cómo se compra cada producto (lo define el dueño; se usa para revisar compras vs ventas)
    compra_cfg = {}
    try:
        cur.execute("""SELECT p.id, p.se_compra_directo, p.produccion_propia, b.nombre, COALESCE(b.unidad, ''), e.factor,
                              p.es_preparado
                       FROM productos p LEFT JOIN producto_equivalencias e ON e.producto_id = p.id
                       LEFT JOIN productos b ON b.id = e.base_id""")
        for pid, directo, finca, bnom, buni, fac, prep in cur.fetchall():
            kg = buni.strip().lower() in ("gramo", "gramos")
            como = "otro" if bnom else ("preparado" if prep else ("finca" if finca else ("directo" if directo else "")))
            compra_cfg[pid] = {"como": como, "base": bnom or "",
                               "factor": (f"{float(fac) / (1000 if kg else 1):g}" if fac is not None else "")}
    except Exception:
        conn.rollback()
    cur.execute("SELECT nombre FROM productos ORDER BY nombre")
    nombres_todos = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT nombre FROM categorias ORDER BY orden, LOWER(nombre)")
    categorias = [r[0] for r in cur.fetchall()]
    cur.close()
    conn.close()

    return render_template("productos.html", productos=lista, categorias=categorias, costos=costos,
                           compra_cfg=compra_cfg, nombres_todos=nombres_todos)


# =====================================================
# TOGGLE VISIBLE EN WEB (AJAX)
# =====================================================
@productos_bp.route("/productos/toggle-web/<int:id>", methods=["POST"])
def toggle_web(id):
    """Alterna visible_web para un producto. Retorna JSON con el nuevo estado."""
    conn = obtener_conexion()
    cur  = conn.cursor()
    cur.execute(
        "UPDATE productos SET visible_web = NOT visible_web WHERE id = %s RETURNING visible_web",
        (id,)
    )
    nuevo = cur.fetchone()[0]
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"visible_web": nuevo})


# =====================================================
# TOGGLE DESTACADO (AJAX)
# =====================================================
@productos_bp.route("/productos/toggle-destacado/<int:id>", methods=["POST"])
def toggle_destacado(id):
    """Alterna destacado: el producto sale primero en el carrusel de la tienda."""
    conn = obtener_conexion()
    cur  = conn.cursor()
    cur.execute(
        """UPDATE productos
              SET destacado = NOT COALESCE(destacado, FALSE),
                  visible_web = CASE WHEN COALESCE(destacado, FALSE) = FALSE THEN TRUE ELSE visible_web END
            WHERE id = %s RETURNING destacado, visible_web""",
        (id,)
    )
    nuevo, visible = cur.fetchone()
    conn.commit()
    cur.close()
    conn.close()
    # Al destacar un producto, también queda visible en la web (si no, no saldría en la tienda)
    return jsonify({"destacado": nuevo, "visible_web": visible})


# =====================================================
# TOGGLE AGRICULTURA REGENERATIVA (AJAX)
# =====================================================
@productos_bp.route("/productos/toggle-regenerativo/<int:id>", methods=["POST"])
def toggle_regenerativo(id):
    """Marca o desmarca el producto como de agricultura regenerativa (sello en la tienda)."""
    conn = obtener_conexion()
    cur  = conn.cursor()
    cur.execute(
        "UPDATE productos SET regenerativo = NOT COALESCE(regenerativo, FALSE) WHERE id = %s RETURNING regenerativo",
        (id,)
    )
    nuevo = cur.fetchone()[0]
    conn.commit()
    cur.close()
    conn.close()
    return jsonify({"regenerativo": nuevo})


# =====================================================
# EDITAR PRODUCTO
# =====================================================
@productos_bp.route("/productos/editar/<int:id>", methods=["POST"])
def editar_producto(id):
    nombre    = request.form["nombre_edit"]
    categoria = limpiar_categoria(request.form.get("categoria_edit"))
    unidad    = request.form["unidad_edit"]
    precio, iva, costo, margen = _leer_costeo(request.form, "_edit", unidad)

    conn = obtener_conexion()
    cur  = conn.cursor()
    _asegurar_categoria(cur, categoria)
    cur.execute(
        """UPDATE productos SET nombre=%s, categoria=%s, unidad=%s, precio=%s, iva_pct=%s,
                  costo_manual=%s, margen_pct=%s WHERE id=%s""",
        (nombre, categoria, unidad, precio, iva, costo, margen, id)
    )
    # Se vende por peso y se escribió por kg: queda guardado por gramo (la tienda lo muestra por kg)
    if normalizar_peso(cur, id):
        flash("Este producto se vende por peso: se guardó por gramo y en la tienda se ve por kg.", "success")
    # Si el producto está en un grupo, el grupo completo queda en la misma categoría
    cur.execute("SELECT grupo_id FROM productos WHERE id = %s", (id,))
    fila = cur.fetchone()
    if fila and fila[0]:
        cur.execute("UPDATE productos SET categoria = %s WHERE grupo_id = %s", (categoria, fila[0]))
    # Cómo se compra
    como = request.form.get("compra_como")
    if como is not None:
        try:
            cur.execute("SAVEPOINT cfg")
            cur.execute("UPDATE productos SET se_compra_directo = %s, produccion_propia = %s, es_preparado = %s WHERE id = %s",
                        (como == "directo", como in ("finca", "preparado"), como == "preparado", id))
            cur.execute("DELETE FROM producto_equivalencias WHERE producto_id = %s", (id,))
            if como == "otro":
                bnom = (request.form.get("compra_base") or "").strip()
                try:
                    fac = float((request.form.get("compra_factor") or "0").replace(",", "."))
                except ValueError:
                    fac = 0
                cur.execute("SELECT id, COALESCE(unidad, '') FROM productos WHERE LOWER(nombre) = LOWER(%s) LIMIT 1", (bnom,))
                b = cur.fetchone()
                if b and b[0] != id and fac > 0:
                    if b[1].strip().lower() in ("gramo", "gramos"):
                        fac *= 1000
                    cur.execute("INSERT INTO producto_equivalencias (producto_id, base_id, factor) VALUES (%s, %s, %s)",
                                (id, b[0], fac))
                else:
                    flash("Para «Sale de otro producto» elegí el producto de la lista y escribí cuánto es.", "warning")
            cur.execute("RELEASE SAVEPOINT cfg")
        except Exception as e:
            cur.execute("ROLLBACK TO SAVEPOINT cfg"); print("Config compra:", e, flush=True)
    conn.commit()
    cur.close()
    conn.close()

    flash("✅ Su producto ha sido actualizado correctamente.", "success")
    return redirect(url_for("productos_bp.productos"))


# =====================================================
# FOTO DEL PRODUCTO (se sube desde el Admin y se guarda en la base)
# =====================================================
FOTO_MAX_BYTES = 3 * 1024 * 1024


def _tipo_imagen(datos):
    if datos[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "image/webp"
    return None


@productos_bp.route("/productos/<int:id>/foto", methods=["POST"])
def subir_foto_producto(id):
    archivo = request.files.get("foto")
    if not archivo:
        return jsonify(ok=False, error="No llegó ninguna foto."), 400
    datos = archivo.read(FOTO_MAX_BYTES + 1)
    if len(datos) > FOTO_MAX_BYTES:
        return jsonify(ok=False, error="La foto es muy pesada (máximo 3 MB)."), 400
    mime = _tipo_imagen(datos)
    if not mime:
        return jsonify(ok=False, error="Ese archivo no es una foto (JPG, PNG o WEBP)."), 400

    conn = obtener_conexion()
    cur  = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS producto_fotos (
                       producto_id INTEGER PRIMARY KEY,
                       imagen      BYTEA NOT NULL,
                       mime        TEXT NOT NULL DEFAULT 'image/jpeg',
                       actualizado TIMESTAMP NOT NULL DEFAULT NOW())""")
    cur.execute("SELECT 1 FROM productos WHERE id = %s", (id,))
    if not cur.fetchone():
        conn.rollback(); cur.close(); conn.close()
        return jsonify(ok=False, error="El producto no existe."), 404
    cur.execute("""INSERT INTO producto_fotos (producto_id, imagen, mime, actualizado)
                   VALUES (%s, %s, %s, clock_timestamp())
                   ON CONFLICT (producto_id) DO UPDATE
                   SET imagen = EXCLUDED.imagen, mime = EXCLUDED.mime, actualizado = EXCLUDED.actualizado
                   RETURNING EXTRACT(EPOCH FROM actualizado)::bigint""",
                (id, psycopg2.Binary(datos), mime))
    version = cur.fetchone()[0]
    conn.commit()
    cur.close()
    conn.close()
    return jsonify(ok=True, v=int(version))


@productos_bp.route("/productos/<int:id>/foto/quitar", methods=["POST"])
def quitar_foto_producto(id):
    # Se guarda la foto vacía (no se borra la fila): así tampoco aparece la foto vieja
    # que venía en los archivos del sitio.
    conn = obtener_conexion()
    cur  = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS producto_fotos (
                       producto_id INTEGER PRIMARY KEY,
                       imagen      BYTEA NOT NULL,
                       mime        TEXT NOT NULL DEFAULT 'image/jpeg',
                       actualizado TIMESTAMP NOT NULL DEFAULT NOW())""")
    cur.execute("""INSERT INTO producto_fotos (producto_id, imagen, actualizado)
                   VALUES (%s, ''::bytea, clock_timestamp())
                   ON CONFLICT (producto_id) DO UPDATE
                   SET imagen = ''::bytea, actualizado = EXCLUDED.actualizado""", (id,))
    conn.commit()
    cur.close()
    conn.close()
    return jsonify(ok=True)


# =====================================================
# PRECIOS SUGERIDOS (costo + margen + IVA) y actualización masiva
# =====================================================
@productos_bp.route("/productos/precios")
def precios_sugeridos():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id, nombre, COALESCE(unidad, ''), TRIM(COALESCE(categoria, '')),
                              precio, COALESCE(iva_pct, 13), margen_pct, costo_manual
                       FROM productos ORDER BY nombre""")
        filas = cur.fetchall()
        costos = costos_actuales(cur)
    productos = []
    for pid, nombre, unidad, cat, precio, iva, margen, manual in filas:
        costo, origen = costos.get(pid, (None, None))
        productos.append({
            "id": pid, "nombre": nombre, "unidad": unidad, "categoria": cat,
            "precio": float(precio or 0), "iva": float(iva),
            "margen": float(margen) if margen is not None else None,
            "costo": costo, "origen": origen,
            "manual": float(manual) if manual is not None else None,
            "gramo": es_gramo(unidad),
        })
    return render_template("productos_precios.html", productos=productos, redondeos=REDONDEOS)


@productos_bp.route("/productos/<int:id>/costeo", methods=["POST"])
def guardar_costeo(id):
    """Guarda margen y/o costo manual desde la lista de precios (se llama al escribir)."""
    d = request.get_json(silent=True) or {}
    campos, valores = [], []
    if "margen" in d:
        m = _numero(d.get("margen"))
        campos.append("margen_pct = %s"); valores.append(m)
    if "costo_manual" in d:
        c = _numero(d.get("costo_manual"))
        campos.append("costo_manual = %s"); valores.append(c if c and c > 0 else None)
    if not campos:
        return jsonify(ok=False), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute(f"UPDATE productos SET {', '.join(campos)} WHERE id = %s", (*valores, id))
        conn.commit()
    return jsonify(ok=True)


@productos_bp.route("/productos/precios/aplicar", methods=["POST"])
def aplicar_precios():
    """Pone el precio sugerido a los productos escogidos (lo calcula el servidor con lo guardado)."""
    d = request.get_json(silent=True) or {}
    paso = int(_numero(d.get("redondeo")) or 0)
    paso = paso if paso in REDONDEOS else 50
    try:
        ids = [int(x) for x in d.get("ids") or []]
    except (TypeError, ValueError):
        return jsonify(ok=False, error="Lista inválida."), 400
    if not ids:
        return jsonify(ok=False, error="Escoja al menos un producto."), 400
    cambiados = {}
    with obtener_conexion() as conn:
        cur = conn.cursor()
        costos = costos_actuales(cur)
        cur.execute("""SELECT id, COALESCE(iva_pct, 13), margen_pct, unidad
                       FROM productos WHERE id = ANY(%s)""", (ids,))
        for pid, iva, margen, unidad in cur.fetchall():
            costo = costos.get(pid, (None, None))[0]
            _, total = precio_sugerido(costo, float(margen) if margen is not None else None, float(iva), paso,
                                       factor_unidad(unidad))
            if total and total > 0:
                cur.execute("UPDATE productos SET precio = %s WHERE id = %s", (total, pid))
                cambiados[pid] = total
        conn.commit()
    return jsonify(ok=True, actualizados=len(cambiados), precios=cambiados)


# =====================================================
# ELIMINAR PRODUCTO
# =====================================================
@productos_bp.route("/productos/eliminar/<int:id>", methods=["POST"])
def eliminar_producto(id):
    try:
        conn = obtener_conexion()
        cur  = conn.cursor()
        cur.execute("DELETE FROM productos WHERE id=%s", (id,))
        cur.execute("SAVEPOINT ft")
        try:
            cur.execute("DELETE FROM producto_fotos WHERE producto_id=%s", (id,))
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT ft")   # tabla aún no creada
        conn.commit()
        cur.close()
        conn.close()
        flash("✅ Producto eliminado correctamente.", "success")
    except Exception as e:
        flash(f"No se puede eliminar el producto: {e}", "danger")
    return redirect(url_for("productos_bp.productos"))


# =====================================================
# LISTA SIMPLE PARA VENTAS (JSON) — sin cambios
# =====================================================
@productos_bp.route("/productos/listar")
def productos_listar():
    conn = obtener_conexion()
    cur  = conn.cursor()
    cur.execute("SELECT id, nombre, unidad FROM productos ORDER BY nombre ASC")
    data = [{"id": r[0], "nombre": r[1], "unidad": r[2] or ""} for r in cur.fetchall()]
    cur.close()
    conn.close()
    return jsonify(data)


# =====================================================
# CATEGORÍAS (lista oficial, con orden)
# =====================================================
@productos_bp.route("/productos/categorias/api/lista")
def categorias_lista():
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute(f"""
            SELECT c.id, c.nombre,
                   (SELECT COUNT(*) FROM productos WHERE {SQL_CAT} = LOWER(c.nombre))
            FROM categorias c
            ORDER BY c.orden, LOWER(c.nombre)
        """)
        filas = [{"id": r[0], "nombre": r[1], "n": r[2]} for r in cur.fetchall()]
    return jsonify(categorias=filas)


@productos_bp.route("/productos/categorias/api/guardar", methods=["POST"])
def categorias_guardar():
    data = request.get_json(silent=True) or {}
    nombre = limpiar_categoria(data.get("nombre"))
    cid = data.get("id")
    if not nombre:
        return jsonify(ok=False, error="Escribí el nombre de la categoría."), 400
    if len(nombre) > 80:
        return jsonify(ok=False, error="El nombre es muy largo (máximo 80 letras)."), 400

    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT id FROM categorias
                       WHERE LOWER(nombre) = LOWER(%s) AND (%s IS NULL OR id <> %s)""",
                    (nombre, cid, cid))
        if cur.fetchone():
            return jsonify(ok=False, error="Ya existe una categoría con ese nombre."), 409
        if cid:
            cur.execute("SELECT nombre FROM categorias WHERE id = %s", (cid,))
            viejo = cur.fetchone()
            if not viejo:
                return jsonify(ok=False, error="No se encontró la categoría."), 404
            cur.execute("UPDATE categorias SET nombre = %s WHERE id = %s", (nombre, cid))
            # Los productos que usaban el nombre anterior pasan al nuevo
            cur.execute(f"UPDATE productos SET categoria = %s WHERE {SQL_CAT} = LOWER(%s)",
                        (nombre, viejo[0]))
        else:
            cur.execute("SELECT COALESCE(MAX(orden), 0) + 1 FROM categorias")
            orden = cur.fetchone()[0]
            cur.execute("INSERT INTO categorias (nombre, orden) VALUES (%s, %s)", (nombre, orden))
        conn.commit()
    return jsonify(ok=True)


@productos_bp.route("/productos/categorias/api/<int:cid>/eliminar", methods=["POST"])
def categorias_eliminar(cid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT nombre FROM categorias WHERE id = %s", (cid,))
        fila = cur.fetchone()
        if not fila:
            return jsonify(ok=True)
        cur.execute(f"SELECT COUNT(*) FROM productos WHERE {SQL_CAT} = LOWER(%s)", (fila[0],))
        n = cur.fetchone()[0]
        if n:
            return jsonify(ok=False, error=f"Tiene {n} producto(s). Pasalos a otra categoría antes de eliminarla."), 409
        cur.execute("DELETE FROM categorias WHERE id = %s", (cid,))
        conn.commit()
    return jsonify(ok=True)


@productos_bp.route("/productos/categorias/api/orden", methods=["POST"])
def categorias_orden():
    data = request.get_json(silent=True) or {}
    try:
        ids = [int(x) for x in (data.get("ids") or [])]
    except (TypeError, ValueError):
        return jsonify(ok=False, error="Orden inválido."), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        for i, cid in enumerate(ids, start=1):
            cur.execute("UPDATE categorias SET orden = %s WHERE id = %s", (i, cid))
        conn.commit()
    return jsonify(ok=True)


# =====================================================
# GRUPOS DE PRODUCTOS (opciones: sabores, tamaños...)
#   Un grupo son varios productos con el mismo grupo_id. En la tienda salen
#   como una sola tarjeta con sus opciones (ej. "Yogurt aflanado": Fresa, Mora).
# =====================================================
def _opciones(data):
    """[{id, variante}] limpio. Devuelve (lista, error)."""
    items = []
    vistos = set()
    for it in (data.get("items") or []):
        try:
            pid = int(it.get("id"))
        except (TypeError, ValueError, AttributeError):
            return None, "Producto inválido."
        variante = limpiar_categoria(it.get("variante"))
        if not variante:
            return None, "Cada producto necesita el nombre de su opción (ej. Fresa, Grande)."
        if variante.lower() in vistos:
            return None, f"La opción «{variante}» está repetida dentro del grupo."
        vistos.add(variante.lower())
        items.append({"id": pid, "variante": variante})
    return items, None


def _grupo_datos(cur, gid):
    cur.execute("""SELECT id, nombre, grupo_nombre, nombre_variante,
                          REGEXP_REPLACE(TRIM(COALESCE(categoria, '')), '\\s+', ' ', 'g')
                   FROM productos WHERE grupo_id = %s ORDER BY nombre_variante, nombre""", (gid,))
    filas = cur.fetchall()
    if not filas:
        return None
    return {"gid": gid, "nombre": filas[0][2] or "", "categoria": filas[0][4],
            "items": [{"id": r[0], "nombre": r[1], "variante": r[3] or ""} for r in filas]}


@productos_bp.route("/productos/grupos/api/<int:gid>")
def grupo_detalle(gid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        datos = _grupo_datos(cur, gid)
    if not datos:
        return jsonify(ok=False, error="Ese grupo ya no existe."), 404
    return jsonify(ok=True, **datos)


@productos_bp.route("/productos/grupos/api/crear", methods=["POST"])
def grupo_crear():
    data = request.get_json(silent=True) or {}
    nombre = limpiar_categoria(data.get("nombre"))
    categoria = limpiar_categoria(data.get("categoria"))
    items, error = _opciones(data)
    if not nombre:
        return jsonify(ok=False, error="Escribí el nombre del grupo (ej. Yogurt aflanado)."), 400
    if error:
        return jsonify(ok=False, error=error), 400
    if len(items) < 2:
        return jsonify(ok=False, error="Un grupo necesita al menos 2 productos."), 400

    ids = [i["id"] for i in items]
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, nombre, grupo_id FROM productos WHERE id = ANY(%s)", (ids,))
        filas = cur.fetchall()
        if len(filas) != len(ids):
            return jsonify(ok=False, error="Algún producto ya no existe. Recargá la página."), 404
        ya = [f[1] for f in filas if f[2]]
        if ya:
            return jsonify(ok=False, error="Ya están en otro grupo: " + ", ".join(ya) + "."), 409
        _asegurar_categoria(cur, categoria)
        cur.execute("SELECT COALESCE(MAX(grupo_id), 0) + 1 FROM productos")
        gid = cur.fetchone()[0]
        for it in items:
            cur.execute("""UPDATE productos
                           SET grupo_id = %s, grupo_nombre = %s, nombre_variante = %s,
                               categoria = COALESCE(NULLIF(%s, ''), categoria)
                           WHERE id = %s""", (gid, nombre, it["variante"], categoria, it["id"]))
        conn.commit()
    return jsonify(ok=True, gid=gid)


@productos_bp.route("/productos/grupos/api/<int:gid>/guardar", methods=["POST"])
def grupo_guardar(gid):
    data = request.get_json(silent=True) or {}
    nombre = limpiar_categoria(data.get("nombre"))
    categoria = limpiar_categoria(data.get("categoria"))
    items, error = _opciones(data)
    if not nombre:
        return jsonify(ok=False, error="Escribí el nombre del grupo."), 400
    if error:
        return jsonify(ok=False, error=error), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id FROM productos WHERE grupo_id = %s", (gid,))
        miembros = {r[0] for r in cur.fetchall()}
        if not miembros:
            return jsonify(ok=False, error="Ese grupo ya no existe."), 404
        _asegurar_categoria(cur, categoria)
        cur.execute("""UPDATE productos
                       SET grupo_nombre = %s, categoria = COALESCE(NULLIF(%s, ''), categoria)
                       WHERE grupo_id = %s""", (nombre, categoria, gid))
        for it in items:
            if it["id"] in miembros:
                cur.execute("UPDATE productos SET nombre_variante = %s WHERE id = %s AND grupo_id = %s",
                            (it["variante"], it["id"], gid))
        conn.commit()
    return jsonify(ok=True)


@productos_bp.route("/productos/grupos/api/<int:gid>/agregar", methods=["POST"])
def grupo_agregar(gid):
    data = request.get_json(silent=True) or {}
    variante = limpiar_categoria(data.get("variante"))
    try:
        pid = int(data.get("id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="Producto inválido."), 400
    if not variante:
        return jsonify(ok=False, error="Escribí el nombre de la opción (ej. Fresa, Grande)."), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        datos = _grupo_datos(cur, gid)
        if not datos:
            return jsonify(ok=False, error="Ese grupo ya no existe."), 404
        if variante.lower() in {i["variante"].lower() for i in datos["items"]}:
            return jsonify(ok=False, error=f"Ya hay una opción llamada «{variante}» en este grupo."), 409
        cur.execute("SELECT grupo_id FROM productos WHERE id = %s", (pid,))
        fila = cur.fetchone()
        if not fila:
            return jsonify(ok=False, error="Ese producto ya no existe."), 404
        if fila[0]:
            return jsonify(ok=False, error="Ese producto ya está en otro grupo."), 409
        cur.execute("""UPDATE productos
                       SET grupo_id = %s, grupo_nombre = %s, nombre_variante = %s, categoria = %s
                       WHERE id = %s""", (gid, datos["nombre"], variante, datos["categoria"], pid))
        conn.commit()
    return jsonify(ok=True)


def _sacar_de_grupo(cur, pid):
    cur.execute("SELECT grupo_id FROM productos WHERE id = %s", (pid,))
    fila = cur.fetchone()
    if not fila or not fila[0]:
        return
    gid = fila[0]
    cur.execute("""UPDATE productos SET grupo_id = NULL, grupo_nombre = NULL, nombre_variante = NULL
                   WHERE id = %s""", (pid,))
    # Un grupo de un solo producto no tiene sentido: se deshace solo
    cur.execute("SELECT COUNT(*) FROM productos WHERE grupo_id = %s", (gid,))
    if cur.fetchone()[0] <= 1:
        cur.execute("""UPDATE productos SET grupo_id = NULL, grupo_nombre = NULL, nombre_variante = NULL
                       WHERE grupo_id = %s""", (gid,))


@productos_bp.route("/productos/grupos/api/quitar", methods=["POST"])
def grupo_quitar():
    data = request.get_json(silent=True) or {}
    try:
        pid = int(data.get("id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="Producto inválido."), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        _sacar_de_grupo(cur, pid)
        conn.commit()
    return jsonify(ok=True)


@productos_bp.route("/productos/grupos/api/<int:gid>/deshacer", methods=["POST"])
def grupo_deshacer(gid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("""UPDATE productos SET grupo_id = NULL, grupo_nombre = NULL, nombre_variante = NULL
                       WHERE grupo_id = %s""", (gid,))
        conn.commit()
    return jsonify(ok=True)


# =====================================================
# PESOS PREESTABLECIDOS (en gramos) de un producto
#   La tienda los ofrece como botones (ej. 250 g, 500 g, 1 kg).
# =====================================================
@productos_bp.route("/productos/pesos/api/<int:pid>")
def pesos_lista(pid):
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT nombre, unidad FROM productos WHERE id = %s", (pid,))
        prod = cur.fetchone()
        if not prod:
            return jsonify(ok=False, error="Ese producto ya no existe."), 404
        cur.execute("SELECT gramos FROM producto_pesos WHERE producto_id = %s ORDER BY gramos", (pid,))
        gramos = [int(r[0]) for r in cur.fetchall()]
    return jsonify(ok=True, nombre=prod[0], unidad=prod[1], gramos=gramos)


@productos_bp.route("/productos/pesos/api/<int:pid>/guardar", methods=["POST"])
def pesos_guardar(pid):
    data = request.get_json(silent=True) or {}
    try:
        gramos = sorted({int(x) for x in (data.get("gramos") or [])})
    except (TypeError, ValueError):
        return jsonify(ok=False, error="Los pesos deben ser números."), 400
    if any(g <= 0 or g > 100000 for g in gramos):
        return jsonify(ok=False, error="Cada peso debe estar entre 1 y 100,000 gramos."), 400
    with obtener_conexion() as conn:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM productos WHERE id = %s", (pid,))
        if not cur.fetchone():
            return jsonify(ok=False, error="Ese producto ya no existe."), 404
        cur.execute("DELETE FROM producto_pesos WHERE producto_id = %s", (pid,))
        for g in gramos:
            cur.execute("INSERT INTO producto_pesos (producto_id, gramos) VALUES (%s, %s)", (pid, g))
        normalizar_peso(cur, pid)   # si su unidad era kg, pasa a gramo
        conn.commit()
    return jsonify(ok=True)
