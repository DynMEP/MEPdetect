# Guia de entrenamiento y recuperacion

## Elegir la cuenta y el alcance

Use Autonomous Learning en el panel de administracion para planos de clientes con permiso expreso de aprendizaje privado. El servicio toma el identificador numerico del administrador autenticado como tenant. El nombre del proyecto distingue bibliotecas dentro de esa cuenta. La autorizacion para detectar simbolos en un plano no cubre por si sola el entrenamiento. Mantenga desactivado el aprendizaje hasta documentar ese permiso.

El servicio anterior de entrenamiento conserva la ruta /api/train para material del operador. La clave de servicio da acceso a esa area completa. Reserve ese flujo para conjuntos que puedan usarse con modelos globales. No lo utilice para compartir ejemplos privados. La ruta administrativa de un proyecto no acepta claves internas desde el navegador.

## Prueba local con datos generados

Ejecute los comandos desde mepdetect-training con el entorno Python de entrenamiento activo. La carpeta de salida debe ser nueva. El primer comando crea un PDF de dos paginas y produce un lote pequeno con semilla fija. Tambien entrena YOLO11n en CPU durante una epoca. El segundo ejecuta las pruebas del entrenador, incluida una pausa real con recuperacion del optimizador.

```sh
python -m autolearn.demo ./data/demo-piloto --count 8 --train --device cpu --image-size 160 --epochs 1
python -m pytest tests/test_training_service.py tests/test_training_smoke.py -q
```

Examine report.json en la carpeta de salida. Las imagenes generadas son de 1024 pixeles por lado. El ajuste de 160 pixeles solo sirve para verificar el proceso. La referencia y las etiquetas se conocen por construccion. La prueba comprueba que el candidato sintetico no se active.

Una vez instaladas las dependencias, el entrenamiento local puede funcionar sin acceso a Internet. El motor establece YOLO_OFFLINE=true y YOLO_AUTOINSTALL=false antes de importar Ultralytics. Desactiva la telemetria y las integraciones externas en el proceso. El validador y las graficas usan la fuente de Matplotlib instalada localmente. La prueba de CPU bloquea las conexiones externas y detecta cualquier intento de consulta DNS.

## Registrar el modelo de referencia

En el panel elija el proyecto y habilite el aprendizaje. Si tiene un detector local vigente, registre primero ese modelo para importar los nombres en el orden de sus identificadores. Una lista ya guardada debe coincidir exactamente. Las clases existentes se conservan al ampliar la lista. Un cambio de taxonomia impide activar modelos con un orden incompatible.

Ejecute la herramienta en el mismo almacenamiento de training-api. Use AUTOLEARN_ROOT del servicio y un archivo .pt de procedencia verificada. Los archivos de PyTorch pueden ejecutar codigo al cargarse. Compare el SHA-256 con una huella conocida por un canal de confianza antes de usar el archivo. El registro inicial se permite una sola vez mientras no haya modelo activo. Es una copia privada del detector de referencia y no cambia el modelo global.

Ejemplo en PowerShell con las variables de entorno del operador ya definidas. MEP_TENANT contiene el ID numerico del administrador y MEP_PROJECT coincide con el proyecto del panel. MEP_BASELINE_SHA256 y MEP_AUTHORIZATION deben proceder del registro de autorizacion.

```powershell
python -m autolearn.registry baseline $env:MEP_TENANT $env:MEP_PROJECT $env:MEP_BASELINE --sha256 $env:MEP_BASELINE_SHA256 --authorization $env:MEP_AUTHORIZATION
```

En Docker Compose ejecute desde la raiz del repositorio. Las rutas de los archivos deben existir dentro del contenedor. Monte los originales de confianza en modo de solo lectura y mantenga los datos privados fuera de /app/models.

```sh
docker compose exec -T training-api python -m autolearn.registry baseline "$MEP_TENANT" "$MEP_PROJECT" "$MEP_BASELINE" --sha256 "$MEP_BASELINE_SHA256" --authorization "$MEP_AUTHORIZATION"
```

Sin referencia compatible se puede iniciar un experimento con pesos genericos locales en GENERIC_WEIGHTS_DIR o con la arquitectura YAML de YOLO11 incluida en Ultralytics. El archivo generico debe llamarse, por ejemplo, yolo11n.pt para el tamano n. En ausencia de pesos, la inicializacion es aleatoria. El candidato no puede superar la comparacion sin un modelo de referencia compatible.

## Preparar las muestras

