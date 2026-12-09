# Autorización de memoria de Chatty por 24 horas

## Historia

Como titular verificado de Roboticxs, quiero autorizar una vez la consulta de mis memorias en Agentius Directo · Zaubern y seguir consultándolas durante 24 horas desde mis chats. Cada lectura debe conservar su fuente y recibo. Quiero poder cerrar la autorización completa antes de que venza.

## Alcance

- Una autorización de solo lectura para el titular y robot ya vinculados, el cliente existente de ChatGPT y el recurso MCP de Zaubern. La autorización se aplica a los seis tipos a través de `roboticxs_memory_recall`.
- Las revisiones activas y aprobadas explícitamente para Chatty quedan elegibles durante esa ventana. Proponer un recuerdo, sacar un archivo en el lector del Ryzen o aprobar contenido en Telegram nunca lo incorpora a esta consulta.
- La primera lectura correcta deja vigente la autorización. Las lecturas posteriores conservan revisión, fuente, SHA-256 y su propio recibo de Zaubern.
- Revocar cierra la ventana entera. Olvidar un recuerdo, retirar una fuente o sustituir una revisión retira únicamente el contenido afectado. La revisión de reemplazo sigue el flujo de aprobación existente.
- El piloto actual registra la caducidad de la prueba personal, el permiso de cada revisión y el límite de duración de Zaubern como controles independientes. La ventana diaria coordina los tres para la consulta de memoria. El lector sintético, los demás lectores y las credenciales de OAuth conservan sus propios límites.

## Diseño

1. Reutilizar el patrón de sesión de tres horas del lector Ryzen. La confirmación personal del titular en el navegador abre una ventana de 86.400 segundos a partir del canje interactivo exitoso. Validar emisor, sujeto, cliente, recurso y familia de tokens usando la prueba firmada vigente al abrirla. Guardar la ventana y su vencimiento en un registro dedicado de la tabla OAuth `records`. Informar de la ventana de memoria y su vencimiento en el flujo de verificación del conector existente.
2. Al resolver cada lectura, exigir un token OAuth vigente de esa misma familia y coincidencia con el titular autorizado y el recurso. Un refresh puede reemplazar el token de una hora dentro de la ventana existente. La ventana conserva su vencimiento absoluto. Una autorización interactiva posterior reemplaza la ventana previa del piloto para ese titular y cliente. La revocación controlada desactiva la ventana completa y queda auditada.
3. Enviar por el socket privado la vinculación verificada y el vencimiento efectivo de lectura, que es el menor entre el del token y el de la ventana. Habilitar este modo de forma explícita en el lector privado. Roboticxs filtra por titular, robot, revisión activa y aprobación para Chatty antes de buscar. Conserva los controles de integridad, fuentes retiradas y olvido. El gateway vuelve a comprobar la ventana antes de entregar contenido. El modo diario prescinde del permiso por revisión y deniega cuando la ventana ya no está activa.
4. Mantener el tiempo y tamaño máximos de cada consulta, el máximo de tres resultados y el costo cero. Aislar el control de consumo de memoria del historial del lector sintético. Aplicar los límites existentes de volumen y reintentos en intervalos de 60 segundos dentro de la ventana. Conservar en la auditoría la correlación estable de la ventana y el recibo de cada intento. Los recibos omiten pregunta y contenido.
5. El modo diario reemplaza para ese titular el permiso de media hora y la revocación automática tras la primera lectura. El control de revocación de la ventana opera sobre el registro OAuth dedicado. La caducidad se calcula al validar cada llamada y queda disponible al consultar el estado. No requiere un proceso en segundo plano.

## Criterios de aceptación

| Caso | Resultado esperado |
| --- | --- |
| Confirmación interactiva del titular | Se abre una sola ventana con vencimiento absoluto de 24 horas |
| Más de una lectura dentro de la ventana | Cada lectura autorizada trae fuente y recibo. Una lectura exitosa deja el acceso vigente |
| Otro chat y refresh de la conexión existente | Una lectura a las seis y a las 23 horas sigue el mismo alcance y el mismo vencimiento |
| Expiración, revocación o reemplazo de la ventana | La siguiente llamada devuelve `ACCESS_DENIED` con recibo y sin contenido |
| Otra identidad, cliente o familia de tokens | Se deniega antes de consultar el índice de memoria |
| Propuesta, memoria de Telegram, documento abierto por el lector Ryzen, revisión sustituida o fuente retirada | Ese contenido queda fuera de los resultados |
| Fallo al guardar el recibo o revocación mientras se guarda | Se entrega la denegación o el error de servicio sin contenido |
| Prueba real | En el conector vigente, comprobar dos lecturas válidas con recibos en la misma ventana y una denegación con recibo después de revocarla |

## Construcción y reversión

Los cambios se concentran en `gateway/gateway.py`, el adaptador y la política de memoria, el servicio y el socket de Project Context y sus pruebas. La sesión diaria utiliza un nuevo tipo de registro dentro de la tabla OAuth existente. Se agrega un control local de estado y revocación. Las pruebas usan el reloj inyectado, una familia OAuth desechable y el socket Unix real. El candidato conserva el entorno de ejecución actual.

En un release de Roboticxs, el lector se inicia al configurar el socket privado, la vinculación local y el UID permitido del gateway. El modo diario exige también el grupo de control del servicio del gateway. Para instalar el esquema de Project Context en una base existente sin esas tablas, el operador revisa primero su huella con `python deploy/prepare_project_context.py preflight --database-path RUTA_ABSOLUTA`. La operación `migrate` requiere la huella revisada, una referencia de autorización y un directorio de respaldo privado. Un release que ya tenga el esquema usa la base existente.

La construcción se realiza en una copia aislada. El diff se revisa antes de activar el nuevo modo en el conector vigente. En una reversión se revoca primero la ventana y se restaura el selector anterior del gateway y de Roboticxs. Los registros de auditoría se conservan. La importación del histórico, los permisos de escritura desde Chatty y la ampliación a otros titulares quedan fuera de esta entrega.
