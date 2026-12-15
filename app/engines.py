"""Local inference scheduling and optional single-task runtimes."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from ollama import Client

from app import model_api
from app.store import conn

LAB = Path(os.getenv("CAREER_LAB") or ".runtime/lab")
SMALL = Path(os.getenv("CAREER_SMALL_PYTHON") or LAB / "Scripts/python.exe")
BASE = LAB / "models/base"
COLIBRI = Path(os.getenv("CAREER_COLIBRI") or ".runtime/colibri")
LARGE = Path(os.getenv("CAREER_LARGE") or ".runtime/models/qwen36-35b")
condition = threading.Condition()
waiting = []
running = None


@contextmanager
def slot(task):
    global running
    entry = ({"chat": 0, "manual": 1}.get(task, 2), time.monotonic_ns(), task)
    with condition:
        waiting.append(entry)
        condition.wait_for(lambda: running is None and entry == min(waiting))
        waiting.remove(entry)
        running = task
    try:
        yield
    finally:
        with condition:
            running = None
            condition.notify_all()


def equipment():
    models = []
    gpu = ""
    try:
        models = [
            m.model
            for m in Client(host=model_api.LOCAL.url, timeout=4).list().models
            if not m.model.startswith("bge-") and "cloud" not in m.model
        ]
    except (httpx.HTTPError, ConnectionError):
        pass
    try:
        gpu = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total",
                "--format=csv,noheader",
            ],
            timeout=4,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "models": models,
        "gpu": gpu,
        "running": running,
        "queue": len(waiting),
        "large": (COLIBRI / "openai_server.py").is_file() and (LARGE / "config.json").exists(),
        "small": SMALL.exists() and (BASE / "config.json").exists(),
    }


def choice(task):
    return (
        conn.execute("SELECT routing FROM personal WHERE id=1").fetchone()["routing"].get(task, "")
    )


def small(prompt):
    with slot("manual"):
        result = subprocess.run(
            [SMALL, "-B", Path(__file__).with_name("small.py"), BASE],
            input=prompt,
            text=True,
            encoding="utf8",
            capture_output=True,
            timeout=110,
            env={**os.environ, "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1"},
            check=True,
        )
    return result.stdout.strip()


def colibri(prompt):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/v1"
    token = os.urandom(24).hex()
    with (
        slot("manual"),
        httpx.Client(
            base_url=url,
            headers={"Authorization": "Bearer " + token},
            trust_env=False,
            timeout=480,
        ) as client,
    ):
        proc = subprocess.Popen(
            [
                sys.executable,
                "openai_server.py",
                "--model",
                str(LARGE),
                "--port",
                str(port),
                "--model-id",
                "career-35b",
                "--cap",
                "16",
            ],
            cwd=COLIBRI,
            env={**os.environ, "COLI_API_KEY": token},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            for _ in range(90):
                if proc.poll() is not None:
                    raise model_api.ModelError("Colibri остановлен.")
                try:
                    if client.get("/models", timeout=1).is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise model_api.ModelError("Colibri не запустился.")
            response = client.post(
                "/chat/completions",
                json={
                    "model": "career-35b",
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 1800,
                    "temperature": 0,
                    "chat_template_kwargs": {"enable_thinking": False},
                },
            )
            return response.raise_for_status().json()["choices"][0]["message"]["content"]
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)


def structured_extra(name, schema, messages):
    prompt = (
        "\n".join(x["content"] for x in messages)
        + "\nReturn JSON only following this schema:\n"
        + json.dumps(schema.model_json_schema())
    )
    if name == "lab-0.8b":
        prompt = (
            "Translate this job title for the target country and give a synonym in its language. "
            'Output one JSON object. Example: {"translation":"Softwareentwickler","synonym":"Programmierer"}\n'
            + messages[-1]["content"]
        )
    try:
        result = small(prompt) if name == "lab-0.8b" else colibri(prompt)
        return schema.model_validate_json(result[result.index("{") : result.rindex("}") + 1])
    except (
        ValueError,
        OSError,
        subprocess.SubprocessError,
        httpx.HTTPError,
        KeyError,
        TypeError,
    ) as exc:
        raise model_api.ModelError(
            "Специальная модель не вернула нужный формат. Смените её в настройках."
        ) from exc
