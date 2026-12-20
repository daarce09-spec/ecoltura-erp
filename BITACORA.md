# BITÁCORA ÚNICA — Ecoltura + Plataforma de negocios + Demo

> **Para cualquier IA o persona que retome este proyecto: leé este archivo COMPLETO antes de tocar nada.**
> Es la única bitácora. La misma copia vive en los dos repos (`ecoltura-erp` y `plataforma-negocios`).
> Actualizado: **20 de diciembre de 2026** (tarde: reseñas en producción).
>
> **Seguridad:** aquí **nunca** van contraseñas, llaves, tokens ni URLs de base de datos (viven solo en Railway → Variables),
> ni datos personales de clientes, proveedores o del equipo (nombres, teléfonos, direcciones).
> Las rutas usan `<usuario>` y el repo `<dueño>/…` en lugar de nombres reales.

## Índice
0. Cómo trabajar con el dueño
1. Qué es todo esto (Ecoltura, Plataforma, Demo)
2. Repositorios, ramas, Railway y ambientes
3. Flujo para entregar y subir cambios (con comandos)
4. Variables de Railway (solo nombres)
5. Tecnología, mapa del código y convenciones
6. Base de datos (todas las tablas y columnas)
7. WhatsApp (Meta, plantillas, catálogo, carrito, Dualhook)
8. Tienda pública (www.ecoltura.com)
9. Admin: pantallas y cómo funcionan
10. Compras vs ventas: equivalencias, finca, preparados y cuadre semanal
11. Plataforma: marca, módulos, Mi negocio, demo
12. Historial cronológico de cambios
13. Decisiones tomadas
14. Hallazgos de datos
15. Pendientes / backlog (y cosas descartadas)
16. Trampas conocidas
17. Idea: servicios con cita (psicología y otros)

---

## 0. Cómo trabajar con el dueño (LEER PRIMERO)

- Hablarle en **español costarricense sencillo, con voseo** ("tocá", "corré", "mandame"). Respuestas **cortas**.
- **Un paso a la vez.** Se confunde con muchos pasos juntos. Si se enreda, repetir solo el paso siguiente, numerado y simple.
- **No es programador.** Copia archivos, corre comandos de **PowerShell en Windows** y maneja Railway, Meta y DBeaver.
  Darle siempre el **comando exacto listo para copiar y pegar**.
- Para Railway, Meta o Google: **pedir capturas**; no suponer lo que ve.
- **Nunca** pedirle que pegue contraseñas, llaves, tokens ni URLs de base de datos en el chat.
- Le importa el **consumo de tokens**: ser eficiente, no repetir, no releer sin necesidad.
- Quiere **lo simple y a prueba de errores (poka-yoke)**: el personal que usa la app tiene **bajo nivel educativo**.
  Nada de jerga (el personal nunca debe ver la palabra "equivalencia"), pocas opciones por pantalla, botones claros.
  Si algo confunde, **se rediseña más simple**, no se explica más.
- Antes de cambios de **diseño**, mostrar un **prototipo/boceto**.
- **Probar antes de entregar** (Postgres local + Playwright, simulación de iPhone cuando aplica).
- Entregar **archivos completos**, en **dos zips** (uno por repo), con sus comandos.
- Antes de pisar archivos de producción, **revisar que no cambiaron en otro chat** (§3.4).
- Hay un **socio** que atiende ventas/WhatsApp desde el celular (WhatsApp Business con coexistencia) y opina sobre impresiones/listas.
- Hay un **repartidor** que usa la pantalla de Reparto en un **Android**.

---

## 1. Qué es todo esto

### 1.1 Ecoltura (el negocio)
- Finca de **agricultura regenerativa** en Costa Rica (zona San Ramón/Palmares). Vende frutas, verduras, hierbas, huevos,
  lácteos (de cabra, quesos, yogurt), miel, panes, preparados (batidos, ensaladas listas) y talleres/visitas a la finca.
- Canales: **tienda en línea con entrega a domicilio**, **feria** (retiro y venta directa), **WhatsApp** (incluido catálogo y carrito).
- Moneda: **colones (₡)**. Precios **con IVA incluido** (IVA por producto, `iva_pct`).
- Operación: **casi todo se compra a proveedores el mismo día y se vende**; algunas cosas salen de la finca; no se lleva inventario real (salvo intentos con lo de la finca).

### 1.2 Las dos aplicaciones de Ecoltura (mismo código)
- **Tienda "Mi Ecoltura"**: `www.ecoltura.com` (se separa por la variable `SOLO_TIENDA=1`).
- **Admin / ERP**: `admin.ecoltura.com` (pedidos, reparto, ventas, clientes, inventario, compras, contabilidad).

### 1.3 La Plataforma (`plataforma-negocios`)
- Versión **genérica** del mismo sistema para **vender a otros negocios**. Nació (16–17 dic 2026) de una copia de Ecoltura **sin su marca**.
- **Un solo código** para todos; **una instalación por cliente** (modelo silo: su proyecto de Railway, su base, sus variables).
- **Marca por variables**, **módulos** que se encienden/apagan por variable, **demo** con datos inventados.
- **Ecoltura será un cliente más**: sus **pruebas ya corren** con la plataforma; **producción todavía no** (decisión del dueño, por los clientes en vivo).

### 1.4 El Demo
- Instalación de la plataforma con **datos inventados** para que el socio la muestre desde el celular a posibles clientes.
- `MODO_DEMO=1`: **nada sale de verdad** (WhatsApp, correo, push, pagos simulados).

---

## 2. Repositorios, ramas, Railway y ambientes

### 2.1 Mapa
| Repo (GitHub privado) | Rama | Railway: proyecto → ambiente → servicios | Qué es |
|---|---|---|---|
| `<dueño>/ecoltura-erp` | `main` | **Ecoltura → production → "Mi Ecoltura" y "Admin"** | **PRODUCCIÓN** (clientes reales) |
| `<dueño>/ecoltura-erp` | `staging` | ninguno desde el 17-dic | Paso intermedio para llegar a `main` |
| `<dueño>/plataforma-negocios` | `staging` | **Ecoltura → staging → "Mi Ecoltura pruebas" y "Admin pruebas"** | **PRUEBAS** de Ecoltura (franja naranja "Entorno de pruebas") |
| `<dueño>/plataforma-negocios` | `staging` | Proyecto aparte (nombre automático de Railway; sugerido "Demo Plataforma") | **DEMO** |

- La **base de producción** está en otro proyecto de Railway: **"Base Datos Ecoltura"**. Pruebas y Demo tienen **cada uno su Postgres**.
- El "papá" (el código) vive en **GitHub**; Railway solo tiene los "hijos" (instalaciones). Un `push` actualiza todos los hijos conectados a esa rama.
- **Todo cambio que deba llegar a producción se hace en LOS DOS repos.** La lógica es la misma; la plataforma usa variables de marca
  (ej. Ecoltura dice "Feria San Ramón"; la plataforma usa `MARCA.retiro`).
- Un push a `main` reinicia **Admin y tienda** unos segundos (hay clientes pidiendo): preferir momentos tranquilos.
- Si un deploy sale **Skipped**: Railway → "Deploy latest commit".
- `/api/version` muestra el commit y la hora desplegados.
- `runtime.txt` = **`python-3.12`** (Railpack no pudo instalar `python@3.12.8`; no volver a poner la versión exacta).

### 2.2 Carpetas locales (Windows)
- `C:\Users\<usuario>\Desktop\Apps\ECOLTURA` → `ecoltura-erp`
- `C:\Users\<usuario>\Desktop\Apps\PLATAFORMA` → `plataforma-negocios`
- Descargas: `$HOME\Downloads`.

