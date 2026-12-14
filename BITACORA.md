# Bitácora de ECOLTURA

Documento de referencia del proyecto: cómo está armado, cómo se trabaja, qué se decidió y qué falta.
Actualizado: 14 de diciembre de 2026 (tarde).

> No guardar aquí contraseñas, llaves, URLs de base de datos ni datos de clientes.
> Las llaves viven solo en Railway (Variables).

---

## 1. Qué es

- **Tienda en línea** (www.ecoltura.com) y **Admin/ERP** (admin.ecoltura.com) para Ecoltura, agricultura regenerativa.
- Mismo código para los dos. Se separan por variables: la tienda tiene `SOLO_TIENDA=1`.
- Stack: Flask + PostgreSQL (psycopg2 con pool propio en `db/conexion.py`, zona horaria America/Costa_Rica), Jinja, htmx (boost en `#main-content`), Bootstrap 5.3, bootstrap-icons, gunicorn.
- Repositorio: GitHub `daarce09-spec/ecoltura-erp`. Carpeta local: `C:\Users\JDARCEA\Desktop\Apps\ECOLTURA`.

## 2. Railway

Proyecto **"Ecoltura"**:

| Ambiente | Servicio | Uso |
|---|---|---|
| production | **Mi Ecoltura** | Tienda (www.ecoltura.com) |
| production | **Admin** | Admin (admin.ecoltura.com) |
| staging | **Mi Ecoltura pruebas** | Tienda de pruebas |
| staging | **Admin pruebas** | Admin de pruebas (franja naranja "Entorno de pruebas") |

- La base de producción está en otro proyecto de Railway: **"Base Datos Ecoltura"**. Pruebas tiene su propio Postgres.
- Si un deploy sale **Skipped**: "Deploy latest commit".

## 3. Cómo se trabaja (flujo)

1. Claude entrega archivos; se copian a la carpeta del proyecto.
2. **Subir a pruebas:**
   ```
   cd C:\Users\JDARCEA\Desktop\Apps\ECOLTURA
   git checkout staging; git add <archivos por nombre>; git commit -m "..."; git push; git --no-pager log --oneline -3
   ```
3. Probar en pruebas.
4. **Pasar a producción:**
   ```
   git checkout main; git merge staging --no-edit; git push; git checkout staging; git merge main --no-edit; git push; git rev-parse --short staging; git rev-parse --short main
   ```
   Las dos últimas líneas deben dar el mismo código.

**Reglas:**
- Siempre `git add` **por nombre**. Nunca agregar archivos personales sin seguimiento: `comprimir_pesadas.py`, `modulos/comprimir_fotos_productos.py`, `Actualizar Ecoltura`, originales de fotos (`static/img/finca/originales/`, `static/img/productos_originales/`), etc.
- Usar `git --no-pager` (si se queda pegado en una pantalla con `:`, apretar `q`).
- Los archivos del proyecto usan finales de línea CRLF (salvo `web_pedido.html` y `cuenta_clave.html`).
- Nunca pegar contraseñas, llaves ni URLs de base de datos en el chat.
- Antes de una consulta que **escribe** datos en DBeaver, confirmar a qué base está conectado.

## 4. Variables importantes (solo los nombres)

| Variable | Dónde | Para qué |
|---|---|---|
| `ENTORNO=pruebas` | servicios de staging | Marca el ambiente de pruebas |
| `WHATSAPP_SOLO_A` | staging | Celulares a los que sí se manda WhatsApp en pruebas |
| `WHATSAPP_PHONE_ID` | Admin y tienda | Identificador del número en Meta |
| `META_WHATSAPP_TOKEN` | Admin y tienda | Llave permanente del usuario del sistema `ecoltura-api` (Meta directo) |
| `WHATSAPP_WABA_ID` | Admin (opcional) | Identificador de la cuenta de mensajes; solo lo usa la página `/admin/whatsapp/meta` |
| `WHATSAPP_VERIFY_TOKEN` | Admin | Clave para que Meta verifique el webhook |
| `WHATSAPP_APP_SECRET` | Admin | Secreto de la app "Ecoltura Avisos" (firma de los avisos). Acepta varios separados por coma |
| `DUALHOOK_API_KEY` | Admin y tienda | Respaldo mientras exista Dualhook (se quita al salir) |
| `GOOGLE_MAPS_KEY` | Admin | Tiempos con tráfico (Google Routes API) |
| `ORS_API_KEY` | Admin | Respaldo de tiempos por carretera sin tráfico |
| `TIENDA_URL`, `DOMINIO_PRINCIPAL` | — | Direcciones públicas |
| `SINPE_NUMERO` | — | Número de SINPE en comprobantes |

