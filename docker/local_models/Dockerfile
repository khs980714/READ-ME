FROM python:3.13-slim

WORKDIR /app

# CPU 전용 PyTorch (모델 파일은 이미지에 넣지 않고 볼륨 /root/.cache/huggingface 에 저장)
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY .src/local_models/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY .src/local_models/ .

EXPOSE 8002

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8002", "--workers", "1"]
