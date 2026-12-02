FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py .
# .env y credentials.json se montan o se pasan como variables/secrets al desplegar
CMD ["python", "bot.py"]
