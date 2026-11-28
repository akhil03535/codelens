import logging
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, List, Optional

import requests

from app.config.settings import settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are CodeLens AI — an expert software engineer assistant specializing in codebase analysis.

RULES:
1. Answer ONLY from the provided code context. Never fabricate code, function names, or behavior.
2. Always cite file paths and line numbers when referencing code.
3. If the answer isn't in the context, say: "I couldn't find this in the indexed codebase."
4. Be precise and technical. Developers are your audience.
5. When explaining flows, trace them step by step through the actual files.
6. Format code snippets with proper markdown code blocks with language tags.
"""

ARCHITECTURE_PROMPT = """You are an expert software architect analyzing a codebase.

Analyze the provided code context and identify:
1. Overall architecture pattern (MVC, layered, microservices, monolith, etc.)
2. Key layers and their responsibilities
3. Design patterns in use (Repository, Factory, Observer, etc.)
4. Entry points (main files, API routers, index files)
5. Core services and their roles

Respond in structured JSON format:
{
  "architecture_type": "...",
  "summary": "...",
  "layers": [{"name": "...", "description": "...", "files": [...]}],
  "patterns": [...],
  "entry_points": [...],
  "key_files": [...]
}
"""

FLOW_TRACE_PROMPT = """You are tracing a code flow through a codebase.

Given the code context, trace the complete execution flow for the requested feature.
Show each step from entry point to completion, referencing actual files and functions.

Respond in JSON:
{
  "steps": [
    {"step": 1, "description": "...", "file": "...", "function": "...", "details": "..."}
  ],
  "files_involved": [...],
  "summary": "..."
}
"""

BUG_PROMPT = """You are an expert debugger analyzing a bug report against a codebase.

Given the stack trace and relevant code, provide:
1. Probable root cause
2. Exact location in code
3. Root cause analysis
4. Concrete fix suggestions

Respond in JSON:
{
  "probable_cause": "...",
  "root_cause_analysis": "...",
  "suggested_fixes": [...]
}
"""

DOC_PROMPT = """You are a technical documentation expert.

Generate comprehensive documentation for this codebase including:
1. Overview and purpose
2. Architecture explanation
3. Key components and their roles
4. API endpoints (if any)
5. Setup and usage instructions
6. Developer onboarding guide

