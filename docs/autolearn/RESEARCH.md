# Evidencia y decisiones tecnicas

Revision del 18 de diciembre de 2026. Se consultaron los articulos, el codigo publicado y los metadatos de GitHub (campo `pushed_at` en `https://api.github.com/repos/{owner}/{repo}`). La fecha del ultimo envio orienta sobre actividad del repositorio. No garantiza soporte ni estabilidad. No se enviaron documentos locales.

## Que respalda la literatura

[Hain et al., ECML PKDD 2025, secciones 3 y 4](https://link.springer.com/chapter/10.1007/978-3-662-72243-5_23) conocen la zona de leyenda, detectan regiones con datos sinteticos y aprenden un espacio de similitud contrastivo. Prueban 21 de 141 diagramas. Su 80,9 % corresponde a la asociacion con regiones detectadas. No equivale al mAP ni a la precision de conteo de esta aplicacion. Aqui se buscan tambien encabezados y se permite recortar la region. Los simbolos visualmente identicos requieren contexto o revision.

[Sarkar et al., 2022](https://arxiv.org/abs/2204.13277) localizan tablas y elementos usando redes previamente entrenadas. Es una referencia para separar descubrimiento de tabla, asociacion y localizacion. No se han validado sus pesos ni su transferencia a estas disciplinas.

[Yang et al., 2020](https://arxiv.org/abs/2002.04672) muestran el problema de tratar lo que falta por anotar como fondo. Aqui se exige cobertura completa para entrenar YOLO. Las coincidencias aisladas quedan como propuestas. No se implementa su perdida PU.

Son investigaciones, sin un paquete de inferencia con licencia, compatibilidad o coste de computo asumidos a partir de la publicacion. El prototipo local depende de una leyenda de una columna y cuatro clases artificiales. Sus resultados y los historicos del encargo no son mediciones del sistema integrado.

## Seleccion

| Codigo y licencia indicada por el repositorio | Actividad observada | Funcion, computo local y compatibilidad |
|---|---|---|
| [Ultralytics](https://github.com/ultralytics/ultralytics), AGPL-3.0 | 2026-12 | Se mantiene YOLO11 en 8.3.0, CPU para pruebas y CUDA compatible para ajuste. Comprobar los callbacks contra [el entrenador fijado](https://github.com/ultralytics/ultralytics/blob/v8.3.0/ultralytics/engine/trainer.py). Los pesos generales carecen de la taxonomia MEP. |
| [THU-MIG YOLOE](https://github.com/THU-MIG/yoloe), AGPL-3.0 | 2025-06 | Prompts de imagen. El entorno 8.3.0 comprobado carece de YOLOE. Aislar la [variante de referencia visual](https://docs.ultralytics.com/models/yoloe/) con pesos locales, preferiblemente GPU. Sin evidencia de calidad en simbolos pequenos. |
| [SoftTeacher](https://github.com/microsoft/SoftTeacher), MIT | Archivado, ultimo envio en 2024 | Deteccion semisupervisada en MMDetection, entrenamiento GPU. Se toma la idea de filtrar propuestas. No se importa su entorno ni se afirma usar su algoritmo EMA. |
| [pytorch-metric-learning](https://github.com/KevinMusgrave/pytorch-metric-learning), MIT | 2026-12 | Perdidas y mineria de pares en CPU/GPU. Para pocos recortes bastan primitivas del propio PyTorch. |
| [Autodistill](https://github.com/autodistill/autodistill), Apache-2.0 | 2026-09 | Orquestacion de maestros y alumnos. Consumo, ejecucion local, licencias y transferencia dependen de cada modelo. Se evita descargar o consultar maestros externos. |
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF), AGPL-3.0 | 2026-12 | [Palabras, trazados y renderizado](https://pymupdf.readthedocs.io/en/latest/page.html) en CPU. Se conserva 1.23.8. Los escaneos precisan OCR. |
| [ezdxf](https://github.com/mozman/ezdxf), MIT | 2026-12 | [INSERT y transformaciones](https://ezdxf.readthedocs.io/en/stable/blocks/insert.html) en CPU. Misma version 1.4.3 del detector. Exigir conversion previa de DWG. |
| [FiftyOne](https://github.com/voxel51/fiftyone), Apache-2.0 | 2026-12 | Exploracion local y analisis de errores con base de datos adicional, CPU y disco, GPU para inferencia opcional. Se evita otro almacen de imagenes. |
| [CVAT](https://github.com/cvat-ai/cvat), MIT en el nucleo | 2026-12 | Anotacion local con servicios propios, CPU y RAM para servidor, GPU opcional. Util para revision externa controlada, fuera del despliegue. Revisar licencias de complementos. |
| [VecFormer](https://github.com/tenzinwm10/vecformer), Apache-2.0 | 2026-03 | Analisis vectorial de planos CAD, entorno de investigacion con Torch 2.5.1 y CUDA. Incompatible con el pin actual en el mismo entorno. No se presupone que resuelva leyendas. |
| [autoresearch](https://github.com/karpathy/autoresearch), sin licencia detectada por GitHub | 2026-03 | Experimentos locales con GPU sobre modelos de lenguaje. Solo se adopta la evaluacion con presupuesto limitado. Sin copiar codigo ni permitir ediciones automaticas. |

## Condiciones de uso

El proyecto esta bajo AGPL-3.0. Revisar las obligaciones de entrega de codigo a usuarios remotos y los terminos que [Ultralytics aplica a los pesos](https://www.ultralytics.com/license) y [Artifex a PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html) antes de ofrecer un servicio comercial privado. Si entran en conflicto con la confidencialidad, resolver licencias antes de distribuir o servir. MIT y Apache-2.0 exigen conservar avisos y condiciones aplicables. Los datos, pesos y componentes de terceros pueden tener otros terminos. Esta revision tecnica no otorga permisos sobre planos ni sustituye una revision juridica.
