# Lectura de leyendas y busqueda de simbolos

## Trabajo del administrador

Abra el proyecto autorizado. Registre las clases en el orden del modelo existente. La posicion de cada nombre fija el identificador a partir de cero. Anada clases nuevas al final. Al importar un plano, el servicio guarda la huella del archivo y lo analiza dentro del proyecto. Revise en la galeria que cada recorte contenga el simbolo completo y que la descripcion le corresponda. Un nombre exacto tiene prioridad. Si dos nombres solo difieren en puntuacion, una forma abreviada ambigua queda sin asignar.

Cuando falte una referencia, abra la vista previa de su pagina. Seleccione el simbolo sin incluir la descripcion de la tabla. Escriba su significado y vuelva a ejecutar la extraccion. Para descartar una zona del conteo, use el tipo de region de exclusion. Las regiones se conservan en el proyecto. Aprobar una propuesta aislada no certifica que se hayan marcado todos los dispositivos de la lamina.

## Coordenadas y procedencia

Las paginas se numeran desde uno. Las cajas tienen formato [x0, y0, x1, y1]. La vista de seleccion usa la misma extension que devuelve el servidor. Se busca primero en todas las paginas y se vuelve a recorrer el documento con las referencias reunidas. Esto permite colocar la leyenda al final del juego de planos.

| Origen | Sistema | Tratamiento |
| --- | --- | --- |
| PDF | pdf_points | Puntos de la pagina sin rotacion, con origen superior izquierdo. Se conserva el giro original. La vista previa deshace /Rotate en memoria. El factor de renderizado se guarda por pagina. |
| PNG y JPEG | pixels | Se respeta la orientacion EXIF. Las zonas transparentes se componen sobre blanco. |
| TIFF | pixels | Cada fotograma se lee como pagina independiente. |
| DXF | cad_world | Unidades originales del espacio modelo. El eje Y crece hacia arriba. La vista previa invierte Y. |
| DWG | Sin lectura directa | Exporte a DXF o PDF con la herramienta CAD autorizada. Compruebe unidades, referencias externas y conteos de control antes de importar el resultado. |

En PDF se conservan las operaciones de dibujo dentro del recorte junto con sus curvas y rellenos. El indice compara aristas normalizadas y puntos de control. Puede reunir pares de fragmentos con extremos coincidentes. Admite cierres de polilineas tanto explicitos como implicitos. La comparacion vectorial se omite si el significado puede depender de texto incrustado. La busqueda por imagen sigue disponible.

En DXF se leen los bloques antes de renderizar. Se guardan las etiquetas DXF de sus entidades, las capas, los atributos de las inserciones y las cajas en coordenadas de dibujo. Las matrices 4 por 4 incluyen los bloques padres. Las cajas de instancias anidadas pueden ser conservadoras con giros oblicuos. Los nombres de bloque coincidentes necesitan ademas la misma huella de definicion y de sus hijos. Una definicion repetida sin clasificar genera un ejemplo para revision. No entra en las cantidades. El lector rechaza imagenes y calcos externos. La vista es una proyeccion superior del espacio modelo. No interpreta todas las convenciones de hojas de presentacion ni modelos 3D.