Importe el plano autorizado e indique su revision. La importacion inicia la extraccion. Revise las referencias y asigne cada una a una clase existente. Autorice solo las rotaciones que preservan el significado. Una referencia aprobada habilita la generacion. La aprobacion de una deteccion individual no demuestra que el resto de su pagina este etiquetado.

Para el primer lote use 1024 pixeles y una cantidad pequena. Reserve validacion y prueba antes de dividir los planos en recortes. Mantenga juntas todas las revisiones y derivados del mismo proyecto de origen. Prepare el manifiesto segun DATASET_SPECIFICATION.md. La importacion exige revision independiente y autorizacion para la cuenta y el proyecto exactos. Solo una declaracion veraz de datos reales con synthetic=false permite evaluar la activacion.

Desde el entorno de entrenamiento importe el manifiesto local. Si dispone de observaciones independientes para calibrar el reconocimiento, ejecute tambien el segundo comando. Cada archivo de calibracion debe identificar la cuenta y el proyecto del corpus, su revisor y los grupos de validacion.

```sh
python -m autolearn.corpus "$MEP_TENANT" "$MEP_PROJECT" "$MEP_MANIFEST"
python -m autolearn.registry calibrate "$MEP_TENANT" "$MEP_PROJECT" "$MEP_CALIBRATION"
```

Actualice el panel. Compruebe la distribucion por clase y los avisos del corpus. Si faltan clases criticas o hay duplicados, corrija las fuentes y registre otra version. No edite en sitio un manifiesto registrado.

## Ejecutar y limitar los ensayos

Seleccione en el panel un lote generado y un corpus compatible. El servicio usa el ultimo corpus compatible si la solicitud omite corpus_id. Una primera prueba de proyecto puede usar una epoca, lote de dos ejemplos, 1024 pixeles y un solo ensayo. La configuracion de entrenamiento corresponde al cuerpo JSON de POST /admin/autolearn/train?project=piloto. Sustituya ambos identificadores por los de ese proyecto.

```json
{
  "dataset_id": "ID_DEL_LOTE",
  "corpus_id": "ID_DEL_CORPUS",
  "model_size": "n",
  "epochs": 1,
  "batch_size": 2,
  "image_size": 1024,
  "optimizer": "AdamW",
  "learning_rate": 0.001,
  "augment": true,
  "augmentation_strength": 0.5,
  "synthetic_fraction": 1,
  "verified_fraction": 1,
  "pseudo_fraction": 0,
  "replay_limit": 100,
  "max_seconds": 600,
  "seed": 42,
  "trials": 1
}
```

Las fracciones controlan el muestreo de cada origen por separado. No representan porcentajes finales del lote. Mantenga pseudo_fraction en cero hasta comprobar la cobertura completa de los ejemplos. El muestreo historico prioriza clases poco frecuentes de corpus compatibles. La vista de entrenamiento excluye la prueba protegida.

Se admiten hasta cinco ensayos con una semilla definida. El primero usa la configuracion indicada. Los siguientes exploran ajustes acotados sin cambiar el codigo. Si se carga un detector compatible, sus pesos fijan la arquitectura. El campo model_size elige el modelo de partida cuando se usa inicializacion generica. AUTOLEARN_MAX_EPOCHS y AUTOLEARN_MAX_SECONDS limitan la suma solicitada para el experimento. El control de tiempo se ejecuta al terminar cada lote de entrenamiento. La preparacion y la evaluacion pueden prolongar la duracion total.

Los disparadores son opcionales. En los ajustes del proyecto use schedule_hours para un intervalo, min_new_symbols para el numero de referencias aprobadas desde el ciclo anterior y on_new_class para la primera aprobacion de una clase. Conserve en cycle las opciones de generacion y entrenamiento. El ciclo necesita referencias aprobadas y un corpus compatible. Use cero para desactivar los umbrales numericos y false para desactivar el disparador por clase. La activacion automatica privada permanece deshabilitada salvo que el administrador establezca auto_promote en true. Los controles de calidad siguen aplicandose.

## Pausa, reinicio y diagnostico

En la vista de trabajos solicite pausa y espere el estado paused antes de reanudar. Durante un ajuste, la parada voluntaria se aplica al final de la epoca. La cancelacion termina el trabajo y no registra una activacion. Al apagar el aprendizaje, los trabajos en espera quedan pausados y se solicita la pausa de los que estan en curso. Al volver a habilitarlo reanude solo los trabajos deseados.

Consulte la auditoria de la cuenta y los eventos del proceso. Desde la raiz de Compose use los comandos siguientes.

```sh
docker compose ps training-api
docker compose logs --tail 120 training-api
```

