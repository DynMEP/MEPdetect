El navegador usa /admin/autolearn con Authorization Bearer y el token de acceso del administrador. Cada ruta requiere un unico parametro de consulta project. Use entre 1 y 64 caracteres alfanumericos, guion o guion bajo. El primer caracter debe ser alfanumerico. El intermediario obtiene la cuenta de la sesion y llama a /api/autolearn con X-API-Key y X-Tenant-ID. Nunca incluya la clave del servicio en el navegador.

| Metodo y ruta relativa | Entrada y resultado |
|---|---|
| GET state | Configuracion, clases, dibujos, simbolos, propuestas, corpus, lotes, modelos, recursos, 100 trabajos recientes y 200 eventos. |
| PUT settings | JSON con enabled y classes en orden. Solo se pueden agregar clases al final. Opcionales min_new_symbols, on_new_class, schedule_hours, critical, auto_promote y cycle. |
| POST drawings | Multipart con file, authorized=true y revision opcional. Devuelve id y job_id. El limite de la solicitud es 50 MiB. |
| POST drawings/{id}/extract | JSON con regions. Una lista vacia repite la busqueda. Las selecciones se acumulan. |
| GET images/{id} | Imagen privada de pagina o recorte. |
| GET drawings/{id}/takeoff | Conteos por pagina y clase, estados, exclusiones y cajas aceptadas. No mezcle revisiones. |
| POST review | kind igual a symbol o candidate, ids, status APPROVED o REJECTED, class_id para aprobar, allowed_rotations opcional. save_variant guarda una deteccion aprobada como plantilla. |
| POST generate | count, size, seed, negative_fraction y augmentation_strength. Requiere referencias aprobadas. |
| POST train | dataset_id, corpus_id opcional y parametros del ensayo. Si falta corpus_id se elige el ultimo compatible. |
| POST jobs/{id}/pause | Solicita pausa. El entrenamiento termina la epoca actual. |
| POST jobs/{id}/resume | Reanuda un trabajo pausado. |
| POST jobs/{id}/cancel | Cancela un trabajo pendiente o interrumpe el proceso en el proximo punto de control. |
| POST models/{id}/activate | Vuelve a comprobar la evidencia y activa solo en ese proyecto. |
| POST rollback | Restaura la version privada previa tras verificar su huella. |

Las operaciones sin argumentos aceptan un objeto JSON vacio. Para los trabajos con respuesta 202 consulte state hasta que el estado sea completed, paused, cancelled o failed. En la galeria una puntuacion mide similitud. Cada decision humana queda vinculada a una version.

Ejemplo desde una consola con MEP_ADMIN_TOKEN configurado fuera del historial. Reemplace el catalogo de ejemplo si el proyecto tiene pesos propios.

```powershell
$root = 'http://127.0.0.1:8093/admin/autolearn'
$h = @{Authorization = "Bearer $env:MEP_ADMIN_TOKEN"}
$policy = @{enabled=$true; classes=@("Panelboard","Duplex receptacle"); auto_promote=$false} | ConvertTo-Json
Invoke-RestMethod -Method Put -Headers $h -Uri "$root/settings?project=pilot" -ContentType application/json -Body $policy
Invoke-RestMethod -Headers $h -Uri "$root/state?project=pilot"
```

La region usa pagina desde 1 y caja xyxy en las unidades de extent. Ejemplos de cuerpos independientes para extraer una referencia y para entrenar un modelo.

```json
{"regions":[{"page":1,"bbox":[44,56,68,80],"description":"Panelboard"}]}
```

```json
{"dataset_id":"ID_DEL_LOTE","corpus_id":"ID_DEL_CORPUS","epochs":2,"image_size":1024,"batch_size":2,"trials":1,"max_seconds":120}
```

La API interna rechaza solicitudes sin clave y las rutas administrativas requieren un usuario activo. Un objeto ajeno produce 404. El codigo 422 indica una configuracion no valida o una transicion imposible. Un 503 puede indicar que falta la clave del servicio. Un 502 indica fallo del servicio interno.
