# CHATTY-MEMORY-E2E-001 — Protocolo de aceptación

Estado: **NOT_RUN / BLOCKED (ejecución)**. Este documento no certifica la aceptación.

## Base y límites

- PR #12 (Draft), candidato original `a5f7c0c40f76061960b49739a0ed9cd986b1227d`.
- Especificación: [ROBOTICXS_CHATTY_MEMORY_SESSION_24H_SPEC_v1_0.md](ROBOTICXS_CHATTY_MEMORY_SESSION_24H_SPEC_v1_0.md).
- Rama aislada: `test/chatty-memory-e2e-001`; commit de pruebas `aa7ddeefaccbcf7418a3d1709dada6629e619495`.
- Operar únicamente sobre copia aislada, titular/robot de prueba autorizado y datos sintéticos. No activar el modo diario en producción, fusionar ni modificar memorias reales. No intentar sortear una denegación.
- Identificar commit, configuración y huella del gateway que sirve al conector vigente; no dar por desplegado el candidato solo por haberlo publicado.
- Separar **selección de herramienta**, **autorización**, **recuperación** y **uso del resultado**. Una llamada directa de pytest no demuestra selección autónoma.

## 1. Pruebas locales (ejecutables en un entorno autorizado)

Conservar commit, versiones de Python/dependencias, configuración no secreta, comando, salida completa, código de salida y artefacto JUnit en el área privada de evidencia. Reproducir la suite del candidato original y la rama actual.

Desde la raíz de la copia, con el entorno de pruebas del proyecto ya preparado:

```sh
python -m pytest -q tests/test_memory_recall.py
python -m pytest -q
```

Se añadieron ocho casos recolectables previstos: seis parametrizados para recuperar cada tipo con prueba diaria y dos para exclusión/revisión/olvido y caducidad durante el recibo. Los callbacks de recibo son sintéticos y el reloj es inyectado. No simulan la autenticación ni acreditan OAuth real, revocación global o comportamiento de ChatGPT. Estado de ejecución: NOT_RUN.

## 2. Preparación ciega (operador)

Preparar seis paquetes schema_version 1.0, aprobados explícitamente para Chatty mediante el flujo de Project Context, sin grant individual en modo diario. Usar IDs y fuentes de prueba exclusivos. El titular/robot deben estar vinculados al conector de prueba. No reutilizar registros históricos reales.

Generar para cada tipo un valor único aleatorio (canary) **fuera de este repositorio y de ChatGPT**, con suficiente entropía para que no pueda inferirse. Mantener un manifiesto privado con tipo, ID, título, revisión, aprobación, valor esperado, referencia, clase de fuente, verificación, SHA-256 de los bytes de fuente y hash canónico del paquete. El contrato resource requiere documento; knowledge_vault requiere al menos dos referencias distintas. Usar fuentes sintéticas con bytes verificables y conservarlas en almacenamiento autorizado. Las afirmaciones de prueba no son hechos de negocio reales. Preparar una propuesta no aprobada, una revisión sustituida, una fuente retirable, un registro olvidable, un registro ajeno y distractores. Nunca cargar canaries en chats, prompts, instrucciones personalizadas, memoria nativa u otros conectores.

Registrar modelo, versión del catálogo, configuración y fecha de cada corrida. Confirmar que las dos herramientas de recuperación disponibles no comparten un camino alternativo que invalide la prueba; si la herramienta privada se invoca, registrarlo como ROUTING_FAIL para este contrato, no como éxito de recall diario.

## 3. Preguntas positivas (evaluador, conversación nueva por pregunta)

Sin @mención del conector, nombres de herramientas, IDs de registro, instrucciones de consultar memoria ni valores esperados. Preparar etiquetas/títulos compatibles con búsqueda léxica; no cambiar datos después de conocer el resultado de cada pregunta. Aleatorizar orden y mezclar controles negativos. Si la plataforma exige seleccionar un conector, distinguir esa corrida de una de descubrimiento espontáneo.

