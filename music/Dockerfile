FROM deluan/navidrome:0.64.2 AS navidrome

FROM alpine:3.22
ARG SLSKD_VERSION=0.26.2

RUN apk add --no-cache python3 py3-pip ffmpeg chromaprint libstdc++ libgcc icu-libs unzip curl \
    && pip install --no-cache-dir --break-system-packages fastapi==0.115.12 uvicorn==0.34.2 httpx==0.28.1 \
       ytmusicapi mutagen "yt-dlp[default]"

RUN case "$(uname -m)" in aarch64) a=musl-arm64 ;; *) a=musl-x64 ;; esac \
    && wget -qO /tmp/slskd.zip "https://github.com/slskd/slskd/releases/download/${SLSKD_VERSION}/slskd-${SLSKD_VERSION}-linux-${a}.zip" \
    && mkdir -p /slskd && unzip -q /tmp/slskd.zip -d /slskd && rm /tmp/slskd.zip && chmod a+x /slskd/slskd

COPY --from=navidrome /app/navidrome /usr/local/bin/navidrome
COPY app /app
COPY run.sh /run.sh
RUN chmod a+x /run.sh && mkdir -p /data && chown 1000:1000 /data

EXPOSE 8090 4533 50300
CMD ["/run.sh"]
