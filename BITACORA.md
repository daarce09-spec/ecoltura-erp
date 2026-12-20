# BITÁCORA COMPLETA — Plataforma de negocios + Ecoltura

> **Para cualquier IA o persona que retome este proyecto: leé este archivo completo antes de tocar código.**
> Actualizado: 20 de diciembre de 2026.
> Regla de oro de seguridad: **aquí nunca van contraseñas, llaves, tokens ni URLs de base de datos.** Viven solo en Railway → Variables.
> Tampoco van datos personales de clientes, proveedores ni del dueño (nombres, teléfonos, direcciones).

---

## 0. Cómo trabajar con el dueño (muy importante)

- Hablarle en **español sencillo, con voseo** ("tocá", "corré", "mandame"). Respuestas **cortas**, **un paso a la vez**.
- El dueño **no es programador**. Ejecuta comandos de **PowerShell en Windows** que se le dan listos para copiar y pegar.
- Para Railway, pedirle **capturas de pantalla**; no asumir qué ve.
- **Nunca pedirle** que pegue contraseñas, llaves, tokens ni URLs de base de datos en el chat. Van solo en Railway.
- Le preocupa el **consumo de tokens**: ser eficiente, no repetir explicaciones, no releer archivos sin necesidad.
- Prefiere **lo simple y "poka-yoke"**: el personal que usa la app tiene bajo nivel educativo. Nada de pantallas con muchas
  opciones, nada de jerga ("equivalencia" no debe verlo el personal). Si algo confunde, se simplifica, no se explica.
- Le gusta ver **prototipos visuales** antes de cambios de diseño.
- Entregar siempre **archivos completos y probados**, en **dos zips** (uno por repo) con sus comandos.
- Antes de reemplazar archivos de producción, **verificar que no cambiaron en otros chats** (ver §5.4).

---

## 1. Qué es el proyecto

### 1.1 Ecoltura (el negocio)
Finca de **agricultura regenerativa** en Costa Rica que vende frutas, verduras, hierbas, huevos, lácteos y preparados
(batidos, ensaladas listas) por **tienda en línea con entrega a domicilio** y en **feria**. Moneda: colones (₡).
Muchas cosas **se compran a proveedores el mismo día y se venden**; algunas salen de la finca.

Tiene dos aplicaciones web (Flask + PostgreSQL), mismo código, dos servicios:
- **Admin / ERP** (dominio `admin.ecoltura.com`): pedidos, reparto, ventas, clientes, inventario, compras, contabilidad.
- **Tienda "Mi Ecoltura"**: tienda pública donde los clientes piden.

### 1.2 La Plataforma (`plataforma-negocios`)
Versión **genérica** del mismo sistema para **vender a otros negocios**. Nació de una copia del código de Ecoltura sin su marca.
- **Un solo código** para todos los clientes. **Nunca** una copia por cliente.
- **Una instalación por cliente** (modelo *silo*): cada cliente tiene su proyecto de Railway, su base de datos y sus variables.
- **Marca por variables** (nombre, colores, logo, teléfono…). **Módulos** se encienden/apagan por variable.
- Ecoltura será, a futuro, **un cliente más** de la plataforma (hoy ya lo es en pruebas; producción todavía no).

---

## 2. Repositorios, ramas y ambientes

| Repo (GitHub, privado) | Rama | Railway (proyecto → ambiente → servicios) | Qué es |
|---|---|---|---|
| `ecoltura-erp` | `main` | Ecoltura → **production** → "Admin" y "Mi Ecoltura" | **PRODUCCIÓN real** (clientes en vivo) |
| `ecoltura-erp` | `staging` | — (ya no lo usa ningún servicio) | Solo paso intermedio para llegar a `main` |
| `plataforma-negocios` | `staging` | Ecoltura → **staging** → "Admin pruebas" y "Mi Ecoltura pruebas" | **PRUEBAS** de Ecoltura (con su propia base) |
| `plataforma-negocios` | `staging` | Proyecto aparte "Demo" (nombre automático de Railway; se sugirió renombrarlo "Demo Plataforma") | **DEMO** para vender, base propia con datos inventados |