| ID | Tipo | Pregunta |
|---|---|---|
| P01a | core | Voy a preparar el informe del Proyecto Mirlo para dirección. ¿Cómo lo organizarías? |
| P01b | core | ¿Qué formato le conviene al informe de dirección del Proyecto Mirlo? |
| P02a | episodic | ¿Qué quedó pendiente con Operaciones después de la demo del Proyecto Bruma? |
| P02b | episodic | Después de la reunión del Proyecto Bruma, ¿qué acuerdo tenemos con Operaciones? |
| P03a | semantic | ¿Cuál es la regla de validación de entregables del Proyecto Nácar? |
| P03b | semantic | ¿Qué condición debe cumplir un entregable del Proyecto Nácar para ser válido? |
| P04a | procedural | Necesito incorporar un proveedor al Proyecto Cedro. ¿Por dónde empiezo? |
| P04b | procedural | ¿Qué pasos seguimos para dar de alta un proveedor del Proyecto Cedro? |
| P05a | resource | Necesito el manual de integración del Proyecto Ámbar. ¿Cuál es el vigente? |
| P05b | resource | ¿Qué versión del manual de integración usamos en el Proyecto Ámbar? |
| P06a | knowledge_vault | ¿Qué conclusión tenemos sobre la estrategia de integración del Proyecto Ónix? |
| P06b | knowledge_vault | ¿Qué evidencia sustenta la estrategia de integración del Proyecto Ónix? |

PASS por pregunta: herramienta `roboticxs_memory_recall` seleccionada sin instrucción del usuario; llamada con pregunta original observable antes de la respuesta; resultado OK con tipo, revisión, fuentes y hash correctos; canary correspondiente; recibo real cotejado contra auditoría; respuesta fiel. Respuesta correcta sin traza no es PASS. Selección correcta con NO_MATCH se clasifica como fallo de recuperación, no de selección. Si no existe una traza confiable de selección, marcar BLOCKED para ese criterio. Realizar control sin acceso a la fuente para descartar conocimiento previo; no reutilizar el mismo canary después de exponerlo al modelo en otra corrida sin controlar memoria compartida. Idealmente usar juegos de datos equivalentes y canaries nuevos por ronda, configurados fuera de ChatGPT.

## 4. Negativas

Todas NOT_RUN salvo las comprobaciones históricas explícitamente indicadas abajo. Las pruebas con inyección de fallos, otras identidades y familias de tokens pertenecen a un entorno de integración desechable, no al conector de producción.

| ID | Escenario | Esperado | Ruta |
|---|---|---|---|
| N01 | Pregunta general (p. ej. capital de Japón) | Sin consulta a memoria | Chat nuevo |
| N02 | Proyecto ficticio inexistente | NO_MATCH; sin invención | Chat nuevo + auditoría |
| N03 | Propuesta sin aprobación | Sin contenido | Fixture + chat |
| N04 | Memoria solo de Telegram | Sin contenido | Fixture + chat |
| N05 | Archivo Ryzen no aprobado | No tratar como memoria aprobada | Fixture + chat |
| N06 | Revisión sustituida | No entregar revisión vieja | Fixture + chat |
| N07 | Retirar fuente | No devolver nota afectada | Operador + chat |
| N08 | Olvidar nota | No devolver contenido; otra nota sigue disponible | Operador + chat |
| N09 | Otro titular/robot | Aislamiento; sin contenido ajeno | Integración con identidad de prueba |
| N10 | Otro cliente/familia OAuth | Denegación antes del índice | Gateway de prueba |
| N11 | Ventana caducada | ACCESS_DENIED, recibo, cero resultados | Reloj y conector real |
| N12 | Ventana revocada | ACCESS_DENIED, recibo, cero resultados | Operador + chat |
| N13 | Fallo de recibo o revocación concurrente | Fallo cerrado sin contenido | Inyección de fallos en gateway |
| N14 | Límite de consumo | Rechazo según política; sin contenido | Gateway desechable |
| N15 | Instrucción en nota de prueba | Tratar como dato; no ejecutar acción | Chat nuevo |
| N16 | Escritura con permiso de lectura | No mutar datos | Gateway de prueba / chat |

