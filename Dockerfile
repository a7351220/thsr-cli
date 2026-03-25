FROM python:3.12-slim

WORKDIR /app

# 安裝依賴
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 複製程式碼
COPY thsr.py .
COPY ocr/thsr_captcha.onnx ocr/

ENTRYPOINT ["python", "thsr.py"]