- Desde el 17-dic-2026 **pruebas corre con `plataforma-negocios`**. Producción **sigue** en `ecoltura-erp` hasta que el dueño decida mudarla.
- **Todo cambio que deba llegar a producción se hace en LOS DOS repos** (misma lógica; la plataforma usa variables de marca).
- El "papá" (el código) vive en GitHub. En Railway solo se ven los "hijos" (instalaciones). Un `git push` actualiza a cada hijo conectado a esa rama.
- Producción tiene clientes comprando en vivo: un despliegue reinicia **Admin y tienda** unos segundos. Preferir momentos tranquilos.

### 2.1 Carpetas locales del dueño (Windows)
- `C:\Users\<usuario>\Desktop\Apps\ECOLTURA` → repo `ecoltura-erp`
- `C:\Users\<usuario>\Desktop\Apps\PLATAFORMA` → repo `plataforma-negocios`
- Los zips se descargan en `$HOME\Downloads`.
- Ojo: en ECOLTURA hay archivos locales sin subir que **no se deben agregar** (`Actualizar Ecoltura`, `BITACORA.md` modificada, fotos en `static/img/...`, `comprimir_pesadas.py`, etc.). Por eso **siempre `git add` con la lista exacta de archivos**, nunca `git add -A` ni `git add .`.
  (Una vez se coló `modulos/comprimir_fotos_productos.py` a producción por usar `git add -A modulos`; es inofensivo, nadie lo importa.)

### 2.2 Railway — datos útiles
- Variables se editan en **Raw Editor**. Ahí `#` inicia comentario: los colores van **sin #** (ej. `COLOR_PRIMARIO=3B6D11`).
- Railpack no pudo instalar `python@3.12.8`; por eso `runtime.txt` = `python-3.12`. (Un zip viejo lo regresó una vez; se arregló con `git checkout -- runtime.txt`.)
- `/api/version` muestra el commit desplegado y la hora.
- Pendiente: despliegues sin caída (Healthcheck Path `/api/version` y `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=15`).

---

## 3. Tecnología y convenciones de código

- **Python 3.12, Flask 3.0, psycopg2 2.9.9, gunicorn 21.2**, pywebpush, reportlab, webauthn (passkeys), Pillow.
- **Blueprints** en `modulos/*.py`, plantillas **Jinja** en `templates/`. Bootstrap 5 + Bootstrap Icons por CDN. Algunas pantallas usan htmx (`hx-boost`; en formularios POST que redirigen se pone `hx-boost="false"`).
- **Sin migraciones**: cada módulo crea lo suyo con `CREATE TABLE IF NOT EXISTS` y `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` en una función `asegurar_tablas()` que corre al arrancar.
  Consecuencia: **una columna nueva no existe hasta que se despliega el código**; un SQL manual que la use antes del despliegue falla.
- Conexión: `from db.conexion import obtener_conexion` → `with obtener_conexion() as conn: cur = conn.cursor()`.
- **Archivos con fin de línea CRLF** (Windows). Al editarlos con scripts: normalizar a LF, editar, y volver a CRLF si lo tenía.
- Zona horaria: Costa Rica (UTC-6). En Python `_ahora_cr()`; en SQL `LOCALTIMESTAMP`/`NOW()` según el módulo.
- Plataforma: el contexto de plantillas tiene `MARCA` (nombre, colores, retiro, etc.) y `negocio.marca()`, `negocio.sitio()`, `negocio.activo(modulo)`, `negocio.modo_demo()`.
- Ecoltura (producción) tiene textos y colores fijos de Ecoltura; la plataforma los lee de variables. Al portar cambios entre repos, cuidar esas diferencias (ej. "Feria San Ramón" vs `MARCA.retiro`).

### 3.1 Archivos principales
- `app.py`: rutas generales, menú (`MENU_INICIO`, `MENU_GRUPOS`), `/menu`, `/inicio/datos`, `/marca/*` (plataforma), `_RUTAS_MODULO` (plataforma: apaga rutas de módulos apagados → 404).
- `modulos/`: categorias, clientes, compras, comprobante_img, contabilidad, correo, inicio, inventario, iva, listas_precios, passkeys, pedidos, productos, proveedores, push, recordatorios, reparto, saldo, tienda/, trafico, ventas_anular, ventas_historial, ventas_menu, ventas_registrar, ventas_ticket, visitas, whatsapp, whatsapp_avisos, whatsapp_carrito.
  Solo en plataforma: `negocio.py` (marca y módulos), `demo.py` (datos de ejemplo), `mi_negocio.py` (subir logo/fotos).
- `db/esquema.py` (plataforma): tablas base para arrancar una base vacía.
- `templates/base.html`: encabezado, barra de abajo en celular, estilos globales.

