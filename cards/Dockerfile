# 3.14 or later, as new Anki files are packed with zstd
FROM python:3.14-alpine
RUN pip install --no-cache-dir --root-user-action=ignore fsrs==6.3.5 anthropic==2.25.0
COPY server.py anki.py claude.py index.html /
CMD ["python", "-u", "/server.py"]