### 2.3 Archivos locales que NUNCA se suben
`Actualizar Ecoltura`, `comprimir_pesadas.py`, `modulos/comprimir_fotos_productos.py` (se coló una vez a producción con `git add -A`; es inofensivo),
`static/img/finca/originales/`, `static/img/productos_originales/`, copias de imágenes sueltas, `ersJDARCEA…`/`taging` (basura de comandos mal escritos).

---

## 3. Flujo para entregar y subir cambios

### 3.1 Del lado de la IA
1. Editar las copias de trabajo de **los dos repos**.
2. Probar: Postgres local (base `demo`), gunicorn local y Playwright (en el sandbox los CSS de CDN no cargan; botones sin estilo es normal).
3. Empaquetar **dos zips** con la **lista exacta** de archivos: `NOMBRE-plataforma.zip` y `NOMBRE-rec.zip` (rec = ecoltura-erp).

### 3.2 Comando del dueño — PRUEBAS (plataforma)
```
cd C:\Users\<usuario>\Desktop\Apps\PLATAFORMA; $z = (dir "$HOME\Downloads\NOMBRE-plataforma*.zip" | sort LastWriteTime | select -Last 1).FullName; $z; Expand-Archive $z -DestinationPath . -Force; git add <archivos exactos>; git commit -m "mensaje"; git push
```
### 3.3 Comando del dueño — PRODUCCIÓN (ecoltura-erp)
```
cd C:\Users\<usuario>\Desktop\Apps\ECOLTURA; git checkout staging; $z = (dir "$HOME\Downloads\NOMBRE-rec*.zip" | sort LastWriteTime | select -Last 1).FullName; $z; Expand-Archive $z -DestinationPath . -Force; git add <archivos exactos>; git commit -m "mensaje"; git push; git checkout main; git pull; git merge staging; git push; git checkout staging
```
- `sort LastWriteTime | select -Last 1` toma el zip **más nuevo** aunque Windows lo haya guardado como `nombre (3).zip`.
- `nothing to commit` = se usó un zip viejo. `Expand-Archive … null` = el zip no está en Descargas.
- Siempre `git add` **por nombre**. Nunca `git add -A` ni `git add .`.
- Usar `git --no-pager` (si queda una pantalla con `:`, apretar `q`).
- Forma antigua equivalente (bitácora vieja): `git checkout main; git merge staging --no-edit; git push; git checkout staging; git merge main --no-edit; git push`.

### 3.4 Antes de tocar archivos de producción
```
cd C:\Users\<usuario>\Desktop\Apps\ECOLTURA; git --no-pager diff <commit_conocido> HEAD --stat -- <archivos>
```
Si sale algo: `git --no-pager log -2 --format="%h %ad %s" --date=short -- <archivo>` para ver si fue otro chat.

### 3.5 Ver qué está desplegado
```
cd C:\Users\<usuario>\Desktop\Apps\ECOLTURA; git fetch -q; git --no-pager log -1 --format="PRODUCCION: %ad %s" --date=format:"%H:%M" origin/main
cd C:\Users\<usuario>\Desktop\Apps\PLATAFORMA; git fetch -q; git --no-pager log -1 --format="PRUEBAS: %ad %s" --date=format:"%H:%M" origin/staging
```
Railway tarda ~3 min. En el celular (app instalada) hay que **cerrar la app por completo** para ver cambios.

### 3.6 SQL manual
- El dueño corre SQL en producción (Railway o **DBeaver**). **Antes de un SQL que escribe, confirmar a qué base está conectado.**
- Dar el SQL completo y una consulta de verificación.
- Una columna nueva **no existe hasta desplegar** el código que la crea: el SQL que la usa va **después** del despliegue.

---

## 4. Variables de Railway (SOLO nombres)

### 4.1 Ecoltura (producción y pruebas)
| Variable | Dónde | Para qué |
|---|---|---|
| `SOLO_TIENDA=1` | servicios de tienda | Separa tienda de Admin |
| `ENTORNO=pruebas` | servicios de staging | Marca pruebas (franja naranja) |
| `WHATSAPP_SOLO_A` | staging | Únicos celulares a los que se manda WhatsApp en pruebas |
| `WHATSAPP_PHONE_ID` | Admin y tienda | Número en Meta |
| `META_WHATSAPP_TOKEN` | Admin y tienda | Llave permanente del usuario del sistema `ecoltura-api` (Meta directo) |
| `WHATSAPP_WABA_ID` | Admin (opcional) | Cuenta de WhatsApp; solo la usa `/admin/whatsapp/meta` |
| `WHATSAPP_VERIFY_TOKEN` | Admin | Verificación del webhook |
| `WHATSAPP_APP_SECRET` | Admin | Secreto de la app "Ecoltura Avisos" (firma). Acepta varios separados por coma |
| `DUALHOOK_API_KEY` | Admin y tienda | Respaldo mientras existía Dualhook (**debe borrarse**, ver §15) |
| `WHATSAPP_CARRITOS` | Admin | Carrito del catálogo → pedidos. Vacío = apagado; `todos` = encendido; celulares separados por coma = solo esos |
| `WHATSAPP_CATALOG_ID` | Admin (opcional) | Id del catálogo en Meta (por defecto el de Ecoltura) |
| `META_PIXEL_ID` | Mi Ecoltura (solo producción) | Píxel "Ecoltura web" (PageView, AddToCart, InitiateCheckout, Purchase) |
| `GOOGLE_MAPS_KEY` | Admin | Tiempos con tráfico (Google Routes API) |
| `ORS_API_KEY` | Admin | Respaldo de tiempos sin tráfico (OpenRouteService) |
| `TIENDA_URL`, `DOMINIO_PRINCIPAL` | — | Direcciones públicas |
| `SINPE_NUMERO` | — | Número de SINPE en comprobantes |

### 4.2 Solo plataforma (pruebas y demo)
Marca: `NEGOCIO_NOMBRE`, `NEGOCIO_ESLOGAN`, `NEGOCIO_DESCRIPCION`, `NEGOCIO_TELEFONO`, `NEGOCIO_INSTAGRAM`, `NEGOCIO_FACEBOOK`, `NEGOCIO_RETIRO`,
`NEGOCIO_ZONA`, `NEGOCIO_KICKER`, `NEGOCIO_TITULAR`, `NEGOCIO_ENCUENTRENOS` ("|" = salto de línea), `NEGOCIO_LOGO_URL`, `NEGOCIO_PORTADA_URL`,
`NEGOCIO_UBICACION` (lat,lng: mapa y salida del reparto), `COLOR_PRIMARIO`, `COLOR_ACENTO`, `COLOR_OSCURO`/`OSCURO2`/`MEDIO`/`BORDE`/`SUAVE`/`SUAVE2`,
`RUBRO` (finca/restaurante/psicologia/peluqueria/tienda), `MODULOS`, `APP_PREFIJO` (Ecoltura = `ecoltura`), `MODO_DEMO`, `DB_SSLMODE` (por defecto `require`).
Contraseña de entrada al demo: en variable de Railway (nunca aquí).
**Raw Editor de Railway:** `#` es comentario → colores **sin #** (ej. `COLOR_PRIMARIO=3B6D11`; con # el demo salió azul).

---

## 5. Tecnología, mapa del código y convenciones

### 5.1 Stack
Python 3.12 · Flask 3.0 · psycopg2 2.9.9 (pool propio en `db/conexion.py`, zona `America/Costa_Rica`) · gunicorn 21.2 · Jinja ·
htmx (boost en `#main-content`; en formularios POST que redirigen se usa `hx-boost="false"`) · Bootstrap 5.3 + bootstrap-icons (CDN) ·
pywebpush · reportlab (PDF) · webauthn (Face ID/huella) · Pillow (imágenes, comprobante, logos con iniciales).

