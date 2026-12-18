# Servidor local con Docker Compose

El archivo de la raiz levanta PostgreSQL, Redis, las API de usuarios, deteccion y entrenamiento y la interfaz nginx. El perfil opcional solicita una GPU para el servicio de entrenamiento. La inferencia del detector general conserva su perfil de CPU.

## Preparacion

En Ubuntu use los paquetes firmados de [Docker Engine y Compose](https://docs.docker.com/engine/install/ubuntu/). Para CUDA instale el [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) sobre una maquina que ya tenga un controlador NVIDIA operativo. Desde PowerShell se puede entrar en la copia del repositorio dentro de WSL2.

~~~powershell
wsl.exe -d Ubuntu -u root --cd /mnt/c/<ruta>/MEPdetect
~~~

En un equipo Linux use una cuenta con acceso al daemon de Docker. Ejecute los siguientes comandos desde la raiz de la copia privada. El perfil CPU solo requiere las dos primeras comprobaciones.

~~~bash
docker info --format '{{.ServerVersion}}'
docker compose version
nvidia-smi
docker run --rm --network=none --gpus all nvidia/cuda:12.8.1-base-ubuntu24.04 nvidia-smi
~~~

## Primera ejecucion aislada

Use una copia nueva que carezca de datos de produccion y de variables exportadas de otro entorno. Los montajes relativos se resuelven dentro del repositorio. Cambiar solo el nombre del proyecto Compose no aisla esos directorios. Conserve las claves en el sistema Linux y use el archivo de variables explicitamente. Este ejemplo usa un acceso local sin reCAPTCHA. Antes de exponer el sitio configure las claves del servidor y del navegador, active reCAPTCHA y proteja el proxy con TLS.

~~~bash
set -eu
umask 077
cfg="$HOME/.config/mepdetect/legend-local.env"
mkdir -p "$(dirname "$cfg")"
if [ ! -e "$cfg" ]; then
  (
    set -C
    {
      printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
      printf 'SECRET_KEY=%s\n' "$(openssl rand -hex 32)"
      printf 'TRAINING_API_KEY=%s\n' "$(openssl rand -hex 32)"
      printf 'RECAPTCHA_ENABLED=false\nTRAINING_CONCURRENCY=0\nAUTOLEARN_WORKERS=1\n'
    } > "$cfg"
  )
fi
mkdir -p data/uploads data/results data/models data/datasets data/training data/evaluations
compose=(docker compose --env-file "$cfg" -p mepdetect_legend -f docker-compose.yml -f docker-compose.cuda.yml)
"${compose[@]}" config --quiet
"${compose[@]}" up -d --build --wait --wait-timeout 180
"${compose[@]}" ps
"${compose[@]}" exec training-api python -c 'import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0))'
"${compose[@]}" exec user-api python admin_tools.py create-admin
~~~

Para CPU use la siguiente definicion de compose en lugar de la anterior. Omita la comprobacion de CUDA y mantenga el resto del procedimiento. Para usar tambien la cola global establezca TRAINING_CONCURRENCY=1 en el archivo de configuracion. Con una sola GPU conviene mantener como maximo un trabajo de entrenamiento a la vez.

~~~bash
compose=(docker compose --env-file "$cfg" -p mepdetect_legend -f docker-compose.yml)
~~~

Entre por [login](http://127.0.0.1:8090/login). Abra [administracion](http://127.0.0.1:8090/admin) y elija Autonomous Learning. La interfaz local espera los puertos predeterminados 8090 a 8093. El navegador necesita llegar a user-api en 8093. Con un dominio propio use un proxy del mismo origen para autenticacion y administracion. La clave interna se queda entre las API.

Las migraciones se ejecutan al inicializar cada servicio. No importe una copia de produccion para esta prueba. La API de usuarios aplica migrations/001_model_registry.sql. Cada proyecto abre su estado privado bajo data/training/autolearn y aplica autolearn/migrations/001.sql. Los pesos de prueba de la imagen del detector son genericos y no proporcionan las clases de un modelo de instalaciones.

## Prueba y apagado

~~~bash
for port in 8090 8091 8092 8093; do curl -fsS "http://127.0.0.1:$port/health"; done
"${compose[@]}" exec -T training-api python -m autolearn.demo "/tmp/pilot-$(date +%s)" --count 4 --train --device 0 --image-size 320 --epochs 1
"${compose[@]}" logs --tail 40 training-api
~~~

Para el perfil CPU sustituya --device 0 por --device cpu. El piloto genera un PDF en el contenedor y comprueba que el candidato quede inactivo. En un proyecto real, use la [guia de entrenamiento](TRAINING_GUIDE.md) para registrar la referencia y la validacion. Cerrar la demostracion no requiere borrar volumenes.

~~~bash
"${compose[@]}" down
~~~

Los datos de PostgreSQL y las carpetas persistentes permanecen en el equipo. Para reiniciar abra la misma carpeta, vuelva a definir cfg y compose y ejecute el comando up. El [procedimiento de retroceso](TRAINING_GUIDE.md) trata por separado el modelo privado y la seleccion global.

La imagen CUDA verificada en este equipo tambien se puede ejecutar sin red y sin montar archivos del anfitrion. Este comando no requiere que la aplicacion este levantada.

~~~bash
docker run --rm --network=none --gpus all --no-healthcheck mepdetect-pilot-training-api:cu128 python -m autolearn.demo /tmp/offline-pilot --count 4 --train --device 0 --image-size 320 --epochs 1
~~~
