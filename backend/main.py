import json
import os
from pathlib import Path
from time import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv
from pydantic import BaseModel

app = FastAPI(title="Local Agent Dashboard")
FLOW_FILE = Path(__file__).with_name("flows.json")
RUN_FILE = Path(__file__).with_name("runs.json")
load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if path == FLOW_FILE and isinstance(value, list):
            changed = False
            for flow in value:
                if not isinstance(flow, dict):
                    continue
                if "id" not in flow:
                    flow["id"] = str(uuid4())
                    changed = True
                if "model" not in flow:
                    flow["model"] = "Local deterministic"
                    changed = True
                if "steps" not in flow:
                    flow["steps"] = [{"id": str(uuid4()), "type": "Tool", "title": "My custom tool", "functionName": "my_function", "language": "Python", "description": "Describe what this tool does", "code": "def my_function(name):\n    return f\"Hello, {name}!\""}]
                    changed = True
                elif "steps" in flow and isinstance(flow["steps"], list):
                    for step in flow["steps"]:
                        if isinstance(step, dict) and step.get("type") != "Tool":
                            step["type"] = "Tool"
                            step.setdefault("title", "My custom tool")
                            step.setdefault("functionName", "my_function")
                            step.setdefault("language", "Python")
                            step.setdefault("description", "Describe what this tool does")
                            step.setdefault("code", "def my_function(name):\n    return f\"Hello, {name}!\"")
                            changed = True
            if changed:
                write_json(path, value)
        return value
    except json.JSONDecodeError:
        return default


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def parse_tool_input_value(value: str):
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        try:
            return int(value.strip(), 10)
        except ValueError:
            return value


class FlowCreate(BaseModel):
    name: str


class FlowUpdate(BaseModel):
    name: str
    model: str = "Local deterministic"
    steps: list[dict]


class RunCreate(BaseModel):
    input: str = ""
    model: str = "Local deterministic"
    firstNumber: float = 0
    secondNumber: float = 0
    operation: str = "+"


class ToolGenerationRequest(BaseModel):
    prompt: str
    language: str = "Python"


app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/dashboard")
def dashboard():
    flows = read_json(FLOW_FILE, [])
    runs = read_json(RUN_FILE, [])
    succeeded = sum(run["status"] == "Succeeded" for run in runs)
    durations = [run["durationMs"] for run in runs]
    return {
        "metrics": {
            "totalRuns": len(runs),
            "successRate": round((succeeded / len(runs) * 100), 1) if runs else 0,
            "averageDuration": round((sum(durations) / len(durations) / 1000), 1) if durations else 0,
            "estimatedCost": 0,
        },
        "chart": [],
        "flows": flows,
        "runs": sorted(runs, key=lambda run: run["createdAt"], reverse=True)[:8],
    }


@app.get("/api/flows")
def list_flows():
    return read_json(FLOW_FILE, [])


@app.post("/api/tools/generate")
def generate_tool(payload: ToolGenerationRequest):
    prompt = payload.prompt.strip()
    if len(prompt) < 8:
        raise HTTPException(status_code=400, detail="Describe the tool in at least 8 characters")
    if len(prompt) > 4000:
        raise HTTPException(status_code=400, detail="Prompt must be 4000 characters or fewer")

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="AI generation is not configured. Set GEMINI_API_KEY in the project-root .env file, then restart the backend.",
        )

    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    request_body = {
        "model": model,
        "system_instruction": (
            "Create one useful, self-contained tool function in the requested language. "
            "The response must match the provided JSON schema. The code must define the named function, "
            "accept ordinary JSON-compatible arguments, and return a JSON-compatible result."
        ),
        "input": f"Language: {payload.language}\nTool requirements: {prompt}",
        "response_format": {
            "type": "text",
            "mime_type": "application/json",
            "schema": {
                "type": "object",
                "properties": {
                    "functionName": {"type": "string"},
                    "description": {"type": "string"},
                    "code": {"type": "string"},
                },
                "required": ["functionName", "description", "code"],
            },
        },
    }
    request = Request(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        data=json.dumps(request_body).encode("utf-8"),
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "Api-Revision": "2026-05-20",
        },
        method="POST",
    )

    try:
        with urlopen(request, timeout=60) as response:
            completion = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        try:
            provider_error = json.loads(error.read().decode("utf-8")).get("error", {}).get("message")
        except (json.JSONDecodeError, AttributeError):
            provider_error = None
        detail = provider_error or "Gemini rejected the generation request"
        raise HTTPException(status_code=502, detail=detail) from error
    except (URLError, TimeoutError) as error:
        raise HTTPException(status_code=502, detail="Could not reach Gemini") from error
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as error:
        raise HTTPException(status_code=502, detail="Gemini returned an invalid response") from error

    try:
        generated_text = completion.get("output_text")
        if not generated_text:
            output_steps = [step for step in completion["steps"] if step.get("type") == "model_output"]
            text_parts = [
                item["text"]
                for step in output_steps
                for item in step.get("content", [])
                if item.get("type") == "text" and item.get("text")
            ]
            generated_text = "".join(text_parts)
        generated = json.loads(generated_text)
        tool = {
            "functionName": str(generated["functionName"]).strip(),
            "description": str(generated["description"]).strip(),
            "code": str(generated["code"]).strip(),
        }
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as error:
        raise HTTPException(status_code=502, detail="Gemini returned incomplete tool code") from error
    if not all(tool.values()):
        raise HTTPException(status_code=502, detail="Gemini returned incomplete tool code")
    return tool