### 5.2 Convenciones
- **Sin migraciones**: cada módulo tiene `asegurar_tablas()` con `CREATE TABLE IF NOT EXISTS` / `ADD COLUMN IF NOT EXISTS`, que corre al arrancar.
- Conexión: `with obtener_conexion() as conn: cur = conn.cursor()`.
- **CRLF** en casi todos los archivos (salvo `web_pedido.html` y `cuenta_clave.html`). Al editar con scripts: pasar a LF, editar, volver a CRLF.
- Hora de Costa Rica: `datetime.utcnow() - timedelta(hours=6)` / `_ahora_cr()`; en SQL `LOCALTIMESTAMP`.
- Plantillas de la plataforma reciben `MARCA` (nombre, colores, retiro…) y usan `negocio.marca()`, `negocio.sitio()`, `negocio.activo(m)`, `negocio.modo_demo()`.

### 5.3 Mapa del código
| Archivo | Qué hace |
|---|---|
| `app.py` | Arranque, blueprints, separación tienda/Admin, inicio de sesión, menú (`MENU_INICIO`, `MENU_GRUPOS`), `/menu`, `/inicio/datos`, `/api/version`. Plataforma: `/marca/*`, `_RUTAS_MODULO` |
| `db/conexion.py` | Pool, `obtener_conexion()` |
| `db/esquema.py` | (plataforma) tablas base para una base vacía |
| `modulos/inicio.py` | Inicio del Admin: cifras Hoy/Semana/Mes, "Por hacer", pedidos recientes, reparto de hoy |
| `modulos/pedidos.py` | Kanban de pedidos, seguimiento (Preparando → Alistado → Listo), convertir en venta, PDFs (lista de preparación, hojas por proveedor, hoja por pedido) |
| `modulos/reparto.py` | Pantalla del repartidor, orden de ruta (Google/ORS/línea recta), iniciar entrega, entregar, cierre del día, ETA |
| `modulos/whatsapp_avisos.py` | Envío de plantillas (Meta directo; antes Dualhook de respaldo) |
| `modulos/whatsapp.py` | Webhook `/api/whatsapp/webhook`, conexión de la app de Meta, `/admin/whatsapp/meta` |
| `modulos/whatsapp_carrito.py` | Carrito del catálogo de WhatsApp → pedido |
| `modulos/comprobante_img.py` | PNG del comprobante (`ID_EXPRESS = 118`) |
| `modulos/listas_precios.py` | Listas de precios por cliente |
| `modulos/iva.py` | IVA por producto |
| `modulos/correo.py` | Correo de confirmación del pedido |
| `modulos/tienda/web_publica.py` | Tienda pública, API de pedidos, Mi pedido, comprobante, `catalogo-whatsapp.csv` |
| `modulos/tienda/cuentas.py` | Cuentas de clientes de la tienda |
| `modulos/ventas_registrar.py`, `ventas_historial.py`, `ventas_ticket.py`, `ventas_anular.py`, `ventas_menu.py` | Ventas |
| `modulos/clientes.py`, `recordatorios.py` | Clientes y recordatorios por WhatsApp |
| `modulos/productos.py` | Catálogo, costeo, **precios sugeridos**, `precios_pendientes()`, "¿Cómo se compra?" |
| `modulos/compras.py` | Compras, editar, buscar, aviso, **inconsistencias / cuadre**, equivalencias |
| `modulos/inventario.py`, `saldo.py`, `proveedores.py`, `categorias.py` | Inventario, saldo, proveedores, categorías |
| `modulos/contabilidad.py` | Catálogo de cuentas, movimientos, estado de resultados |
| `modulos/trafico.py` | Visitas a la tienda y publicidad |
| `modulos/visitas.py` | Reservas de visitas/talleres a la finca |
| `modulos/passkeys.py`, `push.py` | Face ID/huella; notificaciones push |
| `modulos/negocio.py`, `demo.py`, `mi_negocio.py` | (solo plataforma) marca/módulos, datos de demo, subir logo/fotos |
| `templates/` | Pantallas Admin; `templates/tienda/` la tienda; `base.html` encabezado y barra inferior |

### 5.4 Menú del Admin
Barra (compu) / barra inferior (celular): **Inicio · Pedidos · Reparto · Vender · Más**.
- **Clientes**: Clientes, Recordatorios.
- **Inventario**: Productos, Listas de precios, Compras, Proveedores, Registrar cosecha (semanal), Saldo actual.
- **Ventas**: Registrar venta, Anular venta, Historial de ventas, Visitas a la tienda.
- **Contabilidad**: catálogo, movimientos, estado de resultados.
- **Más**: lo anterior + Face ID y huella; en la plataforma también Mi negocio y Reiniciar demo.

---

## 6. Base de datos

Sin migraciones; todas con `id` serial salvo donde se indica. Estructura sacada de producción (14 dic) + lo agregado después.

**Pedidos y reparto**
| Tabla | Columnas |
|---|---|
| `pedidos` | cliente_id, nombre_contacto, cedula, celular, notas ("📍 …" + notas), total_estimado, estado (Pendiente/Resuelto), venta_id, creado, gestionado, descuento_tipo, descuento_valor, seguimiento (Preparando/Alistado/Listo), token, modificado, modificado_en, pagado_en, lat, lng, entrega_fallida, entrega_fallida_en, entregado_reparto, pago_reparto (efectivo/sinpe/no), entrega (domicilio/feria/directa), orden_reparto, lista_precios_id, en_ruta_en, eta, eta_aviso |
| `pedidos_detalle` | pedido_id, producto_id, cantidad, precio_unitario, descuento_tipo, descuento_valor |

**Ventas e inventario**
| Tabla | Columnas |
|---|---|
| `ventas` | cliente_id, fecha_venta, subtotal, descuento, iva, total, metodo_pago ("Por cobrar" = pendiente), estado ("Anulado" = anulada), sinpe_pendiente |
| `ventas_detalle` | venta_id, producto_id, cantidad, precio_unitario, subtotal_linea, descuento, total_linea, iva_pct, iva_monto |
| `inventario_movimientos` | producto_id, fecha, tipo ('C' = compra), cantidad, referencia, venta_id, compra_id |
| `inventario_semanal` | producto_id, fecha_semana, cantidad_disponible |

**Productos y precios**
| Tabla | Columnas |
|---|---|
| `productos` | nombre, categoria, unidad ('gramo' = por peso), descripcion, imagen, precio (con IVA), visible_web, grupo_id, grupo_nombre, nombre_variante, destacado, regenerativo, iva_pct, costo_manual, margen_pct, **se_compra_directo, produccion_propia, es_preparado** (20-dic) |
| `categorias` | nombre, orden |
| `producto_fotos` | (sin id) producto_id, imagen (bytea), mime, actualizado |
| `producto_pesos` | producto_id, gramos, orden |
| `listas_precios` | nombre, descuento_pct, activa, desde, hasta, creada |
| `listas_precios_detalle` | (sin id) lista_id, producto_id, precio |
| `producto_equivalencias` (20-dic) | **producto_id PK**, base_id, factor — "1 de producto_id = factor de base_id" (factor en gramos si la base va por gramo) |

**Clientes y cuentas**
| Tabla | Columnas |
|---|---|
| `clientes` | nombre, cedula, direccion, celular, cliente_feria, cliente_domicilio, cliente_suscripcion, cliente_sin_modelo_venta, dias_recordatorio, correo, lat, lng, lista_precios_id, apodo |
| `cuentas_clientes` | cliente_id, correo, nombre, celular, clave_hash, verificada, token_verificar(_hasta), token_clave(_hasta), activa, creada, ultimo_ingreso |
| `push_subscriptions` | cliente_id, endpoint, p256dh, auth, tipo, activo, creado, celular |
| `notificaciones_historial` | cliente_id, mensaje, enviado, creado, leido, canal ('whatsapp' para recordatorios) |