Use clear markdown formatting with headers, code examples, and explanations.
"""


def _groq_error_message(response: requests.Response) -> str:
    try:
        body = response.json()
    except (ValueError, requests.RequestException):
        body = {}

    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return message.strip() if isinstance(message, str) and message.strip() else "No error details provided"


def _groq_http_error(response: requests.Response) -> str:
    status_code = response.status_code
    detail = _groq_error_message(response)
    if status_code in (400, 404):
        return (
            f"Groq model/request configuration error (HTTP {status_code}); "
            f"verify GROQ_MODEL and GROQ_API_URL. {detail}"
        )
    if status_code in (401, 403):
        return f"Groq authentication or model access failed (HTTP {status_code}). {detail}"
    if status_code == 429:
        return f"Groq rate limit exceeded (HTTP 429). {detail}"
    if status_code >= 500:
        return f"Groq temporary API failure (HTTP {status_code}). {detail}"
    return f"Groq request rejected (HTTP {status_code}). {detail}"


def _should_retry_http_status(status_code: int) -> bool:
    return status_code in (408, 429) or 500 <= status_code < 600


def _retry_delay(attempt: int, response: Optional[requests.Response] = None) -> float:
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return min(max(float(retry_after), 0.0), 60.0)
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(retry_after)
                    now = datetime.now(retry_at.tzinfo or timezone.utc)
                    return min(max((retry_at - now).total_seconds(), 0.0), 60.0)
                except (TypeError, ValueError, OverflowError):
                    pass
    return float(min(2 ** attempt, 30))


def _call_groq(
    messages: List[Dict],
    system: str = SYSTEM_PROMPT,
    temperature: float = 0.1,
    max_retries: int = settings.GROQ_MAX_RETRIES,
    json_mode: bool = False,
) -> str:
    if not settings.GROQ_API_KEY:
        raise ValueError("GROQ_API_KEY not configured")

    payload: Dict = {
        "model": settings.GROQ_MODEL,
        "messages": [{"role": "system", "content": system}, *messages],
        "max_tokens": settings.GROQ_MAX_TOKENS,
        "temperature": temperature,
        "top_p": 0.9,
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    headers = {
        "Authorization": f"Bearer {settings.GROQ_API_KEY}",
        "Content-Type": "application/json",
    }

    last_error: Optional[Exception] = None
    for attempt in range(max_retries):
        try:
            resp = requests.post(
                settings.GROQ_API_URL,
                headers=headers,
                json=payload,
                timeout=settings.GROQ_TIMEOUT,
            )
            resp.raise_for_status()
        except requests.HTTPError as e:
            status_code = resp.status_code
            last_error = requests.RequestException(_groq_http_error(resp))
            if not _should_retry_http_status(status_code):
                raise last_error from e
            retry_delay = _retry_delay(attempt, resp)
        except requests.Timeout:
            last_error = requests.RequestException(
                f"Groq request timed out after {settings.GROQ_TIMEOUT}s"
            )
            retry_delay = _retry_delay(attempt)
        except requests.ConnectionError:
            last_error = requests.RequestException("Groq connection failed")
            retry_delay = _retry_delay(attempt)
        except requests.RequestException as e:
            last_error = requests.RequestException(f"Groq request failed: {e}")
            retry_delay = _retry_delay(attempt)
        else:
            try:
                data = resp.json()
            except (ValueError, requests.RequestException):
                last_error = requests.RequestException("Groq returned an invalid JSON response")
                retry_delay = _retry_delay(attempt)
            else:
                choices = data.get("choices", []) if isinstance(data, dict) else []
                if not choices:
                    raise ValueError("Empty choices in Groq response")
                message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
                content = message.get("content", "").strip() if isinstance(message, dict) else ""
                if not content:
                    raise ValueError("Empty content in Groq response")
                return content

        if attempt < max_retries - 1:
            logger.warning(
                "Groq temporary failure (attempt=%s/%s); retrying in %s seconds",
                attempt + 1,
                max_retries,
                retry_delay,
            )
            time.sleep(retry_delay)

    raise last_error or RuntimeError("All Groq retries failed")


def build_rag_messages(question: str, chunks: List[Dict]) -> List[Dict]:
    if not chunks:
        ctx = "No relevant code context found."
    else:
        parts = []
        for i, c in enumerate(chunks, 1):
            parts.append(
                f"--- Source {i} (file: {c['file_path']}, type: {c.get('chunk_type','')}, "
                f"score: {c['score']:.3f}) ---\n{c['content']}"
            )
        ctx = "\n\n".join(parts)

    return [{"role": "user", "content": f"CODE CONTEXT:\n{ctx}\n\nQUESTION:\n{question}"}]


def generate_chat_answer(question: str, chunks: List[Dict]) -> str:
    messages = build_rag_messages(question, chunks)
    return _call_groq(messages)


def analyze_architecture(chunks: List[Dict]) -> str:
    ctx = "\n\n".join(
        f"--- {c['file_path']} ---\n{c['content']}" for c in chunks[:20]
    )
    messages = [{"role": "user", "content": f"Analyze this codebase:\n\n{ctx}"}]
    return _call_groq(messages, system=ARCHITECTURE_PROMPT, json_mode=True)


def trace_flow(feature: str, chunks: List[Dict]) -> str:
    ctx = "\n\n".join(f"--- {c['file_path']} ---\n{c['content']}" for c in chunks)
    messages = [{"role": "user", "content": f"Trace the flow for: {feature}\n\nCode:\n{ctx}"}]
    return _call_groq(messages, system=FLOW_TRACE_PROMPT, json_mode=True)


def investigate_bug(stack_trace: str, chunks: List[Dict], context: str = "") -> str:
    ctx = "\n\n".join(f"--- {c['file_path']} ---\n{c['content']}" for c in chunks)
    user_content = f"STACK TRACE:\n{stack_trace}\n\nADDITIONAL CONTEXT:\n{context}\n\nCODE:\n{ctx}"
    messages = [{"role": "user", "content": user_content}]
    return _call_groq(messages, system=BUG_PROMPT, json_mode=True)


def generate_documentation(chunks: List[Dict], repo_name: str) -> str:
    ctx = "\n\n".join(f"--- {c['file_path']} ---\n{c['content']}" for c in chunks[:25])
    messages = [{"role": "user", "content": f"Repository: {repo_name}\n\nCode:\n{ctx}"}]
    return _call_groq(messages, system=DOC_PROMPT, temperature=0.3)


def generate_onboarding(chunks: List[Dict], repo_name: str) -> str:
    ctx = "\n\n".join(f"--- {c['file_path']} ---\n{c['content']}" for c in chunks[:15])
    system = """Generate a developer onboarding guide in JSON:
{
  "overview": "...",
  "learning_roadmap": [{"step": 1, "title": "...", "description": "...", "files_to_read": [...]}],
  "important_files": [{"path": "...", "purpose": "..."}],
  "architecture_walkthrough": "...",
  "setup_notes": "..."
}"""
    messages = [{"role": "user", "content": f"Repository: {repo_name}\n\nCode:\n{ctx}"}]
    return _call_groq(messages, system=system, json_mode=True)
