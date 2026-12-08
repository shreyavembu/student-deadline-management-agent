# Student Deadline Management Agent

FastAPI backend, Streamlit frontend and a LangGraph agent using Google Gemini, with SQLite storage.

## 1. Installation

Requires **Python 3.11** (tested with 3.11.4 on macOS).

```bash
cd Student_Deadline_Management_Agent
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

On Windows use `py -3.11 -m venv .venv` and `.venv\Scripts\pip install -r requirements.txt`.

## 2. Configuration

```bash
cp .env.example .env
```

Open `.env` and set your own key after `GOOGLE_API_KEY=` (create one at
https://aistudio.google.com/app/apikey). All other values in `.env.example` are working defaults.

* Without a key, the app still runs: tasks, preferences, progress and the built-in scheduler work, but the
  chat and AI planning are disabled.
* The SQLite databases are created automatically in `data/` on first start, with demo tasks.
* If a Gemini model is unavailable or out of quota, the models in `GEMINI_FALLBACK_MODELS` are tried in turn.

## 3. Running the application

macOS / Linux:

```bash
./start.sh       # starts backend and frontend in the background and opens the browser
./stop.sh        # stops both
```

* App: http://localhost:8501
* API documentation: http://127.0.0.1:8000/docs
* Logs: `logs/backend.log`, `logs/frontend.log`
* Other ports: `BACKEND_PORT=8010 FRONTEND_PORT=8511 ./start.sh`

To run each server in the foreground instead, use two terminals: `./run_backend.sh`, then
`./run_frontend.sh`.

Windows (two terminals, from the project folder):

```bash
.venv\Scripts\python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
.venv\Scripts\python -m streamlit run frontend/app.py --server.port 8501
```

With Docker (one container runs both servers; this is also how the app is hosted online):

```bash
docker build -t deadline-agent .
docker run -p 8501:8501 -e GOOGLE_API_KEY=your-key deadline-agent
```

The key is passed as an environment variable and is never stored in the image. A hosted copy keeps its
data only while it runs: the database starts again from the demo tasks after a restart.

## 4. Testing

```bash
.venv/bin/python -m pytest -v
```

* All tests except one run offline, with a scripted model instead of Gemini and temporary databases, so
  they do not touch `data/`.
* `tests/test_live_gemini.py` calls the real Gemini API. It runs only when `GOOGLE_API_KEY` is set in `.env`
  and is skipped otherwise.

Optional live demo of the agent scenarios (needs a key). It uses its own database files
(`data/live_demo*.db`), not the app's data, and writes its transcript to `docs/live_demo_latest.md`:

```bash
.venv/bin/python -m scripts.live_gemini_demo
```

Optional: regenerate the agent graph diagram `docs/agent_graph.mmd`:

```bash
.venv/bin/python -m scripts.export_graph
```