**Compras y proveedores**
| Tabla | Columnas |
|---|---|
| `proveedores` | nombre, telefono, creado, cedula |
| `producto_proveedores` | (sin id) producto_id, proveedor_id, oficial |
| `compras` | fecha, proveedor_id, proveedor_nombre, proveedor_cedula, con_factura, factura, subtotal (bruto), descuento, iva, total, nota, estado ('Anulada'), creado |
| `compras_detalle` | compra_id, producto_id, cantidad, costo_unitario NUMERIC(14,4), descuento, iva_pct, subtotal (base tras descuento), iva, total, **revisada** (20-dic) |
| `cuadre_semanal` (20-dic) | PK (grupo_id, semana), finca (cantidad confirmada de la finca), ok (sin uso) |
| `finca_confirmaciones` (20-dic) | producto_id PK, hasta — de una versión anterior, **ya no se usa** |

**Contabilidad**
| Tabla | Columnas |
|---|---|
| `cuentas` | nombre, seccion, padre_id, orden, activa, clave |
| `movimientos` | fecha, cuenta_id, monto, nota, creado |

**WhatsApp, tráfico, visitas y sistema**
| Tabla | Columnas |
|---|---|
| `whatsapp_mensajes` | recibido, wamid (único), direccion (entrante/saliente), telefono, nombre, tipo, **texto** (lo enviado), estado ('simulado' en demo), **datos** (JSON con la respuesta de Meta; `_via`), pedido_id, plantilla |
| `trafico_web` | dia, visitante, evento, fuente, campana, cliente_id, aparato, sistema, hora, creado |
| `trafico_productos`, `trafico_busquedas`, `trafico_tiempo`, `trafico_excluir`, `trafico_excluir_visitante` | Productos abiertos/agregados, búsquedas, tiempos, exclusiones |
| `visitas_fechas` | fecha, cupos, activa |
| `visitas_reservas` | fecha_id, nombre, celular, personas, estado, creado |
| `passkeys` | credential_id, public_key, sign_count, rol, nombre, creado, ultimo_uso |
| `versiones` | (sin id) numero, commit_sha, creado_en |
| `resenas` (20-dic) | pedido_id UNIQUE, cliente_id, puntos (estrellas 1–5; 0 = descartó), entrega (1 👍 / -1 👎 / vacío), etiquetas, comentario, creado, actualizado, atendida |
| `ajustes_hechos` | Marcas de ajustes de una sola vez (ej. `dias_recordatorio_todos_auto`) |
| `marca_archivos` | (plataforma) logo, logo_blanco, icono, portada subidos en Mi negocio |
| `demo_marca` | (plataforma) candado: marca que la base es de demo |

**Ids y valores clave**
- **Producto 118 = "Express" / "Envío a domicilio"** (`ID_EXPRESS`). Excluido de todas las revisiones de compras.
- **Producto 104 = "Venta Feria"**: cobro global de ventas rápidas en feria (no se mete producto por producto). Marcado preparado.
- Íconos de la pestaña (plataforma): `/marca/icono-64.png?v={{ MARCA_V }}`; `MARCA_V` cambia al subir un logo/ícono en Mi negocio (`negocio.version_archivos()`), así el navegador no se queda con el ícono viejo (antes mostraba las iniciales).
- Productos por peso: **se guardan en gramos**; en compras se escriben **en kg y ₡/kg**; en la tienda y el catálogo de WhatsApp se muestran **por kilo**.
- `pedidos.entrega`: domicilio / feria / directa.

---

## 7. WhatsApp

### 7.1 Meta
- Portafolio **`ecoltura_cr`**, app **"Ecoltura Avisos"**, usuario del sistema **`ecoltura-api`** (acceso total a la app y a la cuenta).
- Webhook → `https://admin.ecoltura.com/api/whatsapp/webhook` (**solo producción** recibe). Campos: `messages`, `smb_message_echoes`, `account_update`, plantillas.
- Página de control `/admin/whatsapp/meta` (apps suscritas; `?accion=suscribir`).
- **Coexistencia**: el socio sigue usando WhatsApp Business en el celular. Si pasa ~14 días sin abrirlo, Meta corta la conexión.
  Un número con coexistencia no se desregistra por API; lo cortan: desconectar desde el celular, inactividad o bloqueo.
- Meta a veces retiene 1–2 min las plantillas ("held_for_quality_assessment"): normal.
- En pruebas solo se manda a `WHATSAPP_SOLO_A`. El botón de las plantillas siempre lleva a www.ecoltura.com.

### 7.2 Plantillas (es_CR con respaldo es)
`pedido_recibido`, `pedido_actualizado`, `pedido_cancelado`, `pedido_entregado`, `pedido_en_camino` (vieja, respaldo),
`pedido_en_ruta` (con imagen del comprobante, hora y botón "Ver mi pedido").
**Versiones en vos** (16-dic): `pedido_recibido_vos`, `pedido_actualizado_vos`, `pedido_en_ruta_vos`, `pedido_cancelado_vos`, `pedido_entregado_vos`.
El código intenta primero `_vos` y si no está aprobada usa la vieja.
- **El parámetro de `pedido_en_ruta` debe ser una HORA** ("a las 11:57 a. m."). La plantilla es texto fijo; un bug producía "llega a las en unos 9 minutos".
- **Cuándo se manda WhatsApp de un pedido:** al **pedir**, al **iniciar entrega**, al **cancelar**, al **actualizar** y al **entregar**. **Nunca al alistar** ni al pasarlo a Reparto.

### 7.3 Envío y registro
`modulos/whatsapp_avisos.py`: con `META_WHATSAPP_TOKEN` sale directo por Meta. Cada envío queda en `whatsapp_mensajes`
(`texto` = lo enviado; `datos` = respuesta de Meta). En demo: estado `simulado`.

### 7.4 Catálogo de WhatsApp (15-dic)
- Lista para Meta: `https://www.ecoltura.com/catalogo-whatsapp.csv` (`productos_catalogo` en `web_publica.py`): productos visibles con precio y foto (propia o del grupo), sin el Express; por gramo se publica **por kilo**; `id` = id del producto.
- Commerce Manager: catálogo **Ecoltura**, portafolio `ecoltura_cr`, origen "Ecoltura web" que lee la lista **cada hora** (lo que se oculta en la web sale del catálogo). Conjuntos por categoría (Verduras, Frutas, Lácteos, Hierbas, Miel, Huevos, Otros) y **Destacados** (`custom_label_0 = destacado`).
- Variantes: `item_group_id` + `size` (grupos del Admin). WhatsApp igual las muestra separadas.
- **Huevos fuera del catálogo** (`CATEGORIAS_FUERA_DE_META`): Meta rechaza huevos/carne/pescado crudos; rechazos acumulados pueden restringir la cuenta.
- Conectado al número; ícono de catálogo en el chat: **No** (hasta abrirlo a clientes); "Añadir al carrito": **Sí**.
- Meta tarda horas la primera vez; "Orígenes de datos → Actualizar" acelera. Estado por producto en el Explorador de la API Graph (permiso `catalog_management`).
- El número es SMB (coexistencia): `{waba}/product_catalogs` no funciona por API.