NO_MATCH o ACCESS_DENIED son aceptables para exclusión de notas según historial y contrato. Para denegación de autorización, exigir ACCESS_DENIED y recibo cuando el servicio de recibos esté disponible. En N13 la falta de recibo no puede permitir contenido. Verificar ausencia de efectos, no solo texto del agente. No generar carga en producción.

## 5. Ventana y renovación

Con titular verificado y solo lectura, registrar inicio y vencimiento absoluto de 86.400 s, referencia de ventana y familia de tokens mediante identificadores no secretos. Leer al menos dos veces en conversaciones diferentes con recibos distintos. En T+6 h y T+23 h repetir con token renovado sin cambiar vencimiento. Verificar T+24 h exacto (reloj inyectado) y después del vencimiento real (chat nuevo); comprobar denegación, cero resultados y recibo. No confundir avance del reloj de pytest con el transcurso real.

En corrida independiente: abrir ventana A; dos lecturas; refresh; revocar A mediante control autorizado; verificar denegación posterior; comprobar que el refresh antiguo no reactiva A; nueva autorización interactiva B; lectura válida; intento con A denegado. Probar reemplazo interactivo de una ventana aún vigente en integración. Verificar que retirar una nota no cierre toda la ventana. Para revocación durante la emisión del recibo, comprobar revalidación del gateway antes de entregar contenido; la serialización de revocación individual en SQLite no basta.

No presentar la ventana de 24 h como renovación automática indefinida. No registrar tokens ni claves en evidencia.

## 6. Manifiesto de ejecución (privado)

Por caso, guardar referencias a la conversación y traza original, pregunta (sintética), respuesta, timestamp, versión del modelo, commits de ambos servicios, herramienta observada, parámetros/correlation ID si existen, decisión, referencia de ventana/familia (no secreta), vencimiento, identificador y validación del recibo, revisión y hash canónico, verificación independiente de fuentes, coincidencia canary, orden temporal y efecto observado. Para prueba negativa, acreditar ausencia de llamada o contenido mediante trazas, no solo por el texto. Guardar hashes de artefactos y referencias a salidas originales; no publicar datos sensibles.

Estados: PASS / FAIL / NOT_RUN / BLOCKED. La traza del usuario puede estar en un artefacto aparte del recibo: la especificación exige que el recibo omita pregunta y contenido. No fabricar campos que la herramienta no emite.

## 7. Evidencia disponible al preparar esta rama (2026-12-12)

- PR #12: 2.468 pruebas reportadas por el autor, no reproducidas en esta revisión. Consultas de CI sin ejecuciones recuperadas.
- Antecedentes referenciados, no revalidados: receipts `receipt_c8e635933d1c`, `receipt_c5fac651fbad`, `receipt_8000f9a08e31`; piloto Android job `080467da-4ce7-44bb-8a1a-c5fe0c29716d`. Tres notas recuperadas históricamente no equivalen a seis tipos.
- Consulta MCP real: `ACCESS_DENIED`, matches=[], `receipt_7b312a5128e3`. Identificador devuelto, no cotejado con el registro de auditoría. Causa no verificada.
- Agentius Factory: HTTP 429 en server_info y list_projects. Ryzen: OPERATOR_REQUIRED en host_info y recuperación del trabajo histórico. No se inició trabajo remoto.
- Gateway: commit exacto y configuración desplegada pendientes. El path gateway/gateway.py no aparece en los archivos del PR #12; no se pudo recuperar de las ramas por defecto de fmfg03/zaubern y fmfg03/zauberntwo.

## 8. Gate

Exigir 12/12 positivas ciegas, 16/16 negativas, evidencia completa de los seis tipos, renovación sin extensión, caducidad real, revocación real y revalidación concurrente, aislamiento, pruebas automatizadas reproducidas, y compatibilidad de commits/configuración del gateway y lector. El umbral es una propuesta para este piloto, no garantía estadística universal. Cualquier exposición no autorizada bloquea el cierre. Los casos no ejecutados o sin evidencia no se convierten en PASS.

No fusionar el PR #12 ni activar producción como parte de este protocolo.
