"""Model profiles for the single-user desktop installation."""

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from ollama import Client, ResponseError
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

Provider = Literal["local", "codex", "claude", "cloud"]
DEFAULTS = {
    "local": (
        os.getenv("OLLAMA_URL") or "http://127.0.0.1:11434",
        os.getenv("MODEL", "qwen3.5:9b-q4_K_M"),
    ),
    "codex": ("https://api.openai.com/v1", ""),
    "claude": ("https://api.anthropic.com", "claude-sonnet-5-5"),
    "cloud": ("", ""),
}
FILE = Path(__file__).resolve().parents[1] / ".runtime" / "model-profiles.dpapi"
lock = threading.RLock()


class ModelError(Exception):
    """Only public, credential-free messages."""


class Profile(BaseModel):
    model_config = ConfigDict(frozen=True)
    provider: Provider
    url: str
    model: str
    key: SecretStr = SecretStr("")
    background: bool = False

    def public(self):
        return {
            "url": self.url,
            "model": self.model,
            "saved": bool(self.key.get_secret_value()),
            "background": self.background,
        }


LOCAL = Profile(provider="local", url=DEFAULTS["local"][0], model=DEFAULTS["local"][1])


def load():
    if os.name == "nt" and FILE.is_file():
        import win32crypt

        try:
            raw = win32crypt.CryptUnprotectData(FILE.read_bytes(), None, None, None, 1)[1]
            data = json.loads(raw)
            profiles = {k: Profile.model_validate(v) for k, v in data["profiles"].items()}
            return profiles, data["active"]
        except Exception as exc:
            raise ModelError(
                "Не удалось прочитать профили API для этой учётной записи Windows."
            ) from exc
    return {}, "local"


profiles, selected = load()
revision = uuid.uuid4().hex


def state():
    with lock:
        return {
            "active": selected,
            "revision": revision,
            "persistent": os.name == "nt",
            "profiles": {
                k: profiles[k].public()
                if k in profiles
                else {"url": url, "model": model, "saved": False, "background": False}
                for k, (url, model) in DEFAULTS.items()
            },
        }


def active(expected=None, background=False):
    with lock:
        if expected is not None and expected != revision:
            raise ModelError("Настройки модели изменились. Обновите страницу.")
        profile = profiles.get(selected, LOCAL)
        return LOCAL if background and not profile.background else profile


def normalize(provider, value):
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ModelError("Проверьте адрес API и номер порта.") from None
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if (
        not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or port == 0
        or "\\" in value
        or any(c.isspace() for c in value)
        or (parts.scheme != "https" and not (local and parts.scheme == "http"))
    ):
        raise ModelError(
            "Укажите HTTPS-адрес API без логина, ключа и параметров. HTTP разрешён только на этом компьютере."
        )
    path = parts.path.rstrip("/")
    suffix = {
        "codex": "/responses",
        "cloud": "/chat/completions",
        "claude": "/messages",
    }[provider]
    if path.endswith(("/responses", "/chat/completions", "/messages")) and not path.endswith(
        suffix
    ):
        raise ModelError("Тип API не соответствует адресу. Проверьте выбранного провайдера.")
    path = path.removesuffix(suffix)
    if provider == "claude":
        path = path.removesuffix("/v1")
    elif not path:
        path = "/v1"
    return f"{parts.scheme}://{parts.netloc}{path}"


def candidate(provider, url, model, key, background):
    if provider == "local":
        return LOCAL
    url = normalize(provider, url.strip())
    model = model.strip()
    if not model or len(model) > 180 or any(c.isspace() for c in model):
        raise ModelError("Укажите идентификатор модели из кабинета провайдера.")
    key = key.strip()
    if not key:
        saved = profiles.get(provider)
        if not saved or saved.url != url:
            raise ModelError(
                "Введите ключ API для этого адреса. Сохранённый ключ привязан к прежнему адресу."
            )
        key = saved.key.get_secret_value()
    if not 1 <= len(key) <= 4096 or not key.isascii() or not key.isprintable() or " " in key:
        raise ModelError("Проверьте ключ API.")
    return Profile(provider=provider, url=url, model=model, key=key, background=background)


def save(profile, expected, remove=False):
    global profiles, selected, revision
    with lock:
        active(expected)
        updated = profiles.copy()
        name = profile.provider
        if remove:
            updated.pop(name, None)
            name = "local" if selected == name else selected
        elif name != "local":
            updated[name] = profile
        if os.name == "nt":
            import pywintypes
            import win32crypt

            data = {
                k: dict(v.public(), provider=k, key=v.key.get_secret_value())
                for k, v in updated.items()
            }
            raw = json.dumps({"active": name, "profiles": data}).encode()
            try:
                encrypted = win32crypt.CryptProtectData(
                    raw, "Career Assistant", None, None, None, 1
                )
                FILE.parent.mkdir(exist_ok=True)
                temp = FILE.with_suffix(".tmp")
                temp.write_bytes(encrypted)
                temp.replace(FILE)
            except (OSError, pywintypes.error):
                raise ModelError("Windows не удалось сохранить настройки API.") from None
        profiles, selected, revision = updated, name, uuid.uuid4().hex
        return state()


