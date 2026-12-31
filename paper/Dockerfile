FROM python:3.13-alpine
# tzdata: the paper is ready by breakfast in London, summer and winter
RUN apk add --no-cache tzdata && pip install --no-cache-dir --root-user-action=ignore anthropic==2.25.0
COPY server.py claude.py mcp.py index.html /
CMD ["python", "-u", "/server.py"]