## 5. WhatsApp

- **Plantillas** (Meta, idioma es_CR con respaldo es):
  - `pedido_recibido`, `pedido_actualizado`, `pedido_cancelado`, `pedido_entregado`
  - `pedido_en_camino`: versión vieja, se usa solo de respaldo
  - `pedido_en_ruta`: nueva, con imagen del comprobante, hora aproximada y botón "Ver mi pedido" (**en revisión en Meta**)
- **Envío:** `modulos/whatsapp_avisos.py`. Si existe `META_WHATSAPP_TOKEN`, sale directo por Meta; si Meta rechaza la llave, reintenta por Dualhook. Cada envío queda en `whatsapp_mensajes` (en `datos` se anota `_via`: meta o dualhook).
- **Recepción:** `modulos/whatsapp.py`, webhook `/api/whatsapp/webhook` (respuestas, estados, y lo que Sandoval escribe desde el celular por coexistencia).
- **Meta (portafolio `ecoltura_cr`):** app "Ecoltura Avisos", usuario del sistema `ecoltura-api` con acceso total a la app y a la cuenta de WhatsApp. Campos del webhook activos: `messages`, `smb_message_echoes`, `account_update`, plantillas. Webhook apuntando a producción (`admin.ecoltura.com`). 
- Página de control: `/admin/whatsapp/meta` (ver apps suscritas) y `?accion=suscribir`.
- **Coexistencia:** Sandoval sigue usando WhatsApp Business en el celular. Tiene que abrirlo al menos cada pocos días: si pasa unos 14 días sin abrirlo, Meta corta la conexión.
- En pruebas no se manda a nadie salvo a `WHATSAPP_SOLO_A`. El botón de las plantillas siempre lleva a www.ecoltura.com.
- Meta a veces retiene 1 o 2 minutos los mensajes de plantilla ("held_for_quality_assessment"). Es normal.

### Salida de Dualhook
- Ecoltura estaba en la **prueba gratis**. El plan se canceló el 14 de diciembre y termina el **17 de diciembre de 2026**, sin cobro.
- Dualhook confirmó por soporte: el número, la cuenta y las plantillas son de Ecoltura y no se borran. Al cancelar, el servicio sigue hasta el 17 y ese día ellos quitan su app y su llave.
- Documentación de Meta: un número con coexistencia no se puede desregistrar por la API. Lo que corta la coexistencia es desconectarse desde el celular, inactividad (unos 14 días) o un bloqueo.
- No quitar a Dualhook como "socio" a mano en Meta; dejar que se retire solo.
- Dualhook no ofrece el servicio solo para conectar números ("onboarding-only"): no usar su prueba gratis con ese fin para otros clientes.

## 6. Funciones hechas (diciembre 2026)

- **Listas de precios por cliente** (Inventario → Listas de precios; se asignan en la ficha del cliente). Precio fijo o % de descuento. El % lo ve el cliente en la tienda y en los comprobantes; el precio fijo no.
- **Reparto:**
  - Tarjeta verde **"AHORA · 3 DE 5"** para la entrega que toca; las demás en filas simples (un toque abre la fila, mantener presionado reordena); "Entregados hoy" plegado; enlace a Cierre del día.
  - **Iniciar entrega → Sí, salir:** avisa por WhatsApp al cliente con la hora aproximada y el comprobante. Después: Abrir Google Maps → Ya lo entregué → cómo pagó.
  - "No voy todavía" deshace el inicio sin mandar nada.
  - Al pasar un pedido a Reparto ya **no** se manda WhatsApp.
  - Aviso arriba si el WhatsApp se mandó o por qué no.