AUTOLEARN_WORKERS=0 desactiva el trabajador de proyecto. TRAINING_CONCURRENCY=0 desactiva la cola anterior. Verifique la configuracion de TRAINING_API_KEY en ambos servicios sin imprimir su valor. Si un trabajo informa MemoryError o TimeoutError, reduzca el lote o la resolucion antes de crear otro ensayo.

Conserve juntos state.db y los artefactos del proyecto bajo AUTOLEARN_ROOT. Despues de una parada inesperada del servicio, el trabajador adquiere el bloqueo exclusivo del proyecto antes de recuperar solicitudes pendientes. Si detecta que un proceso hijo termino con error puede marcar el trabajo como fallido. Revise el registro antes de iniciar otro. El archivo resume.pt conserva el optimizador de la ultima epoca recuperable. fit.json identifica el ajuste y la huella del resultado terminado. Una reanudacion durante la evaluacion reutiliza ese resultado. El archivo last.pt final puede haber perdido el optimizador.

## Activar o volver a una version anterior

Compruebe en el panel la comparacion con la referencia vigente y el motivo de cada rechazo. Una activacion privada vuelve a verificar la taxonomia, las huellas de los archivos, el corpus y la mejora independiente. Si la referencia cambio despues de la comparacion, repita la evaluacion contra el nuevo modelo. El control de retroceso usa la version anterior del historial privado despues de comprobar su integridad. Solo cambia el detector del proyecto. Consulte MODEL_EVALUATION.md para los criterios.

## Servicio anterior y modelos globales

El operador accede por la interfaz privada de training-api con X-API-Key. Una clave ausente deshabilita las rutas protegidas. Las cargas ZIP conservan images/train y labels/train con las carpetas equivalentes para val y test. Incluya source_groups.json en la raiz del conjunto. Debe asignar cada nombre de imagen a un proyecto de origen estable. Para un conjunto anterior use PUT /api/datasets/{dataset_id}/source-groups con ese mismo objeto JSON. La division automatica de un ZIP plano necesita al menos tres proyectos independientes.

```json
{
  "p01-hoja01-A.png": "p01",
  "p01-hoja01-B.png": "p01",
  "p02-hoja07-A.png": "p02",
  "p03-hoja04-C.png": "p03"
}
```

Compruebe GET /api/datasets/{dataset_id}/validate. Los estados ready y labeled admiten POST /api/train si la validacion completa pasa. Envie dataset_id con el presupuesto de entrenamiento. La cola SQLite se guarda en TRAINING_DIR/jobs.sqlite3. Consulte GET /api/training/{job_id}. Para pausar o reanudar envie POST a esa ruta con el sufijo /pause o /resume. Para cancelar use /cancel. Se conserva /stop por compatibilidad. La recuperacion verifica el contenido del conjunto antes de continuar.

El motor consulta primero el detector global activo compatible cuando hay PostgreSQL configurado. Despues considera resultados del mismo conjunto ordenados por mAP50-95 y detectores globales locales. El nombre y el orden de las clases deben coincidir con los pesos. Una carga manual .pt requiere la huella incluida en TRAINING_TRUSTED_UPLOAD_SHA256, que acepta valores separados por comas. Los candidatos nuevos permanecen bajo TRAINING_DIR/candidates.

La publicacion global es manual. Requiere un modelo activo en PostgreSQL y un informe independiente local en TRAINING_EVALUATIONS_DIR/{model_id}.json. En Compose corresponde a data/evaluations en el anfitrion. El informe contiene los resultados completos de autolearn.evaluation.benchmark bajo champion y challenger. Tambien requiere reviewer, authorization_reference y authorized_for_global=true con permiso expreso que cubra ese uso. No convierta una autorizacion privada en una global. Los resultados se leen del archivo del operador, nunca del cuerpo de una solicitud.

El control administrativo de modelo predeterminado usa POST /api/models/{model_id}/deploy en el servicio privado. El alias /set-as-best aplica el mismo control. Solo se actualiza models.is_default tras validar evidencia y hashes. Si el destino ya existe con otros bytes, la transaccion se revierte. best.pt se conserva. Consulte GET /api/deployment/status para verificar el modelo seleccionado. El retroceso del panel de proyecto no cambia este registro global.

La comprobacion opcional siguiente requiere los binarios de PostgreSQL y el entorno de verificacion de scripts/verify_autolearn.py. Ejecute desde mepdetect-training. La prueba crea un servidor temporal de acceso local con contrasena y usa archivos ficticios. No consulta la base de produccion.

```sh
python tests/check_global_gate.py --pg-bin "$PG_BIN"
```
