# Not alpine: its package manager can't look up addresses inside Docker on Andy's Mac.
FROM python:3.13-slim
RUN apt-get update -q && apt-get install -yq --no-install-recommends postgresql-client && rm -rf /var/lib/apt/lists/*
COPY server.py mcp.py index.html icloud.js /
CMD ["python", "-u", "/server.py"]