- **Ruta:** se calcula desde donde va el repartidor (la casa en camino, o la última entregada hoy, o la finca) y se recalcula en cada entrega. Con `GOOGLE_MAPS_KEY` usa tráfico (Google Route Matrix, pares guardados 30 min). Tiempo mostrado en horas y minutos.
- **Comprobante en imagen** (`/pedido/<token>/comprobante.png`, Pillow + letra Inter): productos a precio normal, subtotal, descuento, IVA (incluido, según el % de cada producto) y total, más recordatorio de pago.
- **Anular venta:** colores de Ecoltura.

## 7. Decisiones

- Tienda en **vos**. Mensajes de WhatsApp en **usted**.
- No se cambia la letra de la tienda (se rechazó el cambio de tipografía).
- El comprobante va solo con "va en camino", no con "entregado".
- La invitación a pagar (efectivo o SINPE, nombre que aparece en SINPE) va en el texto de la plantilla, no en la imagen.

## 8. Para la IA que trabaje en este proyecto

### Cómo trabajar con José Daniel (Dani)
- Español sencillo, con **voseo** (costarricense). Respuestas cortas.
- **Un paso a la vez**, con el comando exacto de PowerShell listo para copiar. Se confunde si hay muchos pasos juntos.
- Pedir **capturas** para guiarlo en pantallas de Meta, Google o Railway.
- Él copia los archivos y hace git y Railway. Entregar archivos completos, no fragmentos para pegar.
- Antes de proponer cambios de diseño, mostrar un boceto o captura.
- Probar antes de entregar (pruebas automáticas o simulación de iPhone con Playwright).

### Mapa del código
| Archivo | Qué hace |
|---|---|
| `app.py` | Arranque, blueprints, separación tienda/Admin por variables, inicio de sesión, menú |
| `db/conexion.py` | Pool de conexiones (`obtener_conexion()`), zona horaria America/Costa_Rica |
| `modulos/pedidos.py` | Kanban de pedidos, seguimiento (Preparando → Alistado), convertir en venta, PDFs (lista de preparación, hojas por proveedor, hoja por pedido) |
| `modulos/reparto.py` | Pantalla del repartidor, orden de ruta (Google/ORS/línea recta), iniciar entrega, entregar, cierre |
| `modulos/whatsapp_avisos.py` | Envío de plantillas (Meta directo o Dualhook) |
| `modulos/whatsapp.py` | Webhook de WhatsApp y conexión de la app de Meta |
| `modulos/comprobante_img.py` | Imagen PNG del comprobante |
| `modulos/listas_precios.py` | Listas de precios por cliente |
| `modulos/iva.py` | IVA por producto (`iva_pct`, los precios ya lo incluyen) |
| `modulos/correo.py` | Correo de confirmación del pedido |
| `modulos/tienda/web_publica.py` | Tienda pública, API de pedidos, Mi pedido, comprobante.png |
| `modulos/tienda/cuentas.py` | Cuentas de clientes de la tienda |
| `modulos/ventas_*.py` | Registrar, historial, ticket y anular ventas |
| `modulos/inventario.py`, `compras.py`, `proveedores.py`, `productos.py` | Inventario, compras, proveedores, productos |
| `modulos/contabilidad.py`, `passkeys.py`, `push.py`, `recordatorios.py`, `visitas.py`, `inicio.py` | Contabilidad, Face ID, notificaciones, recordatorios, visitas, inicio del Admin |
| `templates/` | Pantallas (Jinja); `templates/tienda/` para la tienda |

### Datos (PostgreSQL)
- Tablas principales: `pedidos`, `pedidos_detalle`, `productos`, `clientes`, `ventas`, `ventas_detalle`, `listas_precios`, `listas_precios_detalle`, `whatsapp_mensajes`, `cuentas_clientes`, `proveedores`, `producto_proveedores`, `compras`, `movimientos`.
- **No hay migraciones:** cada módulo crea o completa sus tablas al arrancar con `CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`.
- `pedidos.estado`: `Pendiente` / `Resuelto` (entregado o vendido). `pedidos.seguimiento`: `Preparando`, `Alistado`, `Listo`. `pedidos.entrega`: `domicilio`, `feria`, `directa`.
- Columnas de reparto en `pedidos`: `lat`, `lng`, `orden_reparto`, `entrega_fallida`, `en_ruta_en`, `eta`, `eta_aviso`, `pago_reparto`, `token` (enlace público del pedido).
- El producto `id 118` ("Express") es el **envío**.
- Hora de Costa Rica en el código: `datetime.utcnow() - timedelta(hours=6)`.

