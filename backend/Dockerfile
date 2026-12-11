FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8010

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ask.py synonyms.csv ./
COPY backend ./backend
COPY data ./data
COPY docs ./docs
COPY samples ./samples
COPY seed ./seed
COPY eval ./eval

EXPOSE 8010

CMD ["python", "app.py"]
