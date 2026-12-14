FROM postgres:16-alpine@sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d
COPY data/ /app/data/
COPY db/bootstrap.sql db/build-db /opt/retirement/db/
RUN mkdir /var/lib/retirement && chown postgres:postgres /var/lib/retirement
USER postgres
ENV PGDATA=/var/lib/retirement
RUN sh /opt/retirement/db/build-db
