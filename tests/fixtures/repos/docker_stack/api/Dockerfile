FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y curl
COPY requirements.txt .
RUN pip install -r requirements.txt
RUN npm install -g pm2@5.4.2
CMD ["uvicorn", "main:app"]
