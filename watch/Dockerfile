FROM python:3.13-alpine
RUN pip install --no-cache-dir --root-user-action=ignore anthropic==2.25.0
COPY server.py mcp.py claude.py index.html starters.json /
CMD ["python", "-u", "/server.py"]
