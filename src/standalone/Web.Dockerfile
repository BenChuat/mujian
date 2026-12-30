FROM python:3.13-alpine
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data WORK_DIR=/work
WORKDIR /app
COPY requirements.txt ./
RUN pip install --only-binary=:all: --no-cache-dir -r requirements.txt
COPY app.py siteinfo.py database.py admin_overview.py catalog.py profiles.py offline_catalog.py rehearsal.py rooms.py worker.py ./
COPY bridge ./bridge
COPY casting ./casting
COPY sdk ./sdk
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY renderer ./renderer
COPY static ./static
COPY templates ./templates
COPY offline_host ./offline_host
COPY deploy/backup.py ./deploy/
COPY standalone/snapshot.py standalone/launch.py standalone/manage.py standalone/doctor.py ./standalone/
COPY standalone/setup ./standalone/setup
RUN chmod -R a+rX /app && chown -R 10001:10001 /app && mkdir -p /data /work && chown 10001:10001 /data /work
USER 10001:10001
RUN python -B -c "import app, worker"
CMD ["python", "-m", "standalone.launch", "web"]
