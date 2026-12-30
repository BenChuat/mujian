FROM python:3.13-alpine
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp WORK_DIR=/work
# Alpine's Impress+Math split alone lacks parts needed by the UNO startup.
RUN apk add --no-cache libreoffice fontconfig font-liberation font-noto-cjk libstdc++ && fc-cache -f
RUN apk add --no-cache libreoffice-math font-noto-math && fc-cache -f
RUN pip install --only-binary=:all: --no-cache-dir 'pypdfium2==5.16.1' 'reportlab==5.2.0' 'lxml==6.2.1' 'Pillow==13.0.0' \
 && python -B -c "import pypdfium2, reportlab.pdfgen.canvas, lxml.etree, PIL.Image"
WORKDIR /app
COPY --chmod=644 worker.py LICENSE NOTICE THIRD_PARTY_NOTICES.md ./
COPY --chmod=644 standalone/doctor.py ./standalone/
COPY --chmod=644 renderer/convert.py renderer/export.py renderer/wakeup.py renderer/usage.py ./renderer/
RUN chmod -R a+rX /app && chown -R 10001:10001 /app
USER 10001:10001
RUN python -B -c "import worker; import renderer.convert"
RUN SAL_USE_VCLPLUGIN=svp soffice -env:UserInstallation=file:///tmp/office-probe --headless --version
CMD ["python","/app/worker.py","convert"]
