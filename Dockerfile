FROM python:3.12-slim
WORKDIR /app
COPY app.py standalone.py /app/
COPY static /app/static
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080
USER 1000:1000
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.getenv('PORT','8080')+'/',timeout=3).close()"
CMD ["python","app.py"]