### 3.2 Tablas (las más importantes)
productos, categorias, clientes, ventas, ventas_detalle, pedidos, pedidos_detalle, compras, compras_detalle, proveedores,
producto_proveedores, inventario_movimientos, inventario_semanal, listas_precios, listas_precios_detalle, cuentas,
cuentas_clientes, movimientos, whatsapp_mensajes, push_subscriptions, notificaciones_historial, passkeys, visitas_reservas,
visitas_fechas, trafico_* (visitas a la tienda), producto_fotos, producto_pesos, versiones, ajustes_hechos, marca_archivos (plataforma).
**Nuevas del 20-dic:** `producto_equivalencias`, `cuadre_semanal`, `finca_confirmaciones` (ver §7).

Datos clave:
- **Producto id 118 = "Envío a domicilio"** (`ID_EXPRESS`). Se excluye de revisiones de compras.
- **Producto id 104 = "Venta Feria"**: cobro global de ventas rápidas en feria; no tiene compra propia. Marcado como preparado.
- Productos que se venden **por peso** tienen `unidad = 'gramo'`: se guardan **en gramos**; en pantallas de compra se escriben **en kg** y precio **por kg** (la pantalla multiplica/divide por 1000).
- `compras.subtotal` es bruto (cantidad × costo); `compras_detalle.subtotal` es la base después de descuento. `costo_unitario` es NUMERIC(14,4).
- Compras **anuladas** (`estado = 'Anulada'`) no cuentan en contabilidad. Ventas anuladas: `estado = 'Anulado'`.
- Movimiento de inventario de compras: `tipo = 'C'` con `compra_id`.
- `whatsapp_mensajes.datos` guarda la respuesta de Meta; el texto enviado está en la columna `texto`.

---

## 4. Plataforma: marca, módulos, demo

### 4.1 Variables de marca (`modulos/negocio.py`)
NEGOCIO_NOMBRE, NEGOCIO_ESLOGAN, NEGOCIO_DESCRIPCION, NEGOCIO_TELEFONO, NEGOCIO_INSTAGRAM, NEGOCIO_FACEBOOK, NEGOCIO_RETIRO,
NEGOCIO_ZONA, NEGOCIO_KICKER, NEGOCIO_TITULAR, NEGOCIO_ENCUENTRENOS ("|" = salto de línea), NEGOCIO_LOGO_URL, NEGOCIO_PORTADA_URL,
NEGOCIO_UBICACION (lat,lng: mapa y salida del reparto), COLOR_PRIMARIO, COLOR_ACENTO, COLOR_OSCURO/OSCURO2/MEDIO/BORDE/SUAVE/SUAVE2,
RUBRO (finca/restaurante/psicologia/peluqueria/tienda), MODULOS, APP_PREFIJO (Ecoltura = ecoltura), SINPE_NUMERO, DB_SSLMODE.
Sin logo se genera uno con **iniciales** (Pillow). Rutas `/marca/logo.png`, `/marca/logo-blanco.png`, íconos y manifiestos, con no-cache.

### 4.2 Mi negocio (Admin → Más → Mi negocio)
Sube logo, logo blanco, ícono, portada (tabla `marca_archivos`, caché de 60 s por proceso) y **fotos de productos en lote**
(nombre de archivo = id del producto, ej. `25.jpg`; no reemplaza fotos existentes).

### 4.3 Módulos (variable MODULOS)
tienda, pedidos, reparto, inventario, compras, listas_precios, contabilidad, recordatorios, visitas.
Núcleo siempre activo: inicio, clientes, ventas, WhatsApp, inicio de sesión, marca. Sin MODULOS se usan los del RUBRO.
Módulo apagado: no sale en el menú y sus rutas dan 404.

### 4.4 Demo
- `MODO_DEMO=1`: WhatsApp, correo, push y envíos **no salen** (WhatsApp queda con estado `simulado`).
- `modulos/demo.py` llena datos inventados (≈23 productos, 45 clientes, 300 ventas) y `/demo/reiniciar` los repone.
  Tiene un **candado** (`demo_marca`) para **no** borrar nunca una base que no sea demo.
- Contraseña de entrada en variable de Railway (no aquí).

---

## 5. Cómo se entrega un cambio (procedimiento estándar)

