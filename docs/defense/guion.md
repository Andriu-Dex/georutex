# Guion de defensa de GeoRutex

Usa este guion con Odoo abierto. Las diapositivas sirven de apoyo y la demostración es el centro de la defensa. El expositor explica, el operador controla Odoo y el conductor maneja el teléfono. Las frases entre comillas se pueden decir tal cual.

## Antes de entrar

- Al menos 24 horas antes, haz un pase completo con cronómetro. Comprueba el enlace celular, ambos roles, el mapa, dos evaluaciones, el panel, el respaldo y su apertura. Anota los fallos y quién los resolverá.
- Treinta minutos antes, comprueba `docker compose ps` y `tailscale funnel status`. Abre Odoo con una cuenta gestora y Power BI DirectQuery. Deja el teléfono en **Mis recorridos** con una cuenta conductora.
- Deja abiertas estas pestañas: mapa de flota, ficha del Vitara, ruta de cuatro controles, lista de recorridos, Análisis del servicio y SonarQube. Prepara **REC-2026-0784** (simulado conforme), **REC-2026-0785** (real no conforme) y **REC-2026-0786** (real con ajuste aprobado). Verifica sus estados el día de la defensa.
- Confirma que el CX-3 está disponible para simular y que hay una incidencia de práctica en un recorrido simulado asignado al conductor. Anota sus códigos para retirar únicamente los registros de la sesión. Abre la carpeta de respaldo privado y los PDF.

## 1. Abrir y explicar el diseño

**Muestra** la portada y el diagrama de despliegue. **Di:** «Ubicar un vehículo es solo el primer paso. GeoRutex vincula cada posición con la ruta asignada y compara lo observado con los controles y horarios planificados. Cuando falta evidencia, el resultado puede quedar indeterminado».

**Señala** teléfono → Tailscale Funnel → receptor Traccar. Luego señala Odoo 16 y Fleet. **Di:** «Traccar recibe y conserva la telemetría. El módulo consulta la API privada, vincula posiciones y almacena evaluaciones en PostgreSQL. Power BI lee vistas de solo lectura. El panel principal está dentro de Odoo».

## 2. Demostrar GPS real y abrir el mapa de flota

1. Con Wi-Fi apagado, datos móviles y ubicación activos, el conductor abre Traccar Client para el Vitara y mantiene el seguimiento activo. Puede permanecer detenido en un lugar seguro.
2. En Odoo, abre **GeoRutex → Operaciones → Mapa en vivo** con la cuenta gestora. Muestra la vista de flota y selecciona el Vitara. Contrasta la hora del último punto con la hora del envío y, si hace falta, comprueba Traccar en una pestaña privada.
3. **Di si llega un punto nuevo:** «Este es el Vitara. El teléfono acaba de enviar una posición por datos móviles. Aquí se ve la hora del punto que recibió el sistema». Si el panel indica posición desactualizada, explica la antigüedad.
4. **Si no llega:** muestra la última posición real con su fecha y hora. Di «Esta posición se recibió anteriormente. El envío en directo no se pudo confirmar en este ensayo». Continúa con la simulación. Evita mostrar coordenadas privadas.
5. Abre **Operaciones → Iniciar demostración**, selecciona **CX-3**, una ruta base aprobada y **Con desvío de ruta**. Pulsa **Iniciar** y deja abierta esa pestaña mientras explicas el modelo. **Di:** «La alerta se demostrará con el CX-3 en modo simulado. Está separado del GPS real del Vitara».

## 3. Enseñar el registro, la ruta y la asignación

1. Abre el **Vitara en Fleet**. Muestra su registro y la vinculación a Traccar sin leer en voz alta el identificador del dispositivo. **Di:** «La asociación entre el vehículo y su dispositivo es lo que permite saber a quién pertenece la posición».
2. Abre una **versión aprobada de ruta**. Señala la polilínea, el origen, dos controles intermedios y el destino. Abre los horarios y radios si preguntan cómo se evaluó un punto.
3. En **Operaciones → Recorridos**, abre una asignación y muestra vehículo, conductor, versión, fecha y hora. Si se solicita crearla en vivo, usa un borrador de práctica sin solapar una asignación real. **Di:** «El recorrido usa esta versión de la ruta. Una edición futura no cambia por sí sola las reglas históricas».
4. Muestra el diagrama de entidades. Relaciona **ruta → versión → controles** y **vehículo → recorrido → posiciones, visitas, evaluación e incidencias**.

## 4. Mostrar avance, horarios, desvío e historial

