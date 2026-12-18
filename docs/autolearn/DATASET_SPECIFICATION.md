# Datos de aprendizaje por proyecto

Cada proyecto tiene su propio registro en AUTOLEARN_ROOT. El administrador importa un plano con permiso para el proyecto y aprueba los recortes en la galeria. Al crear una version, el servicio lee las referencias vigentes y respeta el orden de las clases. La primera posicion tiene el ID 0. Conserve los nombres de un modelo existente en su orden original y agregue clases al final. Un recorte rechazado, sustituido o sin ID queda fuera del generador.

## Generacion y exportacion

El lado inicial mide 1024 pixeles. Se admiten lados de 128 a 2048, incluidos 640, 1280 y 1536. El formulario acepta hasta 100000 muestras por solicitud. El servidor limita la cantidad a 1000 por defecto mediante AUTOLEARN_MAX_SAMPLES. Antes de aumentar el limite, mida el espacio de una prueba corta. AUTOLEARN_DATASET_BYTES limita cada version a 2147483648 bytes de forma predeterminada. El presupuesto de copias por ensayo, AUTOLEARN_RUN_BYTES, parte de 4294967296 bytes. Reserve espacio adicional para los pesos y los archivos de trabajo.

La semilla controla la escena, la posicion y el ruido. Cada ronda reparte las inserciones entre las clases aprobadas. Dentro de cada clase se elige una variante. El valor de negative_fraction es la probabilidad de crear una imagen sin objetos. El archivo de etiquetas de un negativo existe y esta vacio. La cantidad observada puede diferir de la fraccion solicitada.

El parametro augmentation_strength entre 0 y 1 controla el rango de escala y el deterioro de la imagen, incluidos cambios de trazo, desenfoque, contraste, resolucion y compresion. El administrador selecciona giros por referencia mediante allowed_rotations. La opcion inicial conserva la orientacion. Autorice otros giros solo si conservan el significado del simbolo y su texto. No se aplican reflejos.

| Archivo | Contenido |
| --- | --- |
| classes.txt | Un nombre por linea en orden canonico. |
| data.yaml | Catalogo de clases y ruta del material sintetico de entrenamiento. |
| images/train y labels/train | JPEG con su archivo YOLO del mismo nombre base. |
| manifest.jsonl | Una linea por imagen con sus huellas SHA-256, anotaciones de insercion y referencias de origen. |
| annotations.json | COCO con el ID canonico, cajas en pixeles y area. |
| metadata.json | Version del generador, semilla, parametros, distribucion y huella del manifiesto. |

Una fila YOLO contiene el ID y despues el centro horizontal, el centro vertical, el ancho y el alto. Las cuatro coordenadas se dividen por la dimension correspondiente. El origen queda arriba a la izquierda. En COCO y en el manifiesto la caja usa la esquina superior izquierda y las dimensiones en pixeles. La caja procede de la extension visible de la tinta insertada antes del ruido de escaneo. El manifiesto se procesa de forma secuencial para generar COCO.

Una misma leyenda produce solo material de entrenamiento. La vista de YOLO recibe validacion de otro proyecto. La demostracion genera un conjunto independiente de prueba funcional con dibujos procedimentales y lo marca como sintetico.

## Incorporacion de recortes revisados

Asigne cada proyecto de origen a una sola particion antes de cortar las hojas. Mantenga todas las revisiones de una lamina en esa particion. Use identificadores estables, incluso al cambiar el nombre del archivo. Calcule source_sha256 sobre los bytes de la hoja original antes del recorte. Si una familia aparece con diferentes nombres de proyecto, indique el mismo source_family en todas las versiones. El registro conserva las asignaciones entre importaciones. El contenido de train incluye tambien los planos del proyecto de destino.

Un operador autorizado prepara un archivo JSON local en la carpeta que contiene las imagenes y las etiquetas. La demostracion crea un ejemplo completo llamado evaluation/corpus.json. Para generar el ejemplo sin entrenar, ejecute desde mepdetect-training con una ruta de salida nueva.

```sh
python -m autolearn.demo ./demo-datos
```

El siguiente fragmento representa una fila de samples para una region real. Los identificadores y la huella se sustituyen por los de la fuente autorizada.

```json
{
  "image": "recortes/sala_8.png",
  "label": "etiquetas/sala_8.txt",
  "split": "val",
  "kind": "verified",
  "complete": true,
  "source_project": "edificio-B",
  "source_family": "edificio-B-E104",
  "revision": "C",
  "source_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "expected_count": 2,
  "expected_class_counts": {"0": 1, "1": 1},
  "unknown_boxes": [[10, 12, 35, 40]]
}
```

En el nivel superior se requieren classes en el mismo orden del proyecto, samples, el identificador del revisor independiente en reviewer y la referencia del permiso en authorization_reference. El objeto authorized_for incluye tenant y project del destino. Declare synthetic como false solo cuando la evaluacion sea real y haya sido verificada. La ausencia de ese dato impide la promocion. Puede indicar review_minutes para medir el esfuerzo de revision.

La importacion exige al menos un recorte de validacion en val y uno de prueba en test, ambos con kind igual a verified. El conjunto train admite ademas pseudo cuando se ha confirmado la cobertura completa de la region. Excluya los recortes parcialmente anotados. Una deteccion aceptada de forma individual nunca acredita que se hayan identificado todos los elementos del resto de la imagen.

Las imagenes deben ser PNG o JPEG en posicion vertical normal, sin giro EXIF pendiente y de hasta 16 megapixeles. Los totales de control independientes son opcionales. Cuando se proporcionan, el servicio comprueba el total de objetos conocidos y el desglose por ID. Para medir el rechazo de elementos ajenos al catalogo puede incluir unknown_boxes en val y test. Sus coordenadas son los extremos de la caja en pixeles, en orden x1, y1, x2, y2. No incluya esos objetos en las etiquetas YOLO.