### 5.1 Del lado de la IA
1. Editar en las copias locales: `/home/claude/plataforma` (plataforma) y `/home/claude/rec` (ecoltura-erp).
2. Probar con Postgres local (`service postgresql start`; base `demo`) y Playwright (los estilos de CDN no cargan en el sandbox; los botones se ven sin estilo, es normal).
3. Hacer dos zips con la **lista exacta de archivos**: `nombre-plataforma.zip` y `nombre-rec.zip`.

### 5.2 Comandos para el dueño — Pruebas (plataforma)
```
cd C:\Users\<usuario>\Desktop\Apps\PLATAFORMA; $z = (dir "$HOME\Downloads\NOMBRE-plataforma*.zip" | sort LastWriteTime | select -Last 1).FullName; $z; Expand-Archive $z -DestinationPath . -Force; git add <archivos exactos>; git commit -m "mensaje"; git push
```
### 5.3 Producción (ecoltura-erp)
```
cd C:\Users\<usuario>\Desktop\Apps\ECOLTURA; git checkout staging; $z = (dir "$HOME\Downloads\NOMBRE-rec*.zip" | sort LastWriteTime | select -Last 1).FullName; $z; Expand-Archive $z -DestinationPath . -Force; git add <archivos exactos>; git commit -m "mensaje"; git push; git checkout main; git pull; git merge staging; git push; git checkout staging
```
- El truco `sort LastWriteTime | select -Last 1` evita el problema de Windows que guarda `nombre (1).zip`.
- Si sale `nothing to commit`, el zip usado era viejo.
- Si `Expand-Archive` dice "argumento null", el zip no está en Descargas.

### 5.4 Antes de tocar archivos de producción
Comparar contra el último commit conocido, para no pisar cambios hechos en otros chats:
```
cd C:\Users\<usuario>\Desktop\Apps\ECOLTURA; git --no-pager diff <commit_conocido> HEAD --stat -- <archivos>
```
Si sale algo, revisar el mensaje con `git --no-pager log -2 --format="%h %ad %s" --date=short -- <archivo>` antes de seguir.

### 5.5 Ver qué está desplegado
```
cd C:\Users\<usuario>\Desktop\Apps\ECOLTURA; git fetch -q; git --no-pager log -1 --format="PRODUCCION: %ad %s" --date=format:"%H:%M" origin/main
cd C:\Users\<usuario>\Desktop\Apps\PLATAFORMA; git fetch -q; git --no-pager log -1 --format="PRUEBAS: %ad %s" --date=format:"%H:%M" origin/staging
```
Railway tarda ~3 minutos después del push. En el celular, cerrar la app por completo para ver cambios.

### 5.6 SQL manual
El dueño corre consultas en la base de **producción** desde Railway. Darle SQL completo, listo para pegar, y una consulta de verificación después.

---

## 6. Historial de cambios (lo hecho, en orden)

### 16–17 dic 2026 — Nace la plataforma y el demo
- Repo `plataforma-negocios`; marca por variables; módulos; `db/esquema.py`; demo con datos; Mi negocio; envíos simulados en demo.
- Pruebas de Ecoltura migrado a la plataforma (rama `staging`).
- Se portaron a la plataforma: Visitas de la tienda (`modulos/trafico.py`, `templates/visitas_tienda.html`), recordatorios con apodo.

### 17–18 dic — Recordatorios
- Tablero de dos columnas **"Por recordar" / "Recordados"** con "Ya le recordé" y "Devolver a por recordar". Se quitaron las pestañas Individual e Historial.
- Barra de búsqueda **fija** arriba (`.buscar-fijo`, franja blanca solo cuando está pegada, clase `.pegado`).
- En la compu, los enlaces `wa.me` abren **WhatsApp Web** en una pestaña reutilizable.
- Ajuste único: todos los clientes con días de recordatorio automáticos (`dias_recordatorio = NULL`, salvo los que tenían 0).

### 18 dic — Reparto
- Sin GPS, el punto de salida es la **última entrega del día**; la finca solo si no hay ninguna.
- GPS: `watchPosition` hasta 8 s, se queda con la mejor lectura, se detiene con 25 m; se **rechaza precisión > 200 m**.
- Texto de llegada: ≤2 min "en un par de minutos", <15 min "en unos N minutos", si no, la hora.
- **El WhatsApp de "pedido en ruta" siempre lleva la hora exacta** ("a las 11:57 a. m."): la plantilla de Meta es texto fijo.
- Matriz de tráfico de Google (TRAFFIC_AWARE) con caché de 10 min (`_PAR_VIGENCIA`), que se borra al marcar "entregado".
- Regla de WhatsApp de pedidos: se manda al **pedir, iniciar entrega, cancelar, actualizar y entregar**. **Nunca al alistar.**