@contextmanager
def remote(profile, timeout=150):
    """Don't forward a custom API's credentials to redirect targets."""
    if profile.provider == "claude":
        from anthropic import DefaultHttpxClient
    else:
        from openai import DefaultHttpxClient
    with DefaultHttpxClient(follow_redirects=False, timeout=timeout, trust_env=False) as http:
        options = {
            "model": profile.model,
            "api_key": profile.key.get_secret_value(),
            "base_url": profile.url,
            "http_client": http,
            "timeout": timeout,
            "max_retries": 0,
        }
        try:
            if profile.provider == "claude":
                from langchain_anthropic import ChatAnthropic

                llm = ChatAnthropic(**options, max_tokens=4096)
            else:
                from langchain_openai import ChatOpenAI

                responses = profile.provider == "codex"
                if responses:
                    options.update(
                        store=False,
                        include=["reasoning.encrypted_content"],
                        max_tokens=4096,
                    )
                llm = ChatOpenAI(**options, use_responses_api=responses)
            yield llm
        except ModelError:
            raise
        except ValidationError:
            raise ModelError(
                "Модель вернула данные в неверном формате. Повторите запрос или выберите другую модель."
            ) from None
        except Exception as exc:  # noqa: BLE001 - SDK errors can include credentials
            code = getattr(exc, "status_code", None)
            message = {
                401: "Ключ API отклонён.",
                403: "Нет доступа к API или модели.",
                404: "Адрес API или модель не найдены.",
                429: "Превышен лимит запросов или исчерпана квота API.",
                400: "Проверьте модель, формат API и поддержку вызова инструментов.",
                402: "Проверьте баланс у провайдера.",
            }.get(
                code,
                "Проверьте адрес, доступность API и поддержку инструментов моделью.",
            )
            raise ModelError(
                (f"HTTP {code}. " if isinstance(code, int) else "") + message
            ) from None


def for_task(task, profile=None):
    from app.engines import choice

    selected_profile = profile or LOCAL
    if selected_profile.provider != "local":
        return selected_profile
    return selected_profile.model_copy(update={"model": choice(task) or selected_profile.model})


def structured(profile, schema, messages, *, fast=False, timeout=180):
    from app.engines import slot, structured_extra
    from app.tracing import log_step

    if profile.provider == "local":
        if profile.model in ("lab-0.8b", "colibri-35b"):
            return structured_extra(profile.model, schema, messages)
        with slot("background" if schema.__name__ == "Batch" else "manual"):
            return local_result(profile, schema, messages, fast, timeout)
    started = time.monotonic()
    with remote(profile, timeout) as llm:
        options = {"strict": True} if profile.provider == "codex" else {}
        response = llm.with_structured_output(
            schema, method="function_calling", include_raw=True, **options
        ).invoke(messages)
        if schema is not Ping:
            log_step(
                "structured",
                1,
                profile.model,
                response["raw"].usage_metadata or {},
                [schema.__name__],
                int((time.monotonic() - started) * 1000),
            )
        result = response["parsed"]
        if not isinstance(result, schema):
            raise ModelError("Модель не вернула нужные поля. Проверьте поддержку инструментов.")
        return result


def local_result(profile, schema, messages, fast, timeout):
    if profile.provider == "local":
        from app.tracing import log_step

        started = time.monotonic()
        result = Client(host=profile.url, timeout=timeout).chat(
            model=os.getenv("FAST_MODEL", profile.model) if fast else profile.model,
            think=False,
            format=schema.model_json_schema(),
            options={
                "temperature": 0,
                "num_ctx": 8192,
                "num_predict": 3200
                if schema.__name__ == "DraftOutput"
                else (1500 if fast else 1200),
            },
            messages=messages,
        )
        log_step(
            "ollama",
            1,
            profile.model,
            {
                "input_tokens": result.prompt_eval_count or 0,
                "output_tokens": result.eval_count or 0,
            },
            [schema.__name__],
            int((time.monotonic() - started) * 1000),
        )
        return schema.model_validate_json(result.message.content or "")


class Ping(BaseModel):
    ok: bool


def test(profile):
    if profile.provider == "local":
        try:
            Client(host=profile.url, timeout=12).show(profile.model)
        except (ConnectionError, ResponseError, httpx.HTTPError):
            raise ModelError("Проверьте Ollama и установленную локальную модель.") from None
    elif not structured(
        profile,
        Ping,
        [{"role": "user", "content": "Call Ping with ok=true."}],
        timeout=45,
    ).ok:
        raise ModelError("Не получено подтверждение от модели.")
