FROM python:3.13-slim

COPY crawler.py server.py /app/
COPY web/ /app/web/
WORKDIR /data
EXPOSE 8080

ENTRYPOINT ["python", "-u", "-X", "utf8", "/app/server.py"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8080", "--data-dir", "/data"]