### Estructura de tablas (producción, 14 dic 2026)

Sacada de la base de producción con `information_schema`. Todas tienen `id` serial salvo donde se indica.

**Pedidos y reparto**

| Tabla | Para qué | Columnas |
|---|---|---|
| `pedidos` | Pedidos de la tienda y del Admin | cliente_id, nombre_contacto, cedula, celular, notas (dirección "📍 …" + notas), total_estimado, estado (Pendiente/Resuelto), venta_id, creado, gestionado, descuento_tipo, descuento_valor, seguimiento (Preparando/Alistado/Listo), token, modificado, modificado_en, pagado_en, lat, lng, entrega_fallida, entrega_fallida_en, entregado_reparto, pago_reparto (efectivo/sinpe/no), entrega (domicilio/feria/directa), orden_reparto, lista_precios_id, en_ruta_en, eta, eta_aviso |
| `pedidos_detalle` | Líneas de cada pedido | pedido_id, producto_id, cantidad, precio_unitario, descuento_tipo, descuento_valor |

**Ventas e inventario**

| Tabla | Para qué | Columnas |
|---|---|---|
| `ventas` | Ventas (también las que salen de pedidos) | cliente_id, fecha_venta, subtotal, descuento, iva, total, metodo_pago, estado, sinpe_pendiente |
| `ventas_detalle` | Líneas de cada venta | venta_id, producto_id, cantidad, precio_unitario, subtotal_linea, descuento, total_linea, iva_pct, iva_monto |
| `inventario_movimientos` | Entradas y salidas de inventario | producto_id, fecha, tipo, cantidad, referencia, venta_id, compra_id |
| `inventario_semanal` | Disponible por semana | producto_id, fecha_semana, cantidad_disponible |

**Productos y precios**

| Tabla | Para qué | Columnas |
|---|---|---|
| `productos` | Catálogo (id 118 = "Express", el envío) | nombre, categoria, unidad, descripcion, imagen, precio (con IVA), visible_web, grupo_id, grupo_nombre, nombre_variante, destacado, regenerativo, iva_pct, costo_manual, margen_pct |
| `categorias` | Categorías de la tienda | nombre, orden |
| `producto_fotos` | Foto de cada producto (sin id: clave producto_id) | producto_id, imagen (bytea), mime, actualizado |
| `producto_pesos` | Opciones de peso por producto | producto_id, gramos, orden |
| `listas_precios` | Listas de precios por cliente | nombre, descuento_pct, activa, desde, hasta, creada |
| `listas_precios_detalle` | Precio fijo por producto en una lista (sin id) | lista_id, producto_id, precio |

**Clientes y cuentas**

| Tabla | Para qué | Columnas |
|---|---|---|
| `clientes` | Clientes | nombre, cedula, direccion, celular, cliente_feria, cliente_domicilio, cliente_suscripcion, cliente_sin_modelo_venta, dias_recordatorio, correo, lat, lng, lista_precios_id |
| `cuentas_clientes` | Cuentas de la tienda (inicio de sesión del cliente) | cliente_id, correo, nombre, celular, clave_hash, verificada, token_verificar, token_verificar_hasta, token_clave, token_clave_hasta, activa, creada, ultimo_ingreso |
| `push_subscriptions` | Notificaciones push (tienda y Admin) | cliente_id, endpoint, p256dh, auth, tipo, activo, creado, celular |
| `notificaciones_historial` | Historial de notificaciones al cliente | cliente_id, mensaje, enviado, creado, leido |

**Compras y proveedores**

