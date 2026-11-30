# Panel de GeoRutex en Power BI

Complemento del panel nativo de Odoo (Alternativa B de `docs/requirements.md`). Power BI lee **vistas de solo lectura** del esquema `bi` con un usuario de base de datos exclusivo; no puede ver las tablas de Odoo ni modificar datos. Todas las vistas conservan la fuente **Real / Simulado**.

Archivos de esta carpeta:

| Archivo | Uso |
|---|---|
| `medidas.dax` | Las medidas de los 8 indicadores (MT-01 a MT-08) y de apoyo. |
| `georutex-tema.json` | Tema de colores del panel. |

## 1. Preparar la base de datos (una sola vez)

1. Odoo crea las vistas `bi.*` al instalar o actualizar el módulo `uta_transport_monitor`.
2. Definir `BI_DB_PASSWORD` en `.env` (contraseña larga y aleatoria).
3. Crear el usuario `georutex_bi`:

   ```bash
   docker exec -i -e BI_DB_PASSWORD="$(grep '^BI_DB_PASSWORD=' .env | cut -d= -f2-)" georutex-postgres \
     sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v pw="$BI_DB_PASSWORD"' \
     < scripts/create_bi_user.sql
   ```

PostgreSQL solo escucha en `127.0.0.1:5433`: Power BI Desktop debe ejecutarse en el mismo equipo. **No** publicar ese puerto en internet.

## 2. Conectar Power BI Desktop

1. *Inicio → Obtener datos → Base de datos PostgreSQL*.
2. Servidor: `localhost:5433` · Base de datos: `georutex` · Modo: **Importar**.
3. Credenciales: pestaña *Base de datos*, usuario `georutex_bi`, contraseña = `BI_DB_PASSWORD`.
4. Si avisa de que la conexión no está cifrada, aceptar (es local).
5. En el navegador, marcar del esquema `bi`: `trips`, `evaluations`, `stop_visits`, `incidents`, `routes`, `vehicles` → **Cargar**.

Las tablas aparecen como `bi trips`, `bi evaluations`, etc. Las medidas usan esos nombres.

## 3. Modelo

*Vista de modelo* → crear o confirmar estas relaciones (uno a varios, filtro en una dirección):

| Desde (1) | Hacia (*) |
|---|---|
| `bi trips[trip_id]` | `bi evaluations[trip_id]` |
| `bi trips[trip_id]` | `bi stop_visits[trip_id]` |
| `bi trips[trip_id]` | `bi incidents[trip_id]` |
| `bi routes[route_id]` | `bi trips[route_id]` |
| `bi vehicles[vehicle_id]` | `bi trips[vehicle_id]` |

Tabla de fechas: *Modelado → Nueva tabla*:

```DAX
Calendario =
ADDCOLUMNS (
    CALENDAR ( MIN ( 'bi trips'[scheduled_date] ), MAX ( 'bi trips'[scheduled_date] ) ),
    "Mes", FORMAT ( [Date], "yyyy-mm" ),
    "Día de la semana", FORMAT ( [Date], "dddd" ),
    "Nº día", WEEKDAY ( [Date], 2 )
)
```

Relación `Calendario[Date]` (1) → `bi trips[scheduled_date]` (*). Marcarla como tabla de fechas. Ordenar «Día de la semana» por «Nº día».

## 4. Medidas

*Inicio → Especificar datos* → tabla vacía llamada `Medidas` → *Cargar*. Luego, para cada bloque de `medidas.dax`, *Nueva medida* y pegar. Formatos:

- Medidas que terminan en `%` → *Porcentaje*, 1 decimal.
- `min`, `m`, `km` → número decimal, 1–2 decimales.

Aplicar el tema: *Vista → Temas → Buscar temas* → `georutex-tema.json`.

## 5. Páginas del panel

En **todas** las páginas: segmentador de `bi trips[source_label]` (estilo *mosaico*, título «Fuente de datos»: Real / Simulado; sin selección = Combinado), segmentador de `Calendario[Date]` (entre) y de `bi routes[route_code]`. Sincronizarlos (*Vista → Sincronizar segmentaciones*). Tarjeta con `[Fuente seleccionada]` y `[Muestra]` en la cabecera.

### Página 1 — Resumen

| Visual | Campos |
|---|---|
| 8 tarjetas (fila superior) | MT01 Cumplimiento bruto %, MT01 Cumplimiento ajustado %, MT02 Puntualidad %, MT03 Retraso promedio min, MT04 Controles cumplidos %, MT05 Desviacion media m, MT06 Diferencia %, MT08 Incidencias por 10 recorridos |
| Gráfico de anillo | Leyenda `bi evaluations[compliance_label]`, valores `Recorridos` |
| Columnas agrupadas | Eje `bi routes[route_code]`, valores MT01 Cumplimiento bruto % y MT01 Cumplimiento ajustado % |
| Líneas | Eje `Calendario[Mes]` (o `Date`), valores MT01 Cumplimiento bruto % y MT02 Puntualidad % |
| Columnas apiladas | Eje `Calendario[Date]`, valores `Recorridos`, leyenda `bi trips[source_label]` |

### Página 2 — Puntualidad y tiempos

| Visual | Campos |
|---|---|
| Tarjetas | MT02 Puntualidad %, MT03 Retraso promedio min, MT07 Duracion media min, MT07 Duracion planificada min |
| Barras apiladas 100 % | Eje `bi routes[route_code]`, leyenda `bi evaluations[arrival_punctuality_label]`, valores `Recorridos` |
| Columnas agrupadas | Eje `bi routes[route_code]`, valores MT07 Duracion media min y MT07 Duracion planificada min |
| Matriz | Filas `Calendario[Día de la semana]`, columnas `bi trips[scheduled_hour]`, valores MT02 Puntualidad % (formato condicional: escala de colores) |
| Dispersión | Eje X `bi evaluations[start_delay_min]`, eje Y `bi evaluations[arrival_delay_min]`, detalles `bi trips[trip_code]`, leyenda `bi trips[source_label]` |

