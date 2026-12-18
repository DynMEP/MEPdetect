El permiso para detectar dispositivos en un plano no autoriza entrenar un modelo compartido. El panel exige que el administrador confirme el permiso privado por archivo. Registre la evidencia contractual por separado. La politica publicada en mepdetect-frontend/privacy.html excluye compartir dibujos de clientes para mejorar modelos generales.

- El tenant es el identificador del administrador activo. No existe una tabla de organizaciones ni delegacion entre cuentas. Un proyecto se identifica por el par cuenta y proyecto. Los dos componentes se transforman en nombres de directorio mediante SHA-256 truncado a 128 bits.
- La clave interna es un secreto de operador con capacidad para atravesar cuentas. Mantenga el puerto 8092 en loopback y restrinja su acceso en el proxy. La API de usuarios ignora la identidad que envie el navegador y limita las rutas que puede reenviar. Configure una clave JWT aleatoria de al menos 32 caracteres.
- Los archivos .pt se tratan como codigo confiable. Compruebe su procedencia por un canal independiente. Las cargas administrativas requieren una huella en TRAINING_TRUSTED_UPLOAD_SHA256. Los archivos del CLI de referencia deben venir de un operador autorizado.
- No monte archivos privados en el directorio de modelos globales. Los datos generales del operador deben tener una autorizacion independiente. La promocion global exige un informe autorizado de solo lectura y una mejora verificable. No hay un proceso que transfiera automaticamente datos de clientes al modelo general.
- El mecanismo de confianza presupone que los operadores del sistema de archivos protegen los manifiestos y sus registros. Las huellas detectan cambios en archivos, no sustituyen una firma ni demuestran la calidad de las anotaciones. Proteja tanto las copias como los registros de los procesos.

Los dibujos permanecen hasta que se solicite su eliminacion. Desactive el proyecto, espere a que el trabajo se detenga y localice su directorio con el comando siguiente desde mepdetect-training. Compruebe la identidad y alcance antes de aplicar el procedimiento de borrado autorizado del operador. Incluya los derivados, los conjuntos exportados, las copias de seguridad y los modelos. La baja de una cuenta en la aplicacion no elimina automaticamente este volumen.

```powershell
python -c "from autolearn.store import scope; import os; print(scope(os.environ['MEP_TENANT'],os.environ['MEP_PROJECT']))"
```

No se presupone cifrado en disco. Restrinja permisos del volumen y cifre los respaldos. Use una maquina de pruebas para archivos no confiables y limite red y memoria de los trabajadores. La instalacion de paquetes puede consultar registros publicos. La inferencia de aprendizaje usa archivos locales. No configure integraciones de telemetria. Revise [las licencias](RESEARCH.md) antes de autorizar un servicio privado comercial.
