FROM python:3.11-slim
WORKDIR /app
COPY server/registryd/ server/registryd/
COPY server/admin.py server/
RUN mkdir /data && chown nobody /data
USER nobody
ENV PYTHONDONTWRITEBYTECODE=1
EXPOSE 8080
ENTRYPOINT ["python3", "-B", "-m", "server.registryd.http", "--host", "0.0.0.0", "--volume", "/data"]
