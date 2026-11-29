# Add-on Home Assistant : une couche mince sur l'image applicative publiée.
# L'application, ses dépendances, ffmpeg et l'utilisateur blink2video (uid
# 1000) viennent de cette image ; ce fichier n'ajoute qu'un point d'entrée.
# Voir run.sh pour l'adaptation aux options et aux dossiers de Home Assistant.
ARG BUILD_FROM
FROM ${BUILD_FROM}

# Le Supervisor monte /data et /media appartenant à root : il faut pouvoir y
# créer des dossiers et les confier à l'utilisateur de l'image. run.sh
# redescend ensuite vers lui (setpriv) avant de lancer l'application.
USER root
WORKDIR /app

# Les journaux de l'application arrivent ainsi ligne par ligne dans le
# journal de l'add-on, sans attendre le remplissage d'un tampon.
ENV PYTHONUNBUFFERED=1

COPY run.sh /run.sh
RUN chmod 0755 /run.sh

CMD ["/run.sh"]