1. Vuelve al CX-3. En la línea de tiempo identifica qué controles ya visitó, la hora prevista y observada y el progreso. Cuando aparezca **Fuera de ruta**, señala aviso, mapa y etiqueta **Simulado**.
2. **Di:** «Para una ruta con estos parámetros, la parada se busca dentro de 30 m y el corredor admite 40 m a cada lado del trazado. La tolerancia es de 5 min. El desvío requiere persistencia y, si faltan posiciones útiles, el motor puede dejar un control indeterminado». Si piden la regla completa, muestra dos puntos, 10 s, corte GPS de 180 s y precisión máxima reportada de 100 m.
3. Al terminar la simulación, abre **Evaluaciones**. Señala el resultado no conforme, cuánto duró el desvío y la incidencia que lo respalda. Si el recorrido no ha terminado, abre el caso real de abajo y vuelve después al CX-3.
4. Abre **REC-2026-0784** y muestra el caso conforme bruto, con sus controles y su etiqueta **Simulado**. Después abre **REC-2026-0785**, caso real no conforme, y muestra la causa en visitas e incidencias. Si piden historial GPS, abre el mapa de uno de los recorridos y compara sus marcas de tiempo con la programación.
5. Si preguntan **cuánto fue el retraso**, abre la evaluación de un recorrido con llegada tardía y contrasta hora prevista, observada y minutos calculados. No uses el retraso promedio del panel para responder por un solo recorrido.

## 5. Practicar el descargo con dos roles

1. El conductor abre **Mis recorridos**, selecciona la incidencia temporal, pulsa **Justificar**, elige un motivo y explica el caso. Pulsa **Enviar descargo**. Muestra que queda pendiente.
2. El operador abre la misma incidencia como gestor. Verifica quién envió el descargo antes de aprobarlo en el registro de práctica.
3. Abre **REC-2026-0786** como contraste ya documentado. **Di:** «El resultado bruto conserva lo que detectó el sistema. El ajustado refleja las justificaciones aprobadas. El conductor puede enviar el descargo y la revisión corresponde al rol autorizado».
4. Si no hay un registro de práctica disponible, muestra el flujo ya documentado en **CP-08**. Evita modificar una incidencia real durante la exposición.

## 6. Responder con los indicadores del sistema

1. Abre **Análisis del servicio** en Odoo. Selecciona fecha y ruta si se requiere. Muestra **Real / Simulado / Combinado** y lee la muestra visible antes de interpretar un porcentaje.
2. Responde con el propio panel: cuántos recorridos se ejecutaron, qué porcentaje cumple en bruto y ajustado, y cuáles son las incidencias más frecuentes. Abre el detalle de una métrica para mostrar fórmula, unidad, fuente e interpretación. Explica por qué un indeterminado se excluye de MT-01.
3. Muestra puntualidad, retraso, controles, desvíos, distancia y duración. En calidad, señala MCS-01 a MCS-04. **Di:** «Para MCS-02 coincidieron 49 de 50 posiciones muestreadas. MCS-04 obtuvo 134 decisiones correctas de 143 evaluables en un banco etiquetado ejecutado con el motor real».
4. Si hay tiempo, cambia a **Power BI DirectQuery**. Muestra la muestra o incidencias actualizadas. **Di:** «Es una consulta complementaria a la misma operación. El cálculo y la evidencia se conservan en Odoo».

## 7. Defender las pruebas, SonarQube y la mejora

1. Abre el PDF de casos. Elige **CP-07** y muestra entrada, esperado, obtenido, defecto, corrección y reejecución. Menciona caja negra, caja blanca, integración, seguridad y rendimiento. Distingue los diez casos documentados de las pruebas automatizadas.
2. Muestra las tres cargas del benchmark. **Di:** «Con 30 repeticiones por combinación con caché, el peor p95 fue 905 ms frente a la meta de 3 s. Con 10.000 posiciones, mapa 283 ms y evaluación 224 ms. Son mediciones de este entorno».
3. En SonarQube abre **Overview** y **Activity**. Compara 21 hallazgos abiertos en 1.1.0 con cero en 1.1.1. **Di:** «1.2.0 midió 77,7 % de cobertura nueva y falló ese umbral. 1.2.1 obtuvo gate OK y 87 % de cobertura Python combinada. En 1.2.1 la condición de código nuevo no se evaluó».
4. Muestra **Ishikawa** y **Pareto**. Explica D-01 en PDCA: detectar que los controles sin GPS podían contarse como conformes, corregir el veredicto, medir 90/150 antes frente a 83/143 después, y añadir regresión. Los siete casos indeterminados explican el cambio de denominador. El informe contiene D-01 a D-07 y la evaluación ISO/IEC 25010:2023.

## 8. Cerrar y volver al estado base

**Di:** «El mapa y la asignación indican dónde está el vehículo y qué ruta hace. La línea de tiempo responde qué visitó, cómo va de horario, cuánto se retrasó y si se desvió. El panel muestra volumen, cumplimiento e incidencias frecuentes. Los resultados de pruebas y el informe explican la confiabilidad y qué se corrigió».

Abre la carpeta de entrega si solicitan los diez entregables del enunciado. Si falla internet, pasa al stack local y al historial previamente verificado. Si falla Power BI, usa el panel nativo de Odoo. Retira los registros temporales de la sesión, verifica el conteo base y anota cada paso observado. Reserva los últimos minutos para preguntas.
