# Container for hosting the app on a single web service (e.g. Render).
# Runs the FastAPI backend internally on port 8000 and the Streamlit frontend on $PORT.
# Provide GOOGLE_API_KEY as an environment variable on the hosting service (never in the image).
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PORT=8501 BACKEND_URL=http://127.0.0.1:8000
EXPOSE 8501
CMD uvicorn backend.main:app --host 127.0.0.1 --port 8000 & \
    until python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')" 2>/dev/null; do sleep 1; done; \
    exec streamlit run frontend/app.py --server.port "$PORT" --server.address 0.0.0.0 --server.headless true