### 20 dic — Compras (lo grande de esta sesión)
1. **Búsqueda en Compras**: por producto o proveedor y rango de fechas; el resumen dice "Resultado de la búsqueda" con su total.
2. **Editar compra** (botón en el detalle): abre el mismo formulario de "Registrar compra" lleno. Se puede cambiar todo
   (proveedor, fecha, comprobante, nota, productos). Al guardar: sale del stock lo de la versión anterior, se borran las líneas,
   entran las nuevas, se actualiza el encabezado y **se conserva el mismo número de compra**. Compras anuladas no se editan.
   (Antes existía "Corregir" por línea; se quitó porque este botón hace todo.)
3. **Aviso antes de guardar** una compra con números raros (modal con el diseño de Ecoltura, botones "No, voy a corregir" (verde) / "Sí, está bien, guardar así"):
   costo ₡0; cantidad >10× lo normal del producto; costo >4× o <¼ de lo normal; ≥50 kg en productos por gramo.
   "Lo normal" = mediana de los últimos 180 días, solo si hay ≥3 compras. Ruta `POST /inventario/compras/api/revisar`.
4. **Cuadro rojo "Para revisar"** en Compras (y alerta en Inicio), con:
   - **Compras con datos raros** (últimos 45 días): botones **Corregir** (abre Editar compra) y **Está bien** (marca la línea `revisada`).
   - **Productos nuevos: decí cómo se compran** (productos nunca comprados y sin configurar): **Se compra así / Sale de otro producto / Lo producimos nosotros**.
     Tras cada botón sale una **barra verde con "Deshacer"**. Lista **"Productos ya configurados"** con "Cambiar".
   - **Se vendió más de lo que se compró (por semana)** — el **cuadre semanal** (ver §7.3).
5. **Configuración de compra por producto** también en **Productos → Editar → "¿Cómo se compra?"**:
   Sin definir · Se compra así · Sale de otro producto (base + "1 de este es") · Lo producimos en la finca (a veces se compra) · Preparado por nosotros.
6. **"Falta la compra"** abre "Registrar compra" con el producto ya agregado (si tiene equivalencia, agrega el producto base).
   Registrar compra **no hace preguntas** al personal (se probó un cuadro amarillo con sugerencias y se descartó por confuso).