Los lectores usan [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/page.html) y el [modelo de inserciones de ezdxf](https://ezdxf.readthedocs.io/en/stable/blocks/insert.html). Consulte las [limitaciones del renderizador](https://ezdxf.readthedocs.io/en/stable/addons/drawing.html) si la vista difiere del original.

## Leyendas con los nombres debajo

Cuando la pagina escaneada carece de encabezado, el lector busca columnas de paso regular separadas por bandas verticales blancas. Comprueba la altura de los trazos frente al texto, la alineacion del rotulo y la repeticion de las filas. La regla exige al menos seis celdas, vocabulario electrico y ocupacion de al menos el 85 % de la matriz. Una coincidencia completa marca la pagina como leyenda para excluirla del conteo. El campo method vale ocr_grid.

Revise la grafia de los rotulos de varias lineas y los calificadores de tension antes de aprobar. Al crear una clase conserve por separado las variantes con distinto significado. Dos simbolos de significado equivalente pueden apuntar al mismo identificador. El texto incrustado dentro de un instrumento forma parte de su imagen. La lectura de un caracter por OCR no prueba la identidad del dispositivo.

## Reconocimiento y revision

La lectura prioriza las palabras nativas. Para escaneos se usa [Tesseract local](https://tesseract-ocr.github.io/tessdoc/Installation.html). Se usan los idiomas disponibles entre ingles y espanol. Si falta el ejecutable o se superan 30 segundos, se conserva una advertencia. Los encabezados determinan la disciplina y delimitan columnas. Cada descripcion se asocia con trazos a la izquierda. Las tablas con texto invertido, columnas poco separadas o parrafos largos pueden requerir seleccion manual. El texto de revision se infiere de etiquetas como REV B. Prevalece la revision aportada al importar.

Las leyendas detectadas, ciertos cajetines, tablas de equipos y detalles se apartan de la busqueda. Si una etiqueta de detalle o tabla no tiene marco identificable, se excluye conservadoramente la pagina completa. Revise las zonas excluidas al comparar resultados. Este filtro se aplica en el flujo de aprendizaje del proyecto. El detector general conserva su comportamiento anterior.

La correlacion normalizada recorre ventanas solapadas con cuatro giros ortogonales y factores de escala de 0.75 a 1.25 en pasos de 0.25. Las cajas competidoras se agrupan con IoU de al menos 0.45. El registro conserva los momentos de Hu y compara la compacidad y el area relativa de los contornos. Tambien comprueba los huecos interiores. Una similitud de contorno inferior a 0.35 impide la aceptacion automatica. El campo de calidad de una referencia mide la ocupacion de filas y columnas por tinta. La similitud de una deteccion tampoco es una probabilidad de acierto.

Con clases distintas se ajusta en CPU una proyeccion de 256 entradas a 32 salidas. Usa 12 pasos de Adam con perdida de tripletas. Los positivos introducen desenfoque leve o cambios de resolucion. El negativo se elige por cercania entre dibujos de otra clase. Se excluyen los duplicados exactos. Si falta un negativo valido, se conserva el descriptor normalizado de tinta. El ajuste es local a la extraccion. El identificador de la proyeccion distingue espacios de comparacion. Al buscar de nuevo, los recortes de la biblioteca se codifican con la misma proyeccion que los candidatos.

Una diferencia inferior a 0.06 entre las dos mejores clases deja el resultado sin asignar. Tambien se abstiene ante una discrepancia con el detector o una similitud de representaciones inferior a 0.5. Una descripcion vecina literal puede resolver ambiguedades. Para aceptar automaticamente se requiere referencia aprobada, giro permitido, coincidencia con el modelo YOLO del proyecto y un umbral calibrado para esa clase. Un empate entre referencias de la misma clase da prioridad a la aprobada. Los parametros iniciales de busqueda se deben validar para cada familia de planos.

Se admiten hasta 100 paginas, 12 millones de pixeles por imagen, 128 regiones manuales y 256 referencias por busqueda. En PDF la resolucion se reduce si la pagina rebasa el presupuesto. Por seguridad, el lado mayor se limita a 20 000 puntos en PDF y 32 767 pixeles en archivos de imagen. El presupuesto de salida es de 10 000 propuestas por documento. Las plantillas de imagen se comparan hasta 512 pixeles de lado. La deteccion de lineas abiertas, tramas densas y escalas muy distintas puede fallar.

## Prueba local

Ejecute desde el directorio del servicio de entrenamiento con su entorno activado. El archivo ZIP original se lee solo como fuente de datos. Se verifica su SHA-256. No se ejecuta el codigo del prototipo.

~~~powershell
python -m pytest tests/test_legend_vision.py -q
~~~

Se midieron seis laminas artificiales de un solo estilo con 120 objetos conocidos y 24 distractores. La tabla usa asignacion uno a uno con IoU minimo de 0.50. Incluye propuestas para revision con clase y excluye las rechazadas y desconocidas. Los tiempos son por juego completo, incluyendo lectura y escritura local. El primer recorrido del conjunto de prueba obtuvo 102 aciertos y 18 omisiones con vectores. Se reprodujo la diferencia entre versiones del lector en las laminas de desarrollo y se corrigio el cierre implicito de polilineas. Los resultados posteriores sirven para regresion. Ese conjunto ya se habia consultado y carece de independencia para promover modelos.

| Metodo | Aciertos | Falsos positivos | Omisiones | mAP50 | mAP50-95 | WAPE | Segundos |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Geometria vectorial | 120 | 0 | 0 | 1.000 | 0.450 | 0.000 | 0.30 |
| Plantilla fija | 0 | 0 | 120 | 0.000 | 0.000 | 1.000 | 1.23 |
| Plantilla con giro | 0 | 0 | 120 | 0.000 | 0.000 | 1.000 | 4.13 |
| Plantilla con giro y escala | 14 | 0 | 106 | 0.121 | 0.047 | 0.883 | 11.60 |
| Combinacion local sin YOLO | 120 | 0 | 0 | 1.000 | 0.450 | 0.000 | 11.62 |

Los 24 distractores quedaron sin deteccion conocida. Esto incluye casos sin propuesta. El mAP50-95 refleja la perdida de precision de las cajas al exigir mas solapamiento. Para aislar la clasificacion se suministraron los 120 recortes conocidos con su ubicacion real. Los momentos de Hu acertaron 44. El descriptor de tinta acerto 100. La proyeccion aprendida acerto 78. Estos ultimos resultados dependen de disponer de las cajas. No se midio la precision en obras reales.

## Experimento opcional con YOLOE

Use un entorno separado con una version que admita [referencias visuales externas](https://docs.ultralytics.com/models/yoloe/). El entorno principal usa Ultralytics 8.3.0. No incluye YOLOE. Ejecute sin salida a Internet y use exclusivamente pesos locales de confianza. La variable approved_library del ejemplo corresponde a la salida de approved para ese mismo proyecto. Los identificadores temporales de YOLOE se traducen a las clases aprobadas. Falta medir este adaptador con pesos compatibles.

~~~python
import os
os.environ["YOLO_OFFLINE"] = "true"
os.environ["YOLO_AUTOINSTALL"] = "false"

from autolearn.store import approved, scope, settings, transaction
from autolearn.vision import analyze
from autolearn.vision_prompt import local_yoloe

folder = scope("tenant_id", "project_id")
with transaction(folder) as db:
    approved_library = approved(db, folder)
    classes = settings(db)["classes"]

result = analyze(
    "authorized-plan.pdf",
    folder / "private-experiment",
    classes=classes,
    library=approved_library,
    visual_prompt=local_yoloe("trusted-local-yoloe-seg.pt"),
)
~~~