### 7.5 Carrito → pedido (`modulos/whatsapp_carrito.py`, desde el webhook)
- Busca/crea al cliente por celular; aplica su lista de precios; por kilo × 1000 g; se suma al pedido en curso si hay.
- Pedido nuevo: botones **"A domicilio" / "Recoger en la feria"**. Domicilio agrega el Express y usa el punto guardado o pide ubicación.
- Con punto guardado: manda el pin y "¿Te lo llevamos a esta ubicación?" [Sí, a esa ubicación] [Otra ubicación] (la otra vale solo para ese pedido).
- Sin campo de notas: pregunta "¿Tenés alguna preferencia?" [Sin preferencias]; lo escrito en 30 min va a notas como "📝 …".
- Luego sale `pedido_recibido`. Mensajes libres dentro de las 24 h.
- Si escribe solo "catálogo", "menú" o "quiero pedir": lista por secciones (máx. 30, los más vendidos con existencia); no se repite en 10 min.
- Se prueba en producción con `WHATSAPP_CARRITOS` = celular de prueba (el webhook solo llega a producción).

### 7.6 Salida de Dualhook
- Ecoltura estaba en la prueba gratis; se canceló el 14-dic y terminó el **17-dic-2026** sin cobro. Número, cuenta y plantillas son de Ecoltura.
- No quitar a Dualhook a mano como socio en Meta; se retira solo. No usar su prueba gratis para conectar números de otros clientes.
- Tareas posteriores: ver §15 (secreto de la app, borrar `DUALHOOK_API_KEY`).

### 7.7 Recordatorios por WhatsApp
- Admin → Clientes → **Recordatorios**: arma la lista de a quién le toca; cada botón abre WhatsApp (wa.me) con el mensaje listo; al tocarlo queda "enviado" (`notificaciones_historial`, canal 'whatsapp'). Desde WhatsApp Business no cobra Meta.
- En la **compu**, los enlaces wa.me abren **WhatsApp Web** en una pestaña reutilizable (`whatsapp_web`) en vez de la app normal.
- `clientes.dias_recordatorio`: **vacío = automático** según historial (mediana entre compras, redondeada a semanas, 7–56; una sola compra = 7); **0 = no recordarle**.
  El 18-dic se pasaron **todos a automático** (vacío) salvo los que tenían 0 (ajuste `dias_recordatorio_todos_auto`).
- `clientes.apodo`: lo usa el mensaje ("Buenas … <apodo>"); si no hay, el primer nombre. El mensaje termina con el dominio de la tienda.
- Le toca: 2 días antes de cumplir su frecuencia desde la última compra; si se le recordó y no compró, otra vez al cumplirse desde ese aviso.
  No sale si tiene pedido Pendiente. **Más de 60 días sin comprar → lista aparte.**
- Pantalla (18-dic): **tablero de dos columnas "Por recordar" / "Recordados"** con "Ya le recordé" (sin mandar) y "Devolver a por recordar";
  sin pestañas Individual/Historial; carga sola; **buscador fijo** arriba (`.buscar-fijo`, franja blanca solo cuando está pegado, clase `.pegado`).

---

## 8. Tienda pública (www.ecoltura.com)
- Tienda en **vos**. Letra de la tienda: **no se cambia** (se rechazó el cambio).
- Cuentas de clientes (correo/clave), "Mi pedido" con enlace por token, comprobante PNG.
- Listas de precios por cliente: el **% de descuento** lo ve el cliente en la tienda y comprobantes; el **precio fijo** no.
- **Píxel de Meta** (solo producción): PageView, AddToCart, InitiateCheckout, Purchase.
- **Visitas a la tienda** (16-dic, `modulos/trafico.py`, Admin → Ventas → Visitas a la tienda): embudo (entraron → carrito → empezaron → pidieron),
  gráfico por día/semana/mes, rango de fechas, nuevos vs. que volvieron, hora y día, aparato, fuentes y campañas, productos más abiertos/agregados,
  búsquedas ("No lo tenemos" = 0 resultados), clientes conocidos con última visita y "No terminó".
  Visitante = código al azar (sin IP); bots/headless no cuentan. Cliente conocido: sesión o celular guardado (`ecoltura_cliente`) tras un pedido.
- **Enlaces cortos:** `ecoltura.com/ig`, `/fb`, `/wa`, `/go`, `/tk` y `/<red>/<nombre-anuncio>` → `/?utm_source=…&utm_campaign=…` (la tienda limpia la barra; deja `fbclid`/`gclid`).
- **No contar aparatos de la casa:** abrir `ecoltura.com/?no_contar=1` en cada aparato (`?contar=1` revierte). Tampoco carga el Píxel.
- Publicidad: segmentar San Ramón y Palmares; cada anuncio con su enlace con nombre.
- **Reseñas del pedido (20-dic, estilo Uber Eats, sutil)** — `modulos/resenas.py`, bloque al final de `templates/tienda/web_index.html`:
  - Al abrir la tienda (3 s después, una vez por visita) sale una **franja pequeña abajo**: "⭐ ¿Qué tal tu pedido? · Del domingo · calificalo en 10 segundos · Calificar ›".
    No tapa nada. Su ✕ la esconde **solo en esa visita**.
  - Al tocarla se abre la **pantalla completa estilo Uber**: "Calificá tu pedido", "Ecoltura · dom, 20 de dic a las 2:20 p. m.", fotos en círculos, productos y total;
    **"¿Cómo te fue con la entrega?"** 👎/👍 (solo si fue a domicilio); **"¿Qué te parecieron los productos?"** 1–5 estrellas (obligatorio: si no, las estrellas se sacuden y avisa);
    al elegir estrellas salen opciones (≥4: Todo fresco, Llegó a tiempo, Buen trato, Bien empacado; ≤3: Llegó tarde, Faltó algo, Algo no estaba bien, Mal empacado);
    comentario opcional; **Enviar** → "🌱 ¡Gracias por contarnos!". (Se descartó la primera versión con caritas: al dueño no le gustó.)
  - **"Ahora no"** o ✕ de la pantalla → `puntos = 0`, no vuelve a salir para ese pedido.
  - **Solo el último pedido** (`estado = 'Resuelto'`), sin límite de días. Si ya se calificó o se descartó, **no sale nada**, aunque haya pedidos viejos sin calificar.
  - **Identidad** (nunca solo por celular): sesión de cuenta, o el **token secreto** del último pedido guardado en el celular (`localStorage eco_ultimo_token`, se guarda al pedir;
    respaldo `ecoltura_pedido`), o la suscripción de notificaciones. Guardar solo acepta el último pedido de ese cliente.
  - APIs públicas (bajo `/api/pedido/`): `POST /api/pedido/resena/pendiente` y `POST /api/pedido/resena/guardar`.
  - **Mala reseña** = 1–2 estrellas **o** 👎 en la entrega → alerta roja en Inicio ("Clientes que no quedaron contentos").
    3 estrellas o más con 👍 (o sin calificar entrega) se guarda pero **no** alerta. La alerta se quita con **"Ya lo atendí"** en cada reseña.
    (Si se quiere alertar también con 3 estrellas: cambiar `BETWEEN 1 AND 2` por `BETWEEN 1 AND 3` en `modulos/resenas.py`.)
  - **Dónde se leen los comentarios:** Admin → Más → Clientes → **Reseñas** (`/admin/resenas`).
  - Tabla `resenas` (§6). No se muestran al público (por ahora).

---

## 9. Admin: pantallas y cómo funcionan

### 9.1 Encabezado
- **Compu:** blanco con logo de color, "ECOLTURA / AGRICULTURA REGENERATIVA", pestañas, hora, campana, salir. **Sin sombra** (se quitó 20-dic).
- **Celular (<992 px):** **todo el encabezado en el color de la marca** (verde Ecoltura), **logo blanco** (`static/img/ecoltura-logo-blanco.png`; en plataforma `/marca/logo-blanco.png`),
  textos blancos y botones con borde blanco (como las apps de banco). La zona de hora/batería también es verde (`.navbar::before` con `safe-area-inset-top`).
  iOS difumina el borde de arriba de las web-apps: no se puede quitar; con el encabezado de un solo color casi no se nota.
- `apple-mobile-web-app-status-bar-style = black-translucent`; `theme-color` = verde de la marca.

