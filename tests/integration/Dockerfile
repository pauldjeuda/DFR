# Qualification d'une distribution (chantier C7) : installe le .deb puis lance tests/qualification dans un conteneur.
# NON EXÉCUTÉ dans l'environnement de travail (pas de démon Docker) : à lancer sur un hôte Docker, voir README.md.
ARG BASE=debian:12
FROM ${BASE}
ENV DEBIAN_FRONTEND=noninteractive
ARG DEB_PACKAGE
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pytest procps util-linux ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY ${DEB_PACKAGE} /tmp/dfr.deb
RUN apt-get update && apt-get install -y --no-install-recommends /tmp/dfr.deb && rm -f /tmp/dfr.deb && rm -rf /var/lib/apt/lists/*
WORKDIR /work
COPY tests /work/tests
ENV PYTHONPATH=/work DFR_QUALIF=1
CMD ["python3", "-m", "pytest", "tests/qualification", "-v", "-p", "no:cacheprovider"]
