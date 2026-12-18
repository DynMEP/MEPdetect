# Instalacion local en Windows

Ejecute PowerShell desde la raiz de la rama de trabajo. Este flujo separa el entrenamiento nativo de los servicios de Docker. Para levantar el panel con las API y las bases de datos use [el procedimiento de Compose](INSTALLATION_LINUX.md) dentro de Ubuntu en WSL2.

## Equipo y entornos

La prueba local uso Python 3.11 y uv. En esta maquina se instalaron el entorno GPU y Tesseract en el perfil local del usuario. Puede ejecutar directamente la segunda seccion de comandos si ya existen. Para otro equipo instale Python 3.11, uv y [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) con los datos eng y spa. Compruebe el controlador con nvidia-smi.

La RTX 5080 requiere un entorno distinto al de referencia del proyecto. Se eligieron [PyTorch 2.7.1 y torchvision 0.22.1 para CUDA 12.8](https://pytorch.org/get-started/previous-versions/) por el [soporte para Blackwell](https://pytorch.org/blog/pytorch-2-7/). Ultralytics sigue en 8.3.0. En un equipo nuevo, cree el entorno con los siguientes comandos desde la raiz.

~~~powershell
$dir = "$env:LOCALAPPDATA\MEPdetect\legend-cu128"
$py = "$dir\Scripts\python.exe"
uv venv $dir --python 3.11
uv pip install --python $py --no-deps --index-url https://download.pytorch.org/whl/cu128 -r mepdetect-training/requirements-cu128.txt
Get-Content mepdetect-training/requirements.txt | Where-Object { $_ -notmatch '^torch(vision)?==' } | uv pip install --python $py -r mepdetect-training/requirements-cu128.txt -r -
uv pip check --python $py
~~~

## Demostracion en la GPU instalada

~~~powershell
$py = "$env:LOCALAPPDATA\MEPdetect\legend-cu128\Scripts\python.exe"
$env:PATH = "$env:LOCALAPPDATA\MEPdetect\tesseract;$env:PATH"
$env:PYTHONUTF8 = "1"
$env:YOLO_OFFLINE = "true"
$env:YOLO_AUTOINSTALL = "false"
$env:OMP_NUM_THREADS = "2"
$env:MKL_NUM_THREADS = "2"
$run = Join-Path $env:TEMP ("mep-" + [guid]::NewGuid().ToString("N").Substring(0,8))
tesseract --list-langs
& $py -c "import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0), torch.version.cuda)"
Push-Location mepdetect-training
& $py -m autolearn.demo $run --train --count 24 --device 0 --image-size 1024 --epochs 2
& $py -m pytest tests -q
Pop-Location
Get-Content "$run\report.json"
~~~

El informe queda en una carpeta nueva. No active el candidato de demostracion. Para la CPU instale mepdetect-training/requirements.txt en otro entorno y cambie a --device cpu. Para una comprobacion corta use --count 8 --image-size 160 --epochs 1. El generador sigue creando imagenes de 1024 pixeles.

## Pruebas con planos privados

Las herramientas de piloto sobre planos reales no forman parte del repositorio: leen carpetas privadas y guardan resultados que no deben publicarse. Se conservan fuera del arbol de Git, en el equipo del operador.

## Verificacion del sistema

Se necesitan Chrome y una distribucion local de PostgreSQL con pg_ctl e initdb. El verificador crea una instancia temporal en loopback. Reemplace la ubicacion de los binarios si es distinta. Ejecute como usuario ordinario. Los entornos de prueba se crean una sola vez.

~~~powershell
$qa = "$env:LOCALAPPDATA\MEPdetect\qa"
$qaPy = "$qa\Scripts\python.exe"
$back = "$env:LOCALAPPDATA\MEPdetect\qa-detection"
$backPy = "$back\Scripts\python.exe"
$pg = "$env:ProgramFiles\PostgreSQL\15\bin"
$browser = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
uv venv $qa --python 3.11
uv pip install --python $qaPy -r mepdetect-training/requirements.txt -r mepdetect-user-api/requirements-user-api.txt playwright==1.66.1
uv venv $back --python 3.11
uv pip install --python $backPy -r mepdetect-backend/requirements.txt pytest==7.4.4 httpx==0.26.0
& $backPy -m pytest mepdetect-backend/tests -q
& $qaPy -m pytest mepdetect-user-api/tests -q
Push-Location mepdetect-training
& $qaPy -m pytest tests -q
& $qaPy tests/check_global_gate.py --pg-bin $pg
Pop-Location
& $qaPy scripts/verify_autolearn.py --pg-bin $pg --browser $browser --cuda-python $py
~~~

Para verificar solo la interfaz y el acceso sin aceleracion omita --cuda-python y su argumento. El verificador bloquea las peticiones del navegador fuera del origen temporal. No necesita credenciales reales de facturacion ni de reCAPTCHA.

## Repetir el ensayo de la matriz escaneada

Los dos scripts especificos de la hoja revisada se conservaron solo en la carpeta privada. El primero coteja el archivo con la huella de la hoja inspeccionada. La asignacion de las 26 clases sirve exclusivamente para esa hoja. Una diferencia en el orden o en la lectura de los textos interrumpe la ejecucion. Para usar otra leyenda abra el panel y revise las asociaciones. El segundo script prepara controles geometricos independientes para cinco clases y realiza un ajuste breve con el inicializador generico verificado.

En el equipo del piloto abra PowerShell en la raiz y defina $py y el PATH de Tesseract como en la demostracion inicial. El comando conserva intactos los resultados registrados. La carpeta de salida nueva debe ser hermana de generic.

~~~powershell
$base = "$env:LOCALAPPDATA\MEPdetect"
$dest = Join-Path $base ("grid-" + [guid]::NewGuid().ToString("N").Substring(0,8))
New-Item -ItemType Directory -Path $dest | Out-Null
Copy-Item -LiteralPath "$base\legend-source-01\reviewed_grid.py","$base\legend-source-01\controls_experiment.py" -Destination $dest
$env:PYTHONPATH = (Resolve-Path mepdetect-training).Path
& $py "$dest\reviewed_grid.py" "$env:USERPROFILE\Downloads\legend.pdf"
if ($LASTEXITCODE -ne 0) { throw "Review required" }
& $py "$dest\controls_experiment.py"
~~~