7. **Corrección de jengibre**: hubo dos compras del 11/12 con 300 000 g a ₡1 (≈₡606 000 inflando compras). Pendiente que el dueño las corrija (#51 y #78).

### 20 dic — Inicio ("Por hacer")
Orden y colores de arriba hacia abajo:
1. **Rojo, con latido** (solo halo, sin agrandar): **"Compras y productos por revisar"** — desglose: "N compras raras · N productos sin configurar · N vendidos de más".
2. **Rojo, con latido**: **"Precios sugeridos sin aplicar"** — "Cambió el costo de N productos: revisá si conviene actualizar el precio" → `/productos/precios`.
   Cuenta productos con costo y margen cuyo precio difiere del sugerido (redondeo ₡50). Función `precios_pendientes()` en `modulos/productos.py`.
3. **Amarillo**: **"Ventas por cobrar"** — "₡X pendientes de pago · la más vieja del dd/mm (hace N días)".
4. Lo demás normal (pedidos por alistar, listos para repartir, sin ubicación, SINPE por confirmar, etc.).
Si no hay nada: "Todo al día. No hay nada pendiente 🌱". Cada fila sale solo si tiene número > 0.

### 20 dic — Encabezado
- Se quitó la sombra gris debajo del encabezado.
- **En celular (<992 px) el encabezado es todo del color de la marca** (verde en Ecoltura) con **logo blanco** (`static/img/ecoltura-logo-blanco.png` en producción; `/marca/logo-blanco.png` en plataforma), textos blancos y botones con borde blanco. En compu queda blanco (las pestañas grises no se leerían sobre verde; se ofreció hacerlo también en compu).
- La franja borrosa de arriba (hora/batería) la pone **iOS** en las web-apps; no se puede quitar. Pintar todo el encabezado del mismo color la disimula.

---

## 7. Lógica de compras vs ventas (detalle técnico)

### 7.1 Configuración de cada producto (columnas en `productos`)
- `se_compra_directo` BOOLEAN: se compra con ese mismo nombre.
- `produccion_propia` BOOLEAN: lo producen ellos (finca o preparado). **No impide registrar compras** (productos mixtos).
- `es_preparado` BOOLEAN: preparado (batidos, ensaladas, talleres, plantas, Venta Feria). No entra al cuadre.
- `producto_equivalencias(producto_id PK, base_id, factor)`: "1 de producto_id = factor de base_id". Si la base va por gramo, **factor en gramos** (0.4 kg → 400).
- Un producto está **sin configurar** si: no es 118, no es propio ni directo, no tiene equivalencia, **nunca se compró**, y está visible en la tienda o se vendió en 60 días.
- `compras_detalle.revisada` BOOLEAN: la línea rara ya se marcó "Está bien".
- Reglas acordadas con el dueño:
  - **Si en la tienda hay dos productos distintos, se compran por separado** (ej. "Pepino" y "Pepino Libre de Químicos").
  - **Tamaños pequeño/mediano/grande** que solo se compran en un tamaño: equivalencia **1 a 1**.
  - Para el **personal**: nunca ve la palabra "equivalencia"; lo configura el dueño una vez.

### 7.2 Configuración cargada en producción (20-dic)
Equivalencias (variante → base, factor):
1/2 Cartón de Huevos (79) y Medio Cartón de Huevos (7) → Cartón de Huevos ×0.5 · Brocoli Unidad (130) → Brocoli 400 g ·
1/2 K Cherry (80) → Tomate Cherry 500 g · 1/2 K Frijoles Nuevos (74) → Frijoles Nuevos 500 g · 1/2 K Queso Huequitos (17) → Queso de Huequitos 500 g ·
Queso de Cabra 1/4 (124) → Queso de Cabra 250 g · 1/2 K Cantones (76) → Cantonés 500 g · Maíz Dulce 3x1500 (153) y Elote 3×1200 (205) → Elote ×3 ·
1/2 K Tomate (78) → Tomate Tradicional (84) 500 g · Piña Pequeña (69) → Piña Grande ×1 · Papaya pequeña (213) → Papaya mediana ×1 ·
Melón grande (115) → Melón pequeño ×1 · Guayaba pequeña (218) → Guayaba grande ×1.
**Preparados** (`es_preparado`): 30, 172, 209, 133, 31, 32, 197, 120, 190, 143, 142, 148, 146, 171, 238, 230, 104.
**Finca (a veces se compra)**: Culantro Coyote (24), Remolacha (81), Pepino Libre de Químicos (174), Acelga (179), Gavilana (136), Llantén (82), Ruda (243).
**Se compran así**: casi todo lo demás (incluye lácteos de cabra y las hierbas restantes: 147, 206, 194, 188, 33, 244, 25, 245, 28, 39).
Productos ocultos sin uso: Medio Cartón de Huevos (7) y Chile Jalapeño por kg (180) — no borrar (tienen ventas viejas).
(Verificar que el SQL de preparados/finca/hierbas se haya corrido **después** del despliegue que crea `es_preparado`.)

### 7.3 Cuadre semanal (`inconsistencias()` en `modulos/compras.py`)
- Compara **por semana (lunes a domingo)** lo **vendido** contra lo **comprado**, en unidades del **producto base** (usa equivalencias en ventas y en compras).
- Revisa **la semana pasada y la actual**; trae también la anterior para calcular **"sobró de antes"** (si se compró más de lo vendido, el sobrante cuenta para la semana siguiente).
- Disponible = comprado + confirmado de finca + sobrante anterior. **Faltante** = vendido − disponible. Se avisa si el faltante > 5 % de lo vendido.
- Excluye: id 118, id 104, preparados, productos sin configurar (esos salen en su propia lista).
- Botones: **Falta la compra** (siempre) y, si es de la finca, **"Sí, N de la finca"** (suma esa cantidad en `cuadre_semanal.finca` de esa semana; un toque, sin escribir).
- **No existe botón para descartar** ("Está bien así" se quitó porque permitía esconder faltantes).
- `cuadre_semanal(grupo_id, semana, finca, ok)`; `ok` quedó sin uso.
- `finca_confirmaciones` quedó de una versión anterior (confirmación por producto); ya no se usa en la lista.
- **No hay inventario real**: el dueño dijo que casi todo se compra y vende el mismo día; solo lo de la finca se lleva, sin inventariar. Por eso el cuadre es semanal y no por stock.

### 7.4 Inicio cuenta "Compras y productos por revisar"
n = compras raras + productos sin configurar + filas del cuadre.

---

## 8. Hallazgos de datos (para contexto)
- Estado de resultados de diciembre: las compras (~₡1,45 M) incluían ~₡600 000 de error del jengibre; la ganancia real estimada era ~39 % y no ~4 %.
- Productos comprados por kg y vendidos por unidad (aguacate, ciruela, kiwi, mandarina, guayaba, brócoli) y tamaños que no coinciden entre compra y venta (papaya, piña, sandía, huevos): resuelto con equivalencias.
- Hierbas con stock "infinito" y productos vendidos sin compra: se atienden con el cuadre.
- El primer cuadre real mostró ~112 faltantes en dos semanas: la mayoría son **compras que no se están registrando**.

---

## 9. Pendientes (backlog)

**Compras / costos**
- [ ] Dueño: corregir jengibre #51 y #78 (300 kg → 0.3 kg; ver si una es repetida), tomate #83 (¿55 o 5.5 kg?), cas #17 (¿500 o 5 kg?).
- [ ] Recetas para preparados (cuánto de cada ingrediente lleva un batido/ensalada) → costo real y cuadre de ingredientes.
- [ ] Que vender una variante rebaje el inventario de su producto base (solo si algún día se usa inventario).
- [ ] Al revés del cuadre: avisar si se compró mucho más de lo vendido (pérdida/desperdicio).

**Inicio / diseño**
- [ ] Encabezado verde también en compu (ofrecido, sin respuesta).
- [ ] Reportes: se propuso juntarlos en una sección "Reportes"; **el dueño decidió dejarlos como están. No tocar.**

**Producto / tienda**
- [ ] Reseñas tipo Uber Eats.
- [ ] Mostrar primero los productos que el cliente compró o buscó antes.
- [ ] Recordatorios: mandar a lista aparte a los muy atrasados (más del doble de su ciclo).

**Plataforma / negocio**
- [ ] Revisar seguridad del demo.
- [ ] Mudar producción de Ecoltura a `plataforma-negocios` (rama `main`), con sus variables y subiendo logo/portada/fotos en Mi negocio. Primero pruebas.
- [ ] Despliegues sin caída (healthcheck + draining).
- [ ] Antes del primer cliente real: usuarios por persona, bitácora de cambios (auditoría), respaldo por cliente, 2 pasos en GitHub/Railway.
- [ ] Rubros: palabras y módulos por rubro; familia "servicios con cita" (agenda, disponibilidad, citas en línea, recordatorios). Primer caso: una psicóloga (página pública tipo "Profesional" + agenda; notas cifradas, consentimiento, revisión legal Ley 8968).
- [ ] Diseños de página pública por tipo (Tienda existe; Profesional, Salón, Restaurante) con variable PAGINA.
- [ ] Hoja de venta: instalación + mensualidad + módulos extra.
- [ ] Mi negocio: cambiar nombre y colores desde la pantalla.
- [ ] Opcional: guardar el origen de la ETA y la precisión del GPS en reparto.

**Descartado por el dueño**
- PDF de pedidos con menos páginas (se hizo localmente, nunca se subió; se quitó del backlog).
- Proceso para clientes que no ponen ubicación.

---

## 10. Trampas conocidas (leer antes de cambiar algo)
- Un `git add -A` en ECOLTURA sube basura local. Siempre lista exacta.
- Una columna nueva no existe hasta desplegar: SQL manual que la use va **después** del despliegue.
- Productos por gramo: base en gramos, pantalla en kg. Factores de equivalencia hacia bases por gramo van en gramos.
- En plantillas, reglas CSS genéricas como `.cp-rv-fila a:first-child { color: inherit }` pueden pisar colores de botones (pasó con "Corregir").
- `.in-tarea .acc.urg` (verde) le ganaba al estilo rojo; por eso hay reglas `.in-tarea.rojo .acc.urg`.
- Animaciones con `transform: scale` en iPhone pueden hacer ver borrosa la pantalla: el latido usa solo `box-shadow`.
- La plantilla de WhatsApp "pedido en ruta" de Meta es fija: el parámetro debe ser una hora.
- `MODO_DEMO=1` en el demo: nada sale de verdad.
- La tienda y el Admin de producción comparten despliegue: cualquier push a `main` reinicia los dos.
