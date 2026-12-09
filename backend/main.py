import ast
import json
import operator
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
                        if isinstance(step, dict) and step.get("type") not in {"Tool", "Agent"}:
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


def annotation_schema(annotation):
    if isinstance(annotation, ast.Name):
        return {
            "str": {"type": "string"},
            "int": {"type": "integer"},
            "float": {"type": "number"},
            "bool": {"type": "boolean"},
            "dict": {"type": "object"},
            "list": {"type": "array", "items": {"type": "string"}},
            "tuple": {"type": "array", "items": {"type": "string"}},
        }.get(annotation.id, {"type": "string"})
    if isinstance(annotation, ast.Subscript) and isinstance(annotation.value, ast.Name):
        if annotation.value.id in {"list", "List", "tuple", "Tuple"}:
            return {"type": "array", "items": annotation_schema(annotation.slice)}
        if annotation.value.id in {"dict", "Dict"}:
            return {"type": "object"}
    return {"type": "string"}


def python_tool_declarations(steps):
    declarations = []
    step_by_tool_name = {}
    for index, step in enumerate(steps, start=1):
        if step.get("type") != "Tool" or step.get("language", "Python") != "Python":
            continue
        function_name = step.get("functionName", "")
        if not function_name.isidentifier():
            continue
        try:
            tree = ast.parse(step.get("code", ""))
        except SyntaxError:
            continue
        function = next(
            (node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == function_name),
            None,
        )
        if function is None:
            continue

        parameters = {}
        required = []
        args = function.args.args
        default_start = len(args) - len(function.args.defaults)
        argument_names = {argument.arg for argument in args}
        enum_values = {}
        numeric_arguments = set()
        description = (step.get("description") or step.get("title") or function_name).lower()
        describes_numbers = "number" in description or "numeric" in description
        for node in ast.walk(function):
            if isinstance(node, ast.BinOp) and describes_numbers:
                for operand in (node.left, node.right):
                    if isinstance(operand, ast.Name) and operand.id in argument_names:
                        numeric_arguments.add(operand.id)
            if not isinstance(node, ast.Compare):
                continue
            left = node.left
            for operator, right in zip(node.ops, node.comparators):
                if isinstance(operator, (ast.Eq, ast.In)) and isinstance(left, ast.Name):
                    values = [right.value] if isinstance(right, ast.Constant) and isinstance(right.value, str) else []
                    if isinstance(right, (ast.Tuple, ast.List, ast.Set)):
                        values = [item.value for item in right.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
                    if values:
                        enum_values.setdefault(left.id, []).extend(values)
                left = right
        for arg_index, argument in enumerate(args):
            if argument.arg in {"self", "cls"}:
                continue
            schema = annotation_schema(argument.annotation) if argument.annotation else {"type": "string"}
            if argument.arg in numeric_arguments:
                schema = {"type": "number"}
            if argument.arg in enum_values:
                schema["enum"] = list(dict.fromkeys(enum_values[argument.arg]))
            parameters[argument.arg] = schema
            if arg_index < default_start:
                required.append(argument.arg)

        tool_name = function_name
        if tool_name == "create_new_tool" or tool_name in step_by_tool_name:
            tool_name = f"{function_name}_{index}"
        declarations.append({
            "type": "function",
            "name": tool_name,
            "description": (step.get("description") or step.get("title") or function_name)[:500],
            "parameters": {"type": "object", "properties": parameters, "required": required},
        })
        step_by_tool_name[tool_name] = step
    return declarations, step_by_tool_name


def safe_tool_import(name, globals=None, locals=None, fromlist=(), level=0):
    safe_modules = {"ast": ast, "operator": operator}
    if level != 0 or name not in safe_modules:
        raise ImportError(f"Import of '{name}' is not allowed in tool sandbox")
    return safe_modules[name]


def tool_builtins():
    return {
        "len": len, "range": range, "sum": sum, "str": str, "int": int,
        "float": float, "bool": bool, "dict": dict, "list": list,
        "tuple": tuple, "isinstance": isinstance, "ValueError": ValueError,
        "type": type, "TypeError": TypeError, "Exception": Exception,
        "enumerate": enumerate, "zip": zip, "abs": abs, "round": round,
        "min": min, "max": max, "__import__": safe_tool_import,
    }


def execute_python_tool(step, arguments):
    namespace = {"__builtins__": tool_builtins()}
    exec(step.get("code", ""), namespace)
    function = namespace.get(step.get("functionName", ""))
    if not callable(function):
        raise ValueError(f"Tool function {step.get('functionName', '')} was not defined")
    return function(**arguments)


def interaction_output_text(interaction):
    output_text = interaction.get("output_text")
    if isinstance(output_text, str) and output_text:
        return output_text
    return "".join(
        part["text"]
        for step in interaction.get("steps", [])
        if step.get("type") == "model_output"
        for part in step.get("content", [])
        if part.get("type") == "text" and part.get("text")
    )


def build_tool_proposal(arguments):
    if not isinstance(arguments, dict):
        raise HTTPException(status_code=502, detail="Gemini returned an invalid new-tool proposal")
    function_name = str(arguments.get("functionName", "")).strip()
    code = str(arguments.get("code", "")).strip()
    if not function_name.isidentifier() or not code:
        raise HTTPException(status_code=502, detail="Gemini returned an invalid new-tool proposal")
    try:
        tree = ast.parse(code)
    except SyntaxError as error:
        raise HTTPException(status_code=502, detail="Gemini proposed invalid Python code") from error
    if not any(isinstance(node, ast.FunctionDef) and node.name == function_name for node in tree.body):
        raise HTTPException(status_code=502, detail="Proposed code does not define its function name")
    return {
        "id": str(uuid4()),
        "type": "Tool",
        "title": str(arguments.get("title") or function_name).strip(),
        "functionName": function_name,
        "language": "Python",
        "description": str(arguments.get("description", "")).strip(),
        "code": code,
    }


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


@app.post("/api/flows/{flow_id}/agent-runs", status_code=201)
def run_agent(flow_id: str, payload: RunCreate):
    flows = read_json(FLOW_FILE, [])
    flow = next((item for item in flows if item["id"] == flow_id), None)
    if flow is None:
        raise HTTPException(status_code=404, detail="Flow not found")

    steps = flow.get("steps", [])
    agent = next((step for step in steps if step.get("type") == "Agent"), None)
    if agent is None:
        raise HTTPException(status_code=400, detail="This flow does not have an Agent step")

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="AI routing is not configured. Set GEMINI_API_KEY in the project-root .env file.")

    tool_declarations, tool_steps = python_tool_declarations(steps)
    tool_declarations.append({
        "type": "function",
        "name": "create_new_tool",
        "description": "Propose a Python tool for user review when agent instructions ask you to propose or try creating one for a request no existing tool handles, even if you can answer from general knowledge. The proposal is not saved to the flow or executed until the user approves it.",
        "parameters": {
            "type": "object",
            "properties": {
                "functionName": {"type": "string", "description": "Valid Python function name"},
                "title": {"type": "string", "description": "Short display name"},
                "description": {"type": "string", "description": "What the new tool does"},
                "code": {"type": "string", "description": "Complete Python code defining the named function"},
            },
            "required": ["functionName", "title", "description", "code"],
        },
    })

    request_body = {
        "model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        "store": False,
        "system_instruction": (
            "You are an instruction-following agent. The instructions below define your task and take priority over generic tool-routing preferences. "
            "Follow them for the user's request. Choose tools only when their descriptions match the requested task; treat unrelated tools as unavailable. "
            "Use the available functions when needed, and you may call multiple tools in sequence. "
            "If the agent instructions ask you to propose or try creating a tool when no available tool matches, call create_new_tool before answering, even if you can answer from general knowledge. "
            "Otherwise, call create_new_tool only when the task requires a capability no available tool provides. Tool proposals are for user review: they are not added to the flow or executed unless the user approves them. Never claim an action or tool execution that did not happen.\n\n"
            "Agent instructions:\n"
            + (agent.get("prompt") or "Complete the user's request accurately.").strip()
        ),
        "input": payload.input,
        "tools": tool_declarations,
    }
    def send_interaction(body):
        request = Request(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
                "Api-Revision": "2026-05-20",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            try:
                provider_error = json.loads(error.read().decode("utf-8")).get("error", {}).get("message")
            except (json.JSONDecodeError, AttributeError):
                provider_error = None
            raise HTTPException(status_code=502, detail=provider_error or "Gemini rejected the agent request") from error
        except (URLError, TimeoutError) as error:
            raise HTTPException(status_code=502, detail="Could not reach Gemini") from error
        except json.JSONDecodeError as error:
            raise HTTPException(status_code=502, detail="Gemini returned an invalid response") from error

    interaction = send_interaction(request_body)
    history = [{"type": "user_input", "content": [{"type": "text", "text": payload.input}]}]
    tool_results = []
    recovery_used = False
    proposal = None
    final_text = ""
    max_tool_calls = 5
    tool_calls_made = 0

    while True:
        model_steps = interaction.get("steps", [])
        history.extend(model_steps)
        function_call = next((step for step in model_steps if step.get("type") == "function_call"), None)
        if function_call is None:
            final_text = interaction_output_text(interaction)
            break

        tool_name = function_call.get("name", "")
        arguments = function_call.get("arguments") or {}
        if tool_calls_made >= max_tool_calls:
            final_text = f"Stopped after reaching the limit of {max_tool_calls} tool calls."
            break
        tool_calls_made += 1

        if tool_name == "create_new_tool":
            proposal = build_tool_proposal(arguments)
            if not function_call.get("id"):
                raise HTTPException(status_code=502, detail="Gemini returned a tool-creation call without an ID")
            request_body["tools"] = [tool for tool in tool_declarations if tool["name"] != "create_new_tool"]
            history.append({
                "type": "function_result",
                "name": "create_new_tool",
                "call_id": function_call["id"],
                "result": [{
                    "type": "text",
                    "text": (
                        f"Tool {proposal['title']} has been proposed for user review. It has not been added to the flow or executed. "
                        "Continue answering the user's original request using only existing tools when appropriate. Do not propose another tool in this run."
                    ),
                }],
            })
            interaction = send_interaction({**request_body, "input": history})
            continue

        selected_tool = tool_steps.get(tool_name)
        if selected_tool is None:
            raise HTTPException(status_code=502, detail="Gemini selected an unknown tool")

        try:
            if not isinstance(arguments, dict):
                raise ValueError("Tool arguments must be an object")
            result = execute_python_tool(selected_tool, arguments)
            safe_result = json.loads(json.dumps(result, default=str))
            tool_results.append({"function": selected_tool["functionName"], "title": selected_tool["title"], "value": safe_result})
            function_result = {
                "type": "function_result",
                "name": tool_name,
                "call_id": function_call.get("id", ""),
                "result": [{"type": "text", "text": json.dumps(safe_result)}],
            }
        except Exception as error:
            if recovery_used or not function_call.get("id"):
                raise HTTPException(status_code=400, detail=f"Python tool error after one agent retry: {error}") from error
            recovery_used = True
            function_result = {
                "type": "function_result",
                "name": tool_name,
                "call_id": function_call["id"],
                "result": [{
                    "type": "text",
                    "text": json.dumps({
                        "error": str(error),
                        "instruction": "Correct the arguments or choose another available tool. You may only make one recovery call.",
                    }),
                }],
            }

        history.append(function_result)
        interaction = send_interaction({**request_body, "input": history})

    if proposal:
        output = {
            "output": final_text or f"Proposed {proposal['title']} for review. The tool has not been added to the flow.",
            "toolProposal": proposal,
        }
    elif tool_results:
        output = {
            "output": final_text or tool_results[-1]["value"],
            "toolUsed": ", ".join(dict.fromkeys(item["title"] for item in tool_results)),
        }
    else:
        output = {"output": final_text}

    run = {
        "id": str(uuid4()),
        "flowId": flow_id,
        "flowName": flow["name"],
        "status": "Succeeded",
        "input": payload.input,
        "output": output,
        "durationMs": 1,
        "duration": "0.0s",
        "cost": "Usage varies",
        "time": "Just now",
        "createdAt": int(time()),
        "steps": [
            {"title": f"Tool: {item['title']}", "type": "Tool", "output": item["value"]}
            for item in tool_results
        ] + [{"title": "Agent", "type": "Agent", "output": output}],
    }
    runs = read_json(RUN_FILE, [])
    runs.append(run)
    write_json(RUN_FILE, runs)
    flow["runs"] = int(flow.get("runs", 0)) + 1
    flow["success"] = 100
    write_json(FLOW_FILE, flows)
    return run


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
                namespace = {"__builtins__": tool_builtins()}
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

            output = {"output": result, "function": function_name, "language": language, "code": code}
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
