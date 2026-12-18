La API de entrenamiento aloja el paquete autolearn. La API de usuarios verifica el rol antes de enviar una solicitud interna. Cada administrador tiene su propio espacio por proyecto y un proceso separado ejecuta los trabajos de vision o entrenamiento.

```text
admin.html -> /admin/autolearn -> require_admin -> training-api
    ^                                  |                |
    |                            usuarios en PG         v
    |                                             SQLite privado
    |                                              + archivos
    |                                                   |
    +---- estado, imagenes y conteo <-------- proceso por trabajo

plano autorizado -> regiones -> referencias -> revision de clases
                   |                                |
                   +----> propuestas <----- biblioteca aprobada
                              |                     |
                       revision de hoja       generador YOLO y COCO
                              |                     |
                        corpus completo ----> vista de entrenamiento
                                                  |
       modelo vigente -> ajuste -> candidato -> evaluacion en val
              ^                                      |
              +----- activacion privada si mejora ---+

operador global -> informe autorizado -> transaccion PostgreSQL
                                                |
                                       detection-api -> trazado
```

SQLite guarda el estado privado, las versiones y la cola en el mismo volumen local. En el primer acceso se aplica autolearn/migrations/001.sql. El registro global sigue en PostgreSQL. La migracion de user-api crea la tabla models si falta. Redis sigue disponible para la aplicacion, fuera de la cola de entrenamiento. El servicio de deteccion no monta el volumen privado.

El supervisor limita los procesos con AUTOLEARN_WORKERS y el bloqueo de archivo impide dos ejecuciones simultaneas en el mismo proyecto. Los trabajos pendientes sobreviven al reinicio. Un proceso que recupera el bloqueo revisa los estados interrumpidos y las solicitudes de control. Una pausa conserva el ajuste por epoca. La extraccion y la generacion vuelven a empezar si se interrumpen. No use replicas en distintos nodos contra una unidad de red.

El detector vigente asiste en futuras extracciones del proyecto. Cada version privada tiene su propio archivo. El modelo seleccionado en PostgreSQL sigue atendiendo las solicitudes generales de deteccion y trazado. Las propuestas de una leyenda se revisan en el panel y se exportan por plano. El sistema no agrega esas cajas automaticamente al trazado historico de circuitos.

La ruta de referencia usa [la extraccion local](LEGEND_EXTRACTION.md), el [contrato de datos](DATASET_SPECIFICATION.md) y la [comparacion de modelos](MODEL_EVALUATION.md). Las decisiones de dependencia se documentan en [la revision tecnica](RESEARCH.md).
