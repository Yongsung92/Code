"""
LLM 호출 공통 모듈.

OpenAI 호환 Chat Completions API를 requests로 호출한다. 기본 접속지는 OpenRouter이며,
LLM_BASE_URL만 바꾸면 OpenAI 등 다른 호환 API도 사용할 수 있다.

환경변수:
  LLM_API_KEY / OPENROUTER_API_KEY / OPENAI_API_KEY (AGENT_*는 예전 이름으로 계속 인식)
  LLM_BASE_URL  (기본 https://openrouter.ai/api/v1)
  LLM_MODEL     (기본 openai/gpt-5-mini)
  LLM_TIMEOUT   (읽기 타임아웃 초, 기본 90)

API 키는 로그에 출력하지 않는다.
"""
import os
import time

import requests

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/gpt-5-mini"
DEFAULT_TIMEOUT = 90
API_KEY_ENV_NAMES = ("LLM_API_KEY", "AGENT_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY")


class LLMError(RuntimeError):
    """LLM 호출 또는 응답 형식 오류."""


def _key_format_error(key: str) -> str:
    if not key.isascii() or not key.isprintable() or any(ch.isspace() for ch in key):
        return "API 키에 비인쇄 문자나 공백/줄바꿈이 포함되어 있습니다."
    if not 20 <= len(key) <= 120:
        return f"API 키 길이가 비정상입니다({len(key)}자)."
    return ""


def api_key() -> str:
    for name in API_KEY_ENV_NAMES:
        value = (os.environ.get(name) or "").strip()
        if value:
            error = _key_format_error(value)
            if error:
                raise LLMError(
                    f"{error} 서버 credentials.json의 OPENROUTER_API_KEY를 다시 입력하세요."
                )
            return value
    try:
        import keyring
        value = (keyring.get_password("openrouter", "api_key") or "").strip()
    except Exception:
        value = ""
    if value:
        error = _key_format_error(value)
        if error:
            raise LLMError(f"{error} python save_credentials.py openrouter로 다시 저장하세요.")
        return value
    raise LLMError(
        "LLM API 키가 없습니다. 로컬에서는 `python save_credentials.py openrouter` 또는 "
        "OPENROUTER_API_KEY 환경변수를, 서버에서는 credentials.json의 OPENROUTER_API_KEY를 설정하세요."
    )


def _env(*names: str) -> str:
    """앞 이름부터 찾아 첫 번째로 설정된 환경변수 값을 돌려준다(AGENT_*는 예전 이름)."""
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def base_url() -> str:
    return (_env("LLM_BASE_URL", "AGENT_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def model_name() -> str:
    return (_env("LLM_MODEL", "AGENT_MODEL") or DEFAULT_MODEL).strip()


def _timeout() -> int:
    try:
        return max(10, int(_env("LLM_TIMEOUT", "AGENT_TIMEOUT") or DEFAULT_TIMEOUT))
    except ValueError:
        return DEFAULT_TIMEOUT


def _response_text(data: dict) -> str:
    choices = data.get("choices") or []
    if not choices:
        raise LLMError("LLM 응답에 choices가 없습니다.")
    message = (choices[0] or {}).get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        text = "".join(
            (part.get("text") or "") if isinstance(part, dict) else str(part)
            for part in content
        )
    else:
        text = content or ""
    return str(text).strip()


def _finish_reason(data: dict) -> str:
    choices = data.get("choices") or []
    return ((choices[0] or {}).get("finish_reason") or "") if choices else ""


def chat(messages: list[dict], *, max_tokens: int = 2000, temperature: float = 0.2,
         retries: int = 2, reasoning_effort: str = "") -> dict:
    """Chat Completions 호출. 성공 시 text/usage/model/finish_reason을 돌려준다."""
    key = api_key()
    model = model_name()
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    # GPT-5 계열은 reasoning effort를 낮춰 추론 토큰이 출력을 잡아먹지 않게 한다.
    if reasoning_effort and (model.startswith("openai/gpt-5") or model.startswith("openai/o")):
        payload["reasoning"] = {"effort": reasoning_effort}
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-Title": "dashboard-batch",
    }
    url = f"{base_url()}/chat/completions"
    attempts = max(1, retries)
    last_error = "LLM 호출 실패"
    for attempt in range(attempts):
        wait = 0
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=(15, _timeout()))
        except requests.RequestException as exc:
            last_error = f"LLM 연결 실패: {exc}"
        else:
            if resp.status_code in (401, 403):
                raise LLMError(
                    f"LLM 인증 실패({resp.status_code}). API 키와 모델 권한을 확인하세요."
                )
            # 일부 추론 모델은 temperature/reasoning 파라미터를 받지 않는다.
            body_lower = (resp.text or "").lower()
            if resp.status_code == 400 and "temperature" in payload and "temperature" in body_lower:
                payload.pop("temperature", None)
                last_error = "LLM 요청 오류(400): temperature 미지원"
                continue
            if resp.status_code == 400 and "reasoning" in payload and "reasoning" in body_lower:
                payload.pop("reasoning", None)
                last_error = "LLM 요청 오류(400): reasoning 미지원"
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                wait = min(30, 2 ** attempt * 2)
                retry_after = resp.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    wait = min(30, int(retry_after))
                last_error = f"LLM 일시 오류({resp.status_code})"
            elif resp.status_code >= 400:
                snippet = " ".join((resp.text or "").split())[:300]
                raise LLMError(f"LLM 요청 실패({resp.status_code}): {snippet}")
            else:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise LLMError(f"LLM 응답 JSON 파싱 실패({resp.status_code})") from exc
                text = _response_text(data)
                if not text:
                    raise LLMError("LLM 응답이 비어 있습니다.")
                return {
                    "text": text,
                    "usage": data.get("usage") or {},
                    "model": data.get("model") or payload["model"],
                    "finish_reason": _finish_reason(data),
                }
        if attempt < attempts - 1:
            time.sleep(wait or min(30, 2 ** attempt * 2))
    raise LLMError(last_error)