Una vez habilitado el proyecto, ejecute la importacion en el entorno privado del servicio. Este ejemplo usa la cuenta cuenta7 y el proyecto torre. Use el mismo AUTOLEARN_ROOT que el proceso de entrenamiento.

```sh
python -m autolearn.corpus cuenta7 torre ./revision/corpus.json
```

La consola devuelve el identificador del conjunto y sus avisos. Se rechazan incoherencias de clase, cajas duplicadas o invalidas, referencias fuera del directorio y contaminacion entre particiones. Un SHA-256 detecta repeticiones exactas. Una miniatura cuantizada y una huella perceptual de diferencias ayudan a detectar cambios leves entre versiones. Se conservan miniaturas privadas de 32 por 32 en el registro para estas comprobaciones. Revise los avisos sobre clases ausentes, desequilibrios superiores a cinco veces o recortes parecidos en la misma particion. La comparacion visual puede fallar tras un giro o recorte grande. Los identificadores de fuente siguen siendo necesarios.

## Muestreo y trazabilidad

Cada ensayo usa copias privadas y verifica las huellas de las imagenes y de las anotaciones. El operador puede variar synthetic_fraction y verified_fraction. Ambas comienzan en 1. La proporcion pseudo_fraction parte de 0. Las proporciones son probabilidades de inclusion independientes, nunca se aplican a validacion. Una seleccion que deja vacio el entrenamiento falla.

El valor replay_limit limita el numero de recortes historicos. El muestreo sin reemplazo favorece clases poco frecuentes en versiones compatibles de la misma cuenta y proyecto. Solo se reutilizan recortes train verificados. El conjunto de prueba queda fuera de las carpetas visibles para el entrenador. La comprobacion de integridad detecta cambios de archivos, pero la legitimidad del permiso y la correccion semantica dependen de la revision independiente.

## Exportacion de propuestas revisadas

Revise la pagina completa, incluidas las zonas en blanco y las propuestas descartadas. Corrija los identificadores erroneos y resuelva cada desconocido. El descarte automatico de una propuesta requiere confirmacion humana antes de exportar. Si falta un dispositivo en la pagina, no certifique la cobertura. Corrija primero la deteccion o prepare un recorte con todas sus anotaciones de forma independiente.

El operador ejecuta la herramienta desde mepdetect-training con el mismo AUTOLEARN_ROOT de la cuenta. Sustituya los identificadores y los totales por los de la pagina revisada. En este ejemplo ya existe la carpeta privada revision y se crea una subcarpeta nueva llamada E104. La pagina 2 tiene dos objetos de clase 0 y dos de clase 1. Un ID ausente en --expected equivale a cero. El indicador --complete declara que se reviso toda la pagina y que los totales independientes coinciden con todas las detecciones admitidas.

```sh
python -m autolearn.review_export cuenta7 torre ID_PLANO 2 ./revision/E104 --reviewer operador7 --authorization-reference permiso42 --expected 0=2,1=2 --complete --revision B --size 1024
```

La numeracion de paginas comienza en 1. Puede omitir --revision si la revision ya consta en el registro. La herramienta verifica la huella del plano y de la vista previa. Solo admite fuentes autorizadas para el entrenamiento privado del proyecto. Las zonas excluidas se cubren en blanco sobre una copia. La conversion a pixeles invierte el eje vertical en DXF. El corte busca un espacio entre simbolos y puede conservar un recorte mayor que el lado solicitado para mantener integro un objeto. Cada caja se exporta una vez.

El archivo fragment.json relaciona las imagenes PNG con sus etiquetas TXT. El fragmento solo contiene material train. Si queda alguna propuesta AUTO_ACCEPTED, toda la pagina se guarda como pseudo. Si todas las propuestas aceptadas fueron aprobadas por el revisor, se usa verified. Este paso no registra un corpus ni modifica el detector.

Para incorporar los resultados a un manifiesto autorizado que contiene los proyectos de validacion y prueba, ejecute el ejemplo desde el directorio que contiene la carpeta revision. Compruebe previamente que el permiso cubre el conjunto completo. El ejemplo escribe una nueva version y conserva los archivos originales.

```python
import json
from pathlib import Path

folder = Path("revision")
spec = json.loads((folder / "corpus.json").read_text(encoding="utf8"))
part = json.loads((folder / "E104" / "fragment.json").read_text(encoding="utf8"))
for key in ("classes", "authorized_for"):
    if part[key] != spec[key]:
        raise ValueError("Incompatible project or taxonomy")
for row in part["samples"]:
    for key in ("image", "label"):
        row[key] = "E104/" + row[key]
    spec["samples"].append(row)
with (folder / "corpus-v2.json").open("x", encoding="utf8") as out:
    json.dump(spec, out, indent=2)
```

Importe la version nueva con el comando del apartado anterior sustituyendo corpus.json por corpus-v2.json. Mantenga las exportaciones en almacenamiento privado. El operador es responsable de su custodia y de aplicar el plazo de conservacion del proyecto.

## Prueba reproducible de volumen reducido

La prueba de referencia crea cien imagenes de 1024 pixeles con dos simbolos procedimentales y la semilla 42. Comprueba las huellas y el numero de anotaciones en los dos formatos. Imprime las cantidades, el espacio empleado y el tiempo local. Ejecute desde mepdetect-training con el entorno de pruebas activo.

```sh
python -m pytest -q -s tests/test_legend_data.py::test_procedural_export_baseline
```