### Página 3 — Paradas, desvíos y distancia

| Visual | Campos |
|---|---|
| Tarjetas | MT04 Controles cumplidos %, MT05 Desviacion media m, MT05 Recorridos con desvio, MT06 Diferencia % |
| Barras apiladas | Eje `bi stop_visits[stop_name]`, leyenda `bi stop_visits[status_label]`, valores recuento de `stop_visit_id` (filtro: `stop_type` = checkpoint) |
| Columnas agrupadas | Eje `bi routes[route_code]`, valores MT06 Km planificados y MT06 Km recorridos |
| Columnas | Eje `bi routes[route_code]`, valor MT05 Desviacion media m |
| Tabla | `bi trips[trip_code]`, `source_label`, `route_code`, `bi evaluations[compliance_label]`, `deviation_count`, `max_deviation_distance_m`, `stops_missed`, `evaluation_summary` |

### Página 4 — Incidencias

| Visual | Campos |
|---|---|
| Tarjetas | MT08 Incidencias, MT08 Incidencias por 10 recorridos, MT08 Incidencias justificadas |
| Barras | Eje `bi incidents[incident_type_label]`, valores MT08 Incidencias (orden descendente: Pareto) |
| Anillo | Leyenda `bi incidents[state_label]`, valores MT08 Incidencias |
| Columnas apiladas | Eje `bi routes[route_code]`, leyenda `bi incidents[source_label]`, valores MT08 Incidencias |
| Tabla | `bi incidents[incident_code]`, `occurred_local`, `incident_type_label`, `severity_label`, `state_label`, `bi trips[trip_code]` |

## 6. Valores de control

Con los datos al 28/11/2026, sin filtro de fecha ni ruta, el panel debe mostrar lo mismo que Odoo (verificado por SQL sobre las vistas):

| Indicador | Combinado | Real | Simulado |
|---|---:|---:|---:|
| MT-01 bruto / ajustado | 57,2 % / 57,9 % | 0,0 % / 50,0 % | 58,0 % / 58,0 % |
| MT-02 puntualidad | 88,2 % | 100,0 % | 88,0 % |
| MT-03 retraso promedio | 1,60 min | 0,62 min | 1,62 min |
| MT-04 controles cumplidos | 88,9 % | 100,0 % | 88,7 % |
| MT-05 desviación media | 46,95 m | 523,99 m | 40,59 m |
| MT-06 diferencia de distancia | −6,9 % | −1,1 % | −7,0 % |
| MT-07 duración media | 12,84 min | 14,46 min | 12,82 min |
| MT-08 incidencias por 10 recorridos | 10,79 | 40,00 | 10,40 |

Si los datos cambian (recorridos nuevos), *Inicio → Actualizar*, o configurar la actualización automática (sección 8).

## 8. Actualización automática

En modo **Importar** el panel muestra una copia de los datos y solo cambia al pulsar *Actualizar*. Hay dos formas de que se actualice solo:

### 8.1. En vivo en Power BI Desktop (recomendado para la demostración)

1. *Vista de modelo* → seleccionar cada tabla `bi …` → panel *Propiedades* → *Avanzado* → **Modo de almacenamiento: DirectQuery** (o volver a conectar eligiendo *DirectQuery*). `Calendario` queda como tabla calculada; para que no dependa de los datos, cambiar su fórmula por un rango fijo:

   ```DAX
   Calendario =
   ADDCOLUMNS (
       CALENDAR ( DATE ( 2026, 10, 1 ), DATE ( 2027, 12, 31 ) ),
       "Mes", FORMAT ( [Date], "yyyy-mm" ),
       "Día de la semana", FORMAT ( [Date], "dddd" ),
       "Nº día", WEEKDAY ( [Date], 2 )
   )
   ```

2. En cada página: clic en el lienzo vacío → *Formato de página* → **Actualización de página: Activado** → *Actualización automática* cada **5 segundos**.
3. Comprobar: iniciar un recorrido (o «Simular recorrido en vivo» en Odoo) y ver cómo cambian las tarjetas sin pulsar nada.

Con DirectQuery cada visual consulta las vistas `bi.*` en cada refresco; con el volumen actual (cientos de recorridos) es inmediato. El usuario sigue siendo `georutex_bi`, de solo lectura.

### 8.2. Tarea programada en Power BI Service

1. *Inicio → Publicar* en «Mi área de trabajo» (requiere iniciar sesión con una cuenta de Power BI).
2. Instalar **On-premises data gateway (modo personal)** en esta PC e iniciar sesión con la misma cuenta.
3. En Power BI Service → modelo semántico «GeoRutex» → *Configuración* → *Credenciales del origen de datos* (`georutex_bi`) → **Actualización programada** con las franjas horarias deseadas (el número máximo de actualizaciones diarias depende de la licencia).

La PC, Docker y el gateway deben estar encendidos a la hora programada. No se publica PostgreSQL en internet: el gateway sale hacia Power BI y no abre puertos.

## 7. Reglas de presentación

- Mostrar siempre la fuente seleccionada y `n`; nunca presentar datos simulados como reales.
- Un recorrido **indeterminado** (controles obligatorios sin evidencia GPS) no cuenta en MT-01; se muestra aparte.
- El cumplimiento **ajustado** solo cambia con justificaciones aprobadas por un administrador; las incidencias originales se conservan.
