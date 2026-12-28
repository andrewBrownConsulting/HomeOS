# The database image the app already uses, so this adds almost nothing to the disk.
FROM ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0@sha256:bcf63357191b76a916ae5eb93464d65c07511da41e3bf7a8416db519b40b1c23
COPY --from=restic/restic:0.20.0 /usr/bin/restic /usr/local/bin/
RUN apt-get update -q && apt-get install -yq --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/*
COPY backup /usr/local/bin/
ENTRYPOINT ["backup"]
CMD ["nightly"]