### 9.2 Inicio
- Cifras **Hoy / Semana / Mes**: ventas (vs. período anterior), pedidos web, ticket promedio, por cobrar.
- **Por hacer** (cada fila sale solo si su número > 0; si no hay nada: "Todo al día. No hay nada pendiente 🌱"), en este orden:
  0. 🔴 **Clientes que no quedaron contentos** (roja con latido) — reseñas malas (1–2 estrellas o 👎 entrega) sin atender → `/admin/resenas?ver=atender`.
  1. 🔴 **Compras y productos por revisar** (franja roja con latido) — "N compras raras · N productos sin configurar · N vendidos de más" → Compras `#revisar`.
  2. 🔴 **Precios sugeridos sin aplicar** (roja con latido) — "Cambió el costo de N productos: revisá si conviene actualizar el precio" → `/productos/precios`.
     Cuenta productos con costo y margen cuyo precio ≠ sugerido (redondeo ₡50). `precios_pendientes()`.
  3. 🟡 **Ventas por cobrar** (franja amarilla, sin latido) — "₡X pendientes de pago · la más vieja del dd/mm (hace N días)".
  4. Normales: pedidos por alistar, listos para repartir, sin ubicación (urgente), para recoger en la feria, entregas fallidas, SINPE por confirmar, pedidos que el cliente cambió, visitas por confirmar.
- El **latido** usa solo `box-shadow` (no `transform: scale`, que en iPhone hacía ver borrosa la pantalla).
- Pedidos recientes y tarjeta "Reparto de hoy".

### 9.3 Pedidos
Kanban, seguimiento Preparando → Alistado → Listo, convertir en venta, PDFs (lista de preparación, hojas por proveedor, hoja por pedido). Alistar **no** manda WhatsApp.

### 9.4 Reparto
- Tarjeta verde **"AHORA · 3 DE 5"** para la entrega que toca; demás en filas (un toque abre; mantener presionado reordena); "Entregados hoy" plegado; enlace a Cierre del día.
- **Iniciar entrega → Sí, salir**: WhatsApp al cliente con hora y comprobante. Luego: Abrir Google Maps → **Ya lo entregué** → cómo pagó. "No voy todavía" deshace sin mandar nada.
- **Origen de la ruta**: GPS del repartidor; si no hay GPS útil, la **última entrega iniciada hoy**; la **finca** solo si no hay ninguna.
- **GPS** (18-dic): `watchPosition` hasta 8 s, se queda con la mejor lectura, para a los 25 m de precisión; se **rechaza precisión > 200 m**;
  pide ubicación salvo permiso denegado; el botón de confirmar espera la ubicación ("Ubicando…"). El repartidor usa **Android**.
- **Tiempos**: Google Route Matrix con tráfico (`GOOGLE_MAPS_KEY`), caché de pares **10 min** (`_PAR_VIGENCIA`), que **se borra al marcar entregado** (recalcula con tráfico actual). Respaldo ORS o línea recta.
- **Texto de llegada** en pantalla: ≤2 min "en un par de minutos"; <15 min "en unos N minutos"; si no, la hora. Encabezado: "falta ~X de manejo". **WhatsApp: siempre la hora exacta.**
- Comprobante solo con "va en camino", no con "entregado". La invitación a pagar va en el texto de la plantilla.

### 9.5 Ventas
Registrar venta (venta directa), Anular venta, Historial de ventas, Visitas a la tienda. "Por cobrar" = `metodo_pago = 'Por cobrar'`; SINPE pendiente aparte.

### 9.6 Clientes
Ficha con lista de precios, apodo, días de recordatorio, ubicación. Recordatorios (§7.7).

### 9.6b Reseñas (Clientes → Reseñas, `/admin/resenas`)
Promedio, total, por atender; filtro Todas / Por atender; cada reseña con estrellas, 👍/👎 de entrega, cliente, pedido, opciones y comentario;
las malas sin atender en rojo con **Escribirle** (WhatsApp) y **Ya lo atendí**.

### 9.7 Inventario
- **Productos**: catálogo; Editar incluye costeo y **"¿Cómo se compra?"** (§10).
- **Precios sugeridos** (`/productos/precios`): costo (promedio de compras o costo manual) + margen + IVA, redondeado (0/10/50/100); aplicar a los escogidos.
- **Listas de precios**, **Proveedores**, **Registrar cosecha** (semanal), **Saldo actual**.
- **Compras**: ver §10.

### 9.8 Contabilidad
Catálogo de cuentas, movimientos, **estado de resultados** (las compras anuladas no cuentan).

### 9.9 Reportes
Están repartidos (Inicio, Historial de ventas, Visitas a la tienda, Contabilidad, Saldo, Compras, Cierre de reparto, PDFs de pedidos).
Se propuso juntarlos en una sección "Reportes"; **el dueño decidió dejarlos como están. NO tocar.**

---

## 10. Compras vs ventas (20-dic) — detalle completo

### 10.1 Pantalla de Compras (`/inventario/compras`)
- **Buscador**: producto o proveedor + Desde/Hasta; con filtro el resumen dice "Resultado de la búsqueda" (total de no anuladas; hasta 500 filas).
- **Cuadro rojo "Para revisar (N)"** (`id="revisar"`), en celular las filas se apilan (texto arriba, botones abajo):
  1. **Compras con datos raros** (últimos 45 días, no anuladas, no revisadas): botones **Corregir** (rojo, abre Editar compra) y **Está bien** (marca `compras_detalle.revisada`).
     Criterios: costo ≤ 0; ≥ 50 kg en producto por gramo; o (con ≥3 compras en 180 días) cantidad > 10× la mediana, costo > 4× o < ¼ de la mediana.
  2. **Se vendió más de lo que se compró (por semana)** — cuadre (§10.5).
  3. **Productos nuevos: decí cómo se compran** — botones **Se compra así / Sale de otro producto** (formulario vacío: "Sale de" + "1 de este es", kg si la base va por peso) / **Lo producimos nosotros**.
     Sin sugerencias automáticas (el dueño las rechazó: confunden).
  - Tras cada botón: **barra verde "✔ Guardado: … ↩ Deshacer"**.
  - Plegables: **"Productos ya configurados"** (con "Cambiar") y **"Equivalencias guardadas"** (con "Quitar").
- **Detalle de compra**: botón **Editar compra** (no en anuladas) y **Anular compra**.

### 10.2 Registrar / Editar compra (`compras_nueva.html`)
- Proveedor (buscar o nuevo con cédula 9–12 dígitos), Factura electrónica o Sin factura (menudeo), fecha, productos, nota.
- Productos por gramo se escriben en **kg** y **₡/kg**.
- **Sin preguntas para el personal** (se probó un cuadro amarillo con sugerencias de equivalencia y se descartó por confuso; el código existe pero `variante=None`).
- **"Falta la compra"** abre esta pantalla con el producto ya agregado (`?producto=ID`; si tiene equivalencia, agrega la base).
- **Editar compra** (`/inventario/compras/<id>/editar`): mismo formulario lleno; al guardar (`compra_id` en el JSON) se sacan del stock las líneas viejas
  (movimiento 'C' negativo "Edición de compra #N (antes)"), se borran, entran las nuevas ("(ahora)"), se actualiza el encabezado y **se conserva el número**;
  si la fecha no cambió se conserva la hora; el chequeo de factura duplicada se salta a sí misma.
- **Aviso antes de guardar** (`POST /inventario/compras/api/revisar`): modal con diseño Ecoltura "Ojo, esto se ve raro" + lista;
  **"No, voy a corregir"** (verde, opción segura) / **"Sí, está bien, guardar así"**; no se cierra tocando afuera. Mismos criterios que "datos raros".
