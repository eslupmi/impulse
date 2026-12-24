FROM python:3.12.16-slim
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py ./
COPY app app
COPY community community
COPY messenger_api messenger_api
COPY templates templates
COPY static static

EXPOSE 5000

ENV DATA_PATH=/data
ENV CONFIG_PATH=/config

VOLUME /data
VOLUME /config

CMD ["python", "-m", "main"]