@app.post("/api/flows", status_code=201)
def create_flow(payload: FlowCreate):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Flow name is required")

    flows = read_json(FLOW_FILE, [])
    if any(flow["name"].lower() == name.lower() for flow in flows):
        raise HTTPException(status_code=409, detail="A flow with this name already exists")

    flow = {
        "id": str(uuid4()),
        "name": name,
        "model": "Local deterministic",
        "steps": [{"id": str(uuid4()), "type": "Tool", "title": "My custom tool", "functionName": "my_function", "language": "Python", "description": "Describe what this tool does", "code": "def my_function(name):\n    return f\"Hello, {name}!\""}],
        "runs": 0,
        "success": 0,
        "tone": "violet",
    }
    flows.append(flow)
    write_json(FLOW_FILE, flows)
    return flow


@app.get("/api/flows/{flow_id}")
def get_flow(flow_id: str):
    for flow in read_json(FLOW_FILE, []):
        if flow["id"] == flow_id:
            return flow
    raise HTTPException(status_code=404, detail="Flow not found")


@app.put("/api/flows/{flow_id}")
def update_flow(flow_id: str, payload: FlowUpdate):
    flows = read_json(FLOW_FILE, [])
    for flow in flows:
        if flow["id"] == flow_id:
            flow["name"] = payload.name.strip() or flow["name"]
            flow["model"] = payload.model
            flow["steps"] = payload.steps
            write_json(FLOW_FILE, flows)
            return flow
    raise HTTPException(status_code=404, detail="Flow not found")


@app.get("/api/runs")
def list_runs():
    return sorted(read_json(RUN_FILE, []), key=lambda run: run["createdAt"], reverse=True)


@app.post("/api/flows/{flow_id}/runs", status_code=201)
def run_flow(flow_id: str, payload: RunCreate):
    flows = read_json(FLOW_FILE, [])
    flow = next((item for item in flows if item["id"] == flow_id), None)
    if flow is None:
        raise HTTPException(status_code=404, detail="Flow not found")

    started = time()
    steps = flow.get("steps", [])
    outputs = []
    current = payload.input
    for step in steps:
        step_type = step.get("type", "Prompt")
        if step_type == "Condition":
            output = "condition matched" if current else "default branch"
        elif step_type == "Output":
            output = current
        elif step_type == "Tool":
            code = step.get("code", "")
            function_name = step.get("functionName", "")
            language = step.get("language", "Python")
            raw_input = payload.input.strip()
            if raw_input.count("=") == 1:
                argument_name, argument_value = raw_input.split("=", 1)
                argument_name = argument_name.strip()
                if argument_name.isidentifier():
                    test_payload = {argument_name: parse_tool_input_value(argument_value.strip())}
                else:
                    test_payload = parse_tool_input_value(payload.input)
            else:
                test_payload = parse_tool_input_value(payload.input)

            if language == "Python":
                namespace = {"__builtins__": {"len": len, "range": range, "sum": sum, "str": str, "int": int, "float": float, "bool": bool, "dict": dict, "list": list, "tuple": tuple, "isinstance": isinstance, "ValueError": ValueError, "enumerate": enumerate, "zip": zip, "abs": abs, "round": round, "min": min, "max": max}}
                try:
                    exec(code, namespace)
                    function = namespace.get(function_name)
                    if callable(function):
                        if isinstance(test_payload, dict):
                            result = function(**test_payload)
                        elif isinstance(test_payload, list):
                            result = function(*test_payload)
                        else:
                            result = function(test_payload)
                    else:
                        result = namespace.get("result", test_payload)
                except Exception as error:
                    raise HTTPException(status_code=400, detail=f"Python tool error: {error}")
            else:
                raise HTTPException(status_code=400, detail="JavaScript tools are not enabled in the local backend")

            output = {"value": result, "function": function_name, "language": language, "code": code}
        else:
            instruction = step.get("prompt", "")
            output = f"{instruction}: {current}" if instruction else current
        outputs.append({"title": step.get("title", step_type), "type": step_type, "output": output})
        current = output

    duration_ms = max(1, int((time() - started) * 1000) + 120)
    run = {
        "id": str(uuid4()),
        "flowId": flow_id,
        "flowName": flow["name"],
        "status": "Succeeded",
        "input": payload.input,
        "output": current,
        "durationMs": duration_ms,
        "duration": f"{duration_ms / 1000:.1f}s",
        "cost": "$0.000",
        "time": "Just now",
        "createdAt": int(time()),
        "steps": outputs,
    }
    runs = read_json(RUN_FILE, [])
    runs.append(run)
    write_json(RUN_FILE, runs)

    flow["runs"] = int(flow.get("runs", 0)) + 1
    flow["success"] = 100
    write_json(FLOW_FILE, flows)
    return run


# Migrate older persisted flows that do not yet have IDs so editing and running works for existing data.
flows = read_json(FLOW_FILE, [])
for flow in flows:
    if "id" not in flow:
        flow["id"] = str(uuid4())
write_json(FLOW_FILE, flows)