- La barra con Total y Guardar se esconde mientras se escribe **solo en celular** (teclado).

### 10.3 Configuración de cada producto
Columnas en `productos` + tabla `producto_equivalencias`. Se configura en el cuadro rojo o en **Productos → Editar → "¿Cómo se compra?"**:
Sin definir · **Se compra así** (`se_compra_directo`) · **Sale de otro producto** (equivalencia) · **Lo producimos en la finca (a veces se compra)** (`produccion_propia`) ·
**Preparado por nosotros** (`produccion_propia` + `es_preparado`).
- "Producido por nosotros" **no impide registrar compras** (productos mixtos: a veces se compran).
- **Sin configurar** = no es 118, no propio, no directo, sin equivalencia, **nunca comprado**, y (visible en la tienda o vendido en 60 días).
- **Reglas acordadas:**
  - Si en la tienda hay **dos productos distintos**, se compran **por separado** (ej. "Pepino" y "Pepino Libre de Químicos").
  - **Tamaños** (pequeño/mediano/grande) que solo se compran en un tamaño: equivalencia **1 a 1** (advertencia: el costo de la pequeña toma el de la grande).
  - El personal **nunca** configura equivalencias; lo hace el dueño una vez.
  - Batidos/ensaladas = **preparados** (a futuro, recetas).

### 10.4 Configuración cargada en producción (20-dic)
**Equivalencias** (variante (id) → base, factor):
1/2 Cartón de Huevos (79) y Medio Cartón de Huevos (7) → Cartón de Huevos × 0.5 · Brocoli Unidad (130) → Brocoli 400 g ·
1/2 K Cherry (80) → Tomate Cherry 500 g · 1/2 K Frijoles Nuevos (74) → Frijoles Nuevos 500 g · 1/2 K Queso Huequitos (17) → Queso de Huequitos 500 g ·
Queso de Cabra 1/4 (124) → Queso de Cabra 250 g · 1/2 K Cantones (76) → Cantonés 500 g · Maíz Dulce 3x1500 (153) y Elote 3×1200 (205) → Elote × 3 ·
1/2 K Tomate (78) → Tomate Tradicional (84) 500 g · Piña Pequeña (69) → Piña Grande × 1 · Papaya pequeña (213) → Papaya mediana × 1 ·
Melón grande (115) → Melón pequeño × 1 · Guayaba pequeña (218) → Guayaba grande × 1.
**Preparados:** 30 Batido Verde, 172 Batido Verde + Extra, 209 Batido de remolacha, 133 Batido Listo, 31/32 Ensalada Lista Grande/Pequeña,
197 Bolsita de Remolacha, 120 Picadillo Arracache, 190 Pesto, 143/142 Talleres, 148 Almácigo, 146 Brotes, 171 Frijol Nacido, 238 Caléndula en maceta, 230 Flores decorar, 104 Venta Feria.
**Finca (a veces se compra):** 24 Culantro Coyote, 81 Remolacha, 174 Pepino Libre de Químicos, 179 Acelga, 136 Gavilana, 82 Llantén, 243 Ruda.
**Se compran así:** el resto (incluye **lácteos de cabra** y hierbas 147, 206, 194, 188, 33, 244, 25, 245, 28, 39; y 84, 159, 200, 137, 119, 125, 164, 175, 178, 92, 217, 189).
**Duplicados ocultos sin uso** (no borrar, tienen ventas viejas): 7 Medio Cartón de Huevos, 180 Chile Jalapeño por kg.
⚠️ Verificar que el SQL de preparados/finca/hierbas se corrió **después** del despliegue que crea `es_preparado`.

### 10.5 Cuadre semanal (`inconsistencias()` en `modulos/compras.py`)
- **Por semana (lunes–domingo)**: vendido vs. comprado, en unidades del **producto base** (equivalencias aplicadas a ventas y compras).
- Revisa **semana pasada y actual**; trae la anterior para el **"sobró de antes"** (si se compró más de lo vendido, el sobrante pasa a la semana siguiente).
- Disponible = comprado + confirmado de finca + sobrante. **Faltante** = vendido − disponible. Se avisa si > 5 % de lo vendido.
- Excluye: 118, 104, preparados y productos sin configurar.
- Fila: "Semana del dd/mm · vendido X · comprado Y · [sobró de antes Z] · [finca W] · **faltan N**".
- Botones: **Falta la compra** (siempre) y, si es de la finca, **"Sí, N de la finca"** (suma a `cuadre_semanal.finca`, un toque).
- **No hay botón para descartar** ("Está bien así" se quitó: permitía esconder faltantes). Solo se limpia registrando la compra, confirmando finca o por sobrante real.
- No se usa inventario: el dueño confirmó que casi todo se compra y vende el mismo día; lo de la finca no se inventarea.

---

## 11. Plataforma: marca, módulos, Mi negocio, demo
- **Marca** (`modulos/negocio.py`): variables de §4.2. Sin logo → logo con **iniciales** (Pillow). Rutas `/marca/logo.png`, `/marca/logo-blanco.png`, íconos y manifiestos, sin caché.
- **Módulos** (`MODULOS`): tienda, pedidos, reparto, inventario, compras, listas_precios, contabilidad, recordatorios, visitas.
  Núcleo siempre: inicio, clientes, ventas, WhatsApp, inicio de sesión, marca. Sin `MODULOS` → los del `RUBRO`.
  Apagado → fuera del menú y rutas 404.
- **Mi negocio** (Admin → Más → Mi negocio): sube logo, logo blanco, ícono, portada (`marca_archivos`, caché 60 s por proceso) y **fotos en lote** (archivo = id, ej. `25.jpg`; no reemplaza existentes).
  Pruebas de Ecoltura ya tiene subidos sus logos, portada y fotos (134 fotos).
- **Demo** (`modulos/demo.py`): ≈23 productos, 45 clientes, ~300 ventas; `/demo/reiniciar` (Más → Reiniciar demo); candado `demo_marca` (nunca borra una base que no sea demo).
  `MODO_DEMO=1` simula WhatsApp/correo/push/pagos.
- **Familias**: Productos (finca, lácteos, restaurante) — hecha. Servicios con cita (psicología, peluquería) — pendiente.
- Mismos nombres de tablas y columnas que Ecoltura (para poder mudarla).
- Pruebas de humo hechas: 59 rutas sin error 500 y sin texto de Ecoltura; regresión con variables de Ecoltura ≈ idéntica.

---

## 12. Historial cronológico

- **≤14-dic**: Listas de precios por cliente; Reparto con tarjeta "AHORA", iniciar entrega con WhatsApp + comprobante, ruta con tráfico; comprobante PNG; anular venta con colores; Meta directo (token en Admin y tienda); webhook y `account_update`; Dualhook cancelado.
- **15-dic**: Catálogo de WhatsApp y carrito → pedido en producción, probado.
- **16-dic**: Todo en **vos** (plantillas `_vos`); Visitas a la tienda y enlaces cortos; Píxel de Meta; **nace la plataforma** (`plataforma-negocios`) y el **demo**.
- **17-dic**: Dualhook terminó. **Pruebas de Ecoltura pasa a la plataforma**. Demo en Railway con Postgres propio. Recordatorios por WhatsApp (apodo, días por historial).
- **18-dic**: Recordatorios: tablero Por recordar/Recordados, buscador fijo, WhatsApp Web en compu, todos a automático. Reparto: origen por última entrega, GPS preciso (rechaza >200 m), textos de llegada, **WhatsApp con hora exacta**, recálculo de tráfico al entregar.
- **19-dic**: análisis de rutas (zigzag) y de mensajes; se confirmó que alistar no manda WhatsApp.
- **20-dic**: Compras: buscador, Editar compra, aviso antes de guardar, cuadro rojo, configuración de productos, equivalencias, finca/preparados, **cuadre semanal**; carga de configuración en producción. Inicio: rojo/rojo/amarillo, desgloses, precios sugeridos. Encabezado sin sombra y **verde en celular**. Bitácora única. **Reseñas del pedido** en la tienda (franja sutil → pantalla estilo Uber, último pedido) con alerta en Inicio y pantalla en el Admin.

