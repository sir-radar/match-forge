# PostgreSQL with pgBackRest, for the PITR rehearsals and, after activation, the operating
# server. POSTGRES_IMAGE is compose.yaml's own pinned image (`make pitr-image` passes it).
ARG POSTGRES_IMAGE
FROM ${POSTGRES_IMAGE}
RUN apt-get update \
    && apt-get install -y --no-install-recommends pgbackrest=2.60.0-1.pgdg12+1 \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o postgres -g postgres -m 0700 /var/lib/pgbackrest
