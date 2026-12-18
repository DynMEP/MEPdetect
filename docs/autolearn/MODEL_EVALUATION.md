# Evaluacion independiente y cambio de modelo

El servicio conserva el modelo vigente ante una comparacion incompleta. Para medir un candidato, registre un conjunto autorizado con anotaciones exhaustivas siguiendo [la especificacion de datos](DATASET_SPECIFICATION.md). La version de validacion debe contener proyectos ajenos al material de entrenamiento. Reserve test para un informe final una vez fijados los parametros. El preparador de entrenamiento nunca copia esa particion al directorio de YOLO.

## Ejecucion local

El trabajador mide el candidato y el modelo vigente sobre el mismo conjunto val en cada ensayo. Para repetir la medicion de forma aislada, guarde este ejemplo como evaluar.py en mepdetect-training y ejecute python evaluar.py. Sustituya los identificadores de muestra por los del administrador. Use exclusivamente pesos locales de origen confiable. El formato PT puede ejecutar codigo al cargarse.

```python
import json

from autolearn.evaluation import benchmark, compare
from autolearn.registry import checked_path
from autolearn.store import get, scope, settings, transaction

directory = scope("cuenta7", "torre")
candidate_id = "candidate-id"
with transaction(directory) as db:
    cfg = settings(db)
    current = get(db, "models", cfg["active"])
    candidate = get(db, "models", candidate_id)

options = {
    "split": "val",
    "image_size": candidate["parameters"]["image_size"],
    "confidence": candidate["parameters"]["confidence"],
}
reports = [
    benchmark(directory, candidate["corpus_id"], checked_path(directory, record), **options)
    for record in (current, candidate)
]
decision = compare(*reports, critical=cfg["critical"])
print(json.dumps({"reports": reports, "decision": decision}, indent=2, allow_nan=False))
```

La funcion benchmark acepta split igual a test para el informe reservado. Reserve esos resultados para el informe y mantengalos fuera de las decisiones de ajuste y activacion. La demostracion con dibujos generados comprueba el proceso. Solo los conjuntos reales declarados con synthetic igual a false y revisados de forma independiente pueden habilitar un cambio.

## Lectura de las medidas

Para cada imagen se asignan detecciones de mayor a menor puntuacion. Una anotacion solo puede emparejarse con una deteccion de la misma clase en cada umbral de interseccion sobre union (IoU). Las detecciones repetidas cuentan como falsos positivos. El modelo emite hasta 1000 propuestas por imagen a partir de 0.001. La medida AP utiliza todo ese rango de puntuaciones y la precision interpolada en 101 posiciones de exhaustividad. Se emplean los umbrales de [la referencia COCO](https://github.com/cocodataset/cocoapi/blob/master/PythonAPI/pycocotools/cocoeval.py). La evaluacion local usa cajas sin categorias de multitud ni filtros por area y admite mas detecciones por imagen.

| Campo | Interpretacion |
| --- | --- |
| map50 | Media de AP por clase con IoU de 0.50. Solo se incluyen clases presentes en la referencia. |
| map50_95 | Media de AP desde IoU de 0.50 hasta 0.95 en pasos de 0.05. |
| per_class | Para cada ID se informa el nombre, el numero de ejemplos y las medidas de AP y exhaustividad. Una clase ausente tiene medidas nulas. |
| precision, recall, f1 | Fracciones entre 0 y 1 al umbral operativo seleccionado e IoU de 0.50. |
| tp, fp, fn | Aciertos, falsas alarmas y omisiones del detector al mismo umbral operativo. |
| confusion_matrix | Las filas son clases reales y al final desconocidos y fondo. Las columnas son clases predichas y al final ausencia de deteccion. |
| unknown_rejection_rate | Fraccion de objetos marcados como desconocidos que ninguna deteccion conocida cubre con IoU de al menos 0.50. Se informa como nula cuando faltan ejemplos de este tipo. |
| count_mae | Suma de diferencias absolutas entre cantidades reales y estimadas dividida por el numero de pares imagen y clase. |
| count_wape | La misma suma dividida por la cantidad real total de objetos conocidos. El valor 0.05 equivale a 5 por ciento. Si no hay objetos conocidos queda sin valor. |
| latency_ms | Promedio de tiempo de inferencia por imagen, incluida la primera ejecucion y la lectura de las cajas en CPU. |
| sampled_peak_rss_bytes | Mayor memoria residente del proceso observada antes y despues de las predicciones. Los picos intermedios y la memoria de video quedan fuera de esta medida. |
| manual_review_minutes | Tiempo de revision declarado por el responsable del conjunto. Se deja sin valor si falta ese dato. |

El error de cantidad puede ocultar una omision y una falsa alarma de la misma clase en el mismo recorte. Compruebe tambien las cajas y los errores individuales. Las medidas por imagen representan recortes independientes. Para estimar cantidades por lamina completa, use laminas completas o concilie las detecciones en coordenadas comunes antes de medir. No sume ventanas superpuestas sin eliminar duplicados.

## Reglas de decision

El comparador exige la misma version y huella de manifiesto, el mismo numero de imagenes, el mismo umbral operativo y la misma resolucion. Comprueba la taxonomia y las cantidades de referencia de cada clase. Los dos modelos deben tener huellas SHA-256 distintas.

Por defecto, map50_95 debe mejorar al menos 0.005 en escala unitaria. Se rechazan descensos de map50, precision o exhaustividad. Un aumento del error WAPE tambien impide la activacion. Si hay objetos desconocidos revisados, el rechazo de esos objetos debe mantenerse o mejorar. Cada clase critica requiere al menos diez ejemplos y conservar su AP50, AP50-95 y exhaustividad. Si el administrador no indica clases criticas, se vigilan todas.

Estas reglas son umbrales de ingenieria. El minimo de diez objetos no permite por si solo inferir significacion estadistica ni rendimiento en otros proyectos. Amplie la muestra con proyectos independientes antes de adoptar una conclusion general. La verificacion de origen depende del operador que autoriza la importacion. Las huellas detectan cambios posteriores en los archivos.

Una decision favorable permite proponer el cambio. La promocion automatica empieza desactivada. Conserve el historial del proyecto y compruebe las huellas antes de volver a una version anterior. Los resultados de validacion del entrenador quedan en training para diagnostico y la comparacion independiente en metrics y baseline_metrics. La decision se registra en gate.
