# Local Agent Dashboard

A small isolated React and FastAPI app. Flows and runs are stored locally. AI tool generation uses the Gemini API when configured; the rest of the app does not require an API key.

## Quick start

After completing the one-time setup below:

```bash
npm run dev
```

This starts the frontend at <http://127.0.0.1:5173> and the API at <http://127.0.0.1:8000>.

## One-time backend setup

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cd ..
```

To enable **Generate using AI**, put the following in the project-root `.env` file and restart the backend:

```dotenv
GEMINI_API_KEY=your-key
GEMINI_MODEL=gemini-3.5-flash-lite
```

`GEMINI_MODEL` is optional and defaults to `gemini-3.5-flash-lite`. Generation uses Google's Interactions API. The key stays on the backend and is never sent to the browser. Prompts are sent to Google Gemini. Generated code is inserted into the selected tool for review; inspect it before running.

## Agent flows

Add an **Agent** node and Python **Tool** nodes to a flow. The Agent's instructions define the task. On **Run agent**, Gemini can use available Python tools in sequence and receives each tool's result before continuing. If the task needs a missing capability, it creates a Python tool, adds it to the flow, and can call it in the same run when needed to fulfill the instructions. The new code appears in the editor for review. Agent requests set `store` to `false` in the Interactions API.

## One-time frontend setup

```bash
cd frontend
npm install
cd ..
```

API endpoint: <http://127.0.0.1:8000/api/dashboard>