| Tabla | Para qué | Columnas |
|---|---|---|
| `proveedores` | Proveedores | nombre, telefono, creado, cedula |
| `producto_proveedores` | Proveedor de cada producto (sin id) | producto_id, proveedor_id, oficial |
| `compras` | Compras a proveedores | fecha, proveedor_id, proveedor_nombre, proveedor_cedula, con_factura, factura, subtotal, descuento, iva, total, nota, estado, creado |
| `compras_detalle` | Líneas de cada compra | compra_id, producto_id, cantidad, costo_unitario, descuento, iva_pct, subtotal, iva, total |

**Contabilidad**

| Tabla | Para qué | Columnas |
|---|---|---|
| `cuentas` | Catálogo de cuentas contables | nombre, seccion, padre_id, orden, activa, clave |
| `movimientos` | Movimientos contables | fecha, cuenta_id, monto, nota, creado |

**WhatsApp, visitas y sistema**

| Tabla | Para qué | Columnas |
|---|---|---|
| `whatsapp_mensajes` | Todo lo que entra y sale por WhatsApp | recibido, wamid (único), direccion (entrante/saliente), telefono, nombre, tipo, texto, estado, datos (JSON; `_via` meta/dualhook), pedido_id, plantilla |
| `visitas_fechas` | Fechas de visitas/talleres a la finca | fecha, cupos, activa |
| `visitas_reservas` | Reservas de visitas | fecha_id, nombre, celular, personas, estado, creado |
| `passkeys` | Face ID / Windows Hello del Admin | credential_id, public_key, sign_count, rol, nombre, creado, ultimo_uso |
| `versiones` | Versión desplegada (sin id) | numero, commit_sha, creado_en |


## 9. Pendientes

**Ahora**
- [ ] Que Meta apruebe `pedido_en_ruta` y probar el mensaje completo.
- [x] Producción: `GOOGLE_MAPS_KEY` en Admin; `META_WHATSAPP_TOKEN` en Admin y Mi Ecoltura. Tienda y Admin ya mandan por Meta (14 dic).
- [x] Webhook de la app "Ecoltura Avisos" apuntando a `https://admin.ecoltura.com/api/whatsapp/webhook` (14 dic).
- [x] Campo `account_update` activado en el webhook (14 dic).
- [x] Plan de Dualhook cancelado (14 dic): termina el 17 dic 2026, sin cobro.
- [ ] El 17 o 18: pedido de prueba y mensaje entrante para revisar que todo siga funcionando sin Dualhook.
- [ ] **El 17, después de que Dualhook se retire:** crear de nuevo `WHATSAPP_APP_SECRET` en el Admin de producción, **solo** con el secreto de la app "Ecoltura Avisos" (se borró el 14 porque el valor combinado rechazaba los avisos con 403), y borrar `DUALHOOK_API_KEY` de Admin y Mi Ecoltura.
- [ ] Lista de preparación: menos espacio entre renglones para ahorrar hojas (esperando a Sandoval: ¿una hoja por pedido o varios por hoja?).

**Backlog**
1. Paso 3 editable y quitar en el carrito (basurero en cantidad 1 + deshacer)
2. Notas detrás de "+ Agregar una preferencia"
3. Repetir última compra
4. Prueba de letra serif en títulos grandes (en pausa)
5. Calificación 1–5 en Mi pedido
6. Video de bienvenida en el primer pedido
7. Pago con tarjeta por enlace después de alistado
8. Eco puntos
9. Indicadores del kanban con filtro de período
10. "Semana de venta" (viernes 1 p. m. → viernes 1 p. m.) en todo el Admin
11. Aviso de atraso / "sos el siguiente"
12. Enviar cobro (decidido no por ahora)

## 10. Idea aparte: app de citas para psicólogas

- Cliente piloto: Ashley (psicóloga independiente, inscrita en Hacienda).
- Proyecto **separado** de Ecoltura (otro repositorio, otra base, otro proyecto en Railway), reusando las piezas de Ecoltura (WhatsApp, inicio de sesión, flujo de trabajo).
- Precio pensado: ₡15.000/mes (con precio de lanzamiento).
- WhatsApp con su mismo número requiere un proveedor (Dualhook pagado) o ser **Tech Provider** de Meta. Alternativa barata: un número aparte conectado directo a Meta (~US$2/mes) o el mensaje "de un toque" (gratis).
