FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1

RUN adduser -D appuser
WORKDIR /app
COPY server.py /app/server.py

USER appuser
EXPOSE 8080

CMD ["python", "/app/server.py"]