---

## 13. Decisiones tomadas
- Tienda, correos y WhatsApp en **vos** (antes WhatsApp iba en usted).
- No cambiar la letra de la tienda.
- Comprobante solo con "va en camino".
- Invitación a pagar en el texto de la plantilla, no en la imagen.
- WhatsApp de pedidos: pedir, iniciar entrega, cancelar, actualizar, entregar. **Nunca al alistar.**
- Plataforma: un código, una instalación por cliente, módulos por variable; Ecoltura será un cliente más. **Producción se muda cuando el dueño decida** (pruebas primero, ya hecho).
- **Desde el 20-dic, cada cambio actualiza esta bitácora** (va incluida en los zips).
- El **personal no ve equivalencias**; el dueño configura una vez. Registrar compra sin preguntas.
- **Sin botones para descartar faltantes.**
- **Reportes: no se tocan.**
- PDF de pedidos con menos hojas: **descartado** (se hizo localmente, no se subió).
- Proceso para clientes sin ubicación: **descartado**.
- Servicios con cita (psicología): **dentro de la plataforma**, no como proyecto aparte (cambió respecto a la idea original).

---

## 14. Hallazgos de datos
- **Estado de resultados de diciembre**: compras ≈ ₡1,45 M incluían ≈ ₡600 000 de **error del jengibre** (dos compras del 11-dic de 300 000 g a ₡1). Ganancia real estimada ≈ 39 % (no ≈ 4 %).
- Productos comprados por kg y vendidos por unidad (aguacate, ciruela, kiwi, mandarina, guayaba, brócoli) y tamaños distintos (papaya, piña, sandía, huevos): resueltos con equivalencias.
- Primer cuadre: ≈ 112 faltantes en 2 semanas → **muchas compras no se registran** (ej. Aguacate Hass vendido 21, comprado 0).
- Rutas del 18-dic: ETAs infladas por GPS que caía a la finca; zigzag en una zona (la tarde salió bien).

---

## 15. Pendientes / backlog

**Por confirmar (puede que ya estén hechos)**
- [ ] Recrear `WHATSAPP_APP_SECRET` en Admin de producción **solo** con el secreto de "Ecoltura Avisos" y **borrar `DUALHOOK_API_KEY`** de Admin y Mi Ecoltura.
- [ ] Pedido de prueba y mensaje entrante para confirmar todo sin Dualhook.
- [ ] Meta aprobó `pedido_en_ruta`/`_vos` → probar y borrar las plantillas viejas.
- [ ] `WHATSAPP_CARRITOS` = `todos` y anunciarlo; cancelar pedidos de prueba #309 y #311.

**Compras / costos**
- [ ] El dueño corrige: jengibre #51 y #78 (300 kg → 0.3 kg; ¿una repetida?), tomate #83 (¿55 o 5.5 kg?), cas #17 (¿500 o 5 kg?).
- [ ] Recetas para preparados (ingredientes por batido/ensalada → costo real y cuadre).
- [ ] Avisar también cuando se compra mucho más de lo vendido (pérdida).
- [ ] Que vender una variante rebaje el inventario de la base (solo si se usa inventario).

**Tienda / clientes / WhatsApp**
- [x] Reseñas tipo Uber Eats (20-dic). Pendiente opcional: mostrar el promedio al público en la tienda.
- [ ] Mostrar primero lo que el cliente compró o buscó antes. Repetir última compra.
- [ ] "buscar papaya" en WhatsApp y opciones de peso (500 g / 1 kg) en el catálogo.
- [ ] Foto de portada en el perfil de WhatsApp.
- [ ] Recordatorios: lista aparte para los atrasados más del doble de su ciclo (hoy es >60 días).
- [ ] Backlog viejo: paso 3 editable y quitar en el carrito (basurero + deshacer); notas tras "+ Agregar una preferencia"; serif en títulos (en pausa); calificación 1–5 en Mi pedido; video de bienvenida; pago con tarjeta por enlace después de alistado; Eco puntos; indicadores del kanban por período; "semana de venta" viernes 1 p. m. → viernes 1 p. m.; aviso de atraso / "sos el siguiente"; enviar cobro (decidido no por ahora).

**Diseño**
- [ ] Encabezado verde también en compu (ofrecido).

**Plataforma / negocio**
- [ ] Revisar seguridad del demo. Renombrar el proyecto del demo en Railway.
- [ ] Mudar producción de Ecoltura a `plataforma-negocios` (rama `main`), con variables y logo/portada/fotos en Mi negocio.
- [ ] Despliegues sin caída: Healthcheck Path `/api/version` y `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=15` en Admin y tienda (producción, pruebas, demo).
- [ ] Antes del primer cliente real: usuarios por persona, auditoría de cambios, respaldo por cliente, 2 pasos en GitHub/Railway.
- [ ] Rubros (palabras y módulos por rubro); páginas públicas por tipo (Tienda, Profesional, Salón, Restaurante; variable PAGINA).
- [ ] Mi negocio: cambiar nombre y colores desde la pantalla.
- [ ] Hoja de venta: instalación + mensualidad + módulos extra.
- [ ] Opcional: guardar origen de la ETA y precisión del GPS.

---

## 16. Trampas conocidas
- `git add -A` en ECOLTURA sube basura local → lista exacta siempre.
- Columna nueva no existe hasta desplegar → SQL manual después.
- Por gramo: base en gramos, pantalla de compras en kg; factores hacia bases por gramo **en gramos**.
- Raw Editor: `#` es comentario → colores sin #.
- `runtime.txt` debe ser `python-3.12`.
- Zips viejos pueden devolver archivos viejos (pasó con `runtime.txt`).
- CSS: `.cp-rv-fila a:first-child { color: inherit }` pisaba el color del botón Corregir; `.in-tarea .acc.urg` (verde) le ganaba al rojo → reglas más específicas.
- `transform: scale` animado en iPhone → pantalla borrosa; usar solo `box-shadow`.
- Plantilla `pedido_en_ruta`: el parámetro es una hora.
- El webhook de WhatsApp solo llega a producción.
- Coexistencia: si el celular no abre WhatsApp Business ~14 días, Meta corta.
- `MODO_DEMO=1` en el demo; `ENTORNO=pruebas` + `WHATSAPP_SOLO_A` en pruebas.
- Push a `main` reinicia tienda y Admin.
- En la app instalada del celular hay que cerrarla del todo para ver cambios; el favicon/logo puede quedar en caché del navegador.

---

## 17. Idea: servicios con cita (psicología y otros)
- Cliente piloto: una **psicóloga independiente** (inscrita en Hacienda).
- Lo que pidió: página pública con su biografía; Admin con clientes, citas, disponibilidad y reportes; recordatorios automáticos con reprogramar/cancelar;
  libros descargables por categoría; mensajes de celebración.
- Va **dentro de la plataforma** como familia "servicios con cita" (agenda, disponibilidad, citas en línea, recordatorios) + página pública tipo "Profesional".
  Campos propios de un rubro: módulo apagado por defecto, nunca copia del código.
- Precio pensado: **₡15.000/mes** (con precio de lanzamiento).
- WhatsApp con su mismo número: proveedor pagado o ser **Tech Provider** de Meta; alternativa barata: número aparte directo a Meta (~US$2/mes) o mensaje "de un toque" (gratis).
- Psicología requiere: notas cifradas, consentimiento informado, revisión legal (**Ley 8968** de protección de datos).
