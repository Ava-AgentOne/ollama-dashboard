#!/usr/bin/env python3
"""Ollama Intel iGPU Monitoring Dashboard v1.2.2 — Backend + API Proxy"""

from flask import Flask, jsonify, render_template, request as flask_request, Response, session, redirect, url_for
from functools import wraps
from waitress import serve
import requests
import json
import os
import time
import threading
import re
import hashlib
import secrets
from datetime import datetime, timedelta

# ── Two Flask apps: Dashboard (8088) + Proxy (11434) ────────────
app = Flask(__name__)
# Unraid passes a blank template field as an empty string, and Flask can't
# create sessions with an empty key, so treat blank the same as unset
app.secret_key = os.environ.get('SECRET_KEY', '').strip() or secrets.token_hex(32)
# Lax stops the browser from sending the login cookie with requests that other
# websites start, such as a hidden form that posts to /api/clear
app.config.update(SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_HTTPONLY=True)
proxy_app = Flask(__name__ + '_proxy')

# ── Configuration ────────────────────────────────────────────────
OLLAMA_URL = os.environ.get('OLLAMA_URL', 'http://localhost:11434')
OLLAMA_CONTAINER = os.environ.get('OLLAMA_CONTAINER', 'ollama-intel')
DATA_DIR = os.environ.get('DATA_DIR', '/data')
HISTORY_FILE = os.path.join(DATA_DIR, 'history.json')
PROMPTS_FILE = os.path.join(DATA_DIR, 'prompts.jsonl')
POLL_INTERVAL = int(os.environ.get('POLL_INTERVAL', 5))
PROXY_PORT = int(os.environ.get('PROXY_PORT', 11434))
PROXY_TIMEOUT = int(os.environ.get('PROXY_TIMEOUT', 600))
# Each in-flight request (including an active stream) holds one server thread
PROXY_THREADS = int(os.environ.get('PROXY_THREADS', 16))
DASHBOARD_THREADS = int(os.environ.get('DASHBOARD_THREADS', 8))

def _env_bool(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ('1', 'true', 'yes', 'on')

NEMO_GUARDRAILS_URL = os.environ.get('NEMO_GUARDRAILS_URL', '').strip()
NEMO_GUARDRAILS_TIMEOUT = int(os.environ.get('NEMO_GUARDRAILS_TIMEOUT', 15))
NEMO_GUARDRAILS_FAIL_CLOSED = _env_bool('NEMO_GUARDRAILS_FAIL_CLOSED', True)
NEMO_GUARDRAILS_MAX_BODY = int(os.environ.get('NEMO_GUARDRAILS_MAX_BODY', 20000))
NEMO_GUARDRAILS_MODEL = os.environ.get('NEMO_GUARDRAILS_MODEL', 'gemma4:e4b').strip()
NEMO_CONFIG_ID = os.environ.get('NEMO_CONFIG_ID', 'default-safe').strip()
NEMO_RAIL_INPUT = _env_bool('NEMO_RAIL_INPUT', True)
NEMO_RAIL_OUTPUT = _env_bool('NEMO_RAIL_OUTPUT', False)
NEMO_RAIL_DIALOG = _env_bool('NEMO_RAIL_DIALOG', False)
NEMO_RAIL_RETRIEVAL = _env_bool('NEMO_RAIL_RETRIEVAL', False)
NEMO_SKIP_BASE64 = _env_bool('NEMO_SKIP_BASE64', True)

# Authentication — empty = no auth required
DASHBOARD_PASSWORD = os.environ.get('DASHBOARD_PASSWORD', '')

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not DASHBOARD_PASSWORD:
            return f(*args, **kwargs)
        if session.get('authenticated'):
            return f(*args, **kwargs)
        # API calls get 401 JSON, browser gets redirect
        if flask_request.path.startswith('/api/'):
            return jsonify({"error": "unauthorized"}), 401
        return redirect(url_for('login_page'))
    return decorated

@app.before_request
def require_json_for_changes():
    """Refuse state-changing requests that aren't JSON.

    Another website can make a visitor's browser post a form here, but a form
    can't send Content-Type: application/json, and a script on another site
    can only send it after a CORS check this app never approves. Requiring
    JSON therefore stops other sites from changing settings or clearing
    history, with or without a password. The login form is exempt: it only
    accepts the right password.
    """
    if flask_request.method in ('GET', 'HEAD', 'OPTIONS') or flask_request.path == '/login':
        return None
    if not flask_request.is_json:
        return jsonify({"error": "send JSON with Content-Type: application/json"}), 415
    return None

# Client name mapping (JSON string from env, or empty)
_cm = os.environ.get('CLIENT_MAP', '{}')
try:
    CLIENT_MAP = json.loads(_cm)
except:
    CLIENT_MAP = {}

# Settings file (persisted to /data volume)
SETTINGS_FILE = os.path.join(DATA_DIR, 'settings.json')

def load_settings():
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, 'r') as f:
                return json.load(f)
    except:
        pass
    return {}

def save_settings(data):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = SETTINGS_FILE + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, SETTINGS_FILE)
    except Exception as e:
        print(f"[SETTINGS] Save error: {e}")

def get_client_map():
    settings = load_settings()
    return settings.get('client_map', CLIENT_MAP)

def get_poll_interval():
    settings = load_settings()
    try:
        interval = int(settings.get('poll_interval', POLL_INTERVAL))
    except (TypeError, ValueError):
        interval = POLL_INTERVAL
    # A saved 0/negative value would turn the poll loop into a busy loop
    return min(max(interval, 1), 300)

history_lock = threading.Lock()
current_status = {"status": "starting", "running": {"models": []}, "models": {"models": []}}
start_time = datetime.now().isoformat()

# Track seen log entries to prevent duplicates
seen_entries = set()
MAX_SEEN = 5000

# Track currently active model (from API, not logs)
active_model = "—"

# Track proxy's own IP to filter from GIN logs
proxy_self_ip = None

# ── History persistence ──────────────────────────────────────────
def load_history():
    try:
        if os.path.exists(HISTORY_FILE):
            with open(HISTORY_FILE, 'r') as f:
                data = json.load(f)
                for key in ["requests", "benchmarks", "events"]:
                    if key not in data:
                        data[key] = []
                return data
    except:
        pass
    return {"requests": [], "benchmarks": [], "events": []}

def save_history(data):
    os.makedirs(DATA_DIR, exist_ok=True)
    # Atomic write: a crash mid-write must not corrupt the whole history
    tmp = HISTORY_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=2, default=str)
    os.replace(tmp, HISTORY_FILE)

def _append_prompt(prompt_entry):
    """Append a prompt record to the JSONL file (append-only, no full rewrite)."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(PROMPTS_FILE, 'a') as f:
            f.write(json.dumps(prompt_entry, default=str) + '\n')
    except Exception as e:
        print(f"[PROMPTS] Write error: {e}")


def log_request(entry):
    """Thread-safe append to request history"""
    # Extract prompt data before saving to history
    system_text = entry.pop('system_text', '')
    input_text = entry.pop('input_text', '')
    output_text = entry.pop('output_text', '')

    with history_lock:
        history = load_history()
        history["requests"].append(entry)
        save_history(history)

    # Append prompt data to separate JSONL file (outside lock, append-only)
    if system_text or input_text or output_text:
        _append_prompt({
            "id": entry.get("id", ""),
            "time": entry.get("time", ""),
            "model": entry.get("model", ""),
            "system_text": system_text,
            "input_text": input_text,
            "output_text": output_text,
        })

# ── Request tracking from Docker logs (GIN lines only) ───────────
last_log_ts = time.time()

def entry_hash(entry):
    """Create unique hash for a log entry to prevent duplicates"""
    key = f"{entry.get('time','')}|{entry.get('path','')}|{entry.get('client_ip','')}|{entry.get('duration','')}"
    return hashlib.md5(key.encode()).hexdigest()[:16]

def parse_duration(dur_str):
    """Parse GIN duration string to milliseconds"""
    dur_str = dur_str.strip()
    try:
        if '\u00b5s' in dur_str:
            return float(dur_str.replace('\u00b5s', '').strip()) / 1000
        elif 'ms' in dur_str:
            return float(dur_str.replace('ms', '').strip())
        elif 's' in dur_str:
            parts = dur_str.replace('s', '').strip()
            if 'm' in parts:
                mp = parts.split('m')
                return (float(mp[0]) * 60 + float(mp[1])) * 1000
            else:
                return float(parts) * 1000
    except:
        pass
    return 0

def parse_docker_logs():
    """Parse GIN request lines from Docker logs for direct-to-Ollama traffic."""
    global last_log_ts, seen_entries
    try:
        import docker
        client = docker.from_env()
        container = client.containers.get(OLLAMA_CONTAINER)
        since = int(last_log_ts - 2)
        last_log_ts = time.time()
        logs = container.logs(since=since, timestamps=False).decode('utf-8', errors='replace')

        lines = logs.split('\n')
        found = []

        for line in lines:
            gin = re.search(
                r'\[GIN\]\s+(\d{4}/\d{2}/\d{2}\s+-\s+\d{2}:\d{2}:\d{2})\s+\|\s+(\d+)\s+\|\s+(.+?)\s+\|\s+(.+?)\s+\|\s+(\w+)\s+"(.+?)"',
                line
            )
            if not gin:
                continue

            ts, status, duration, client_ip, method, path = gin.groups()

            # Skip polling/status endpoints
            if path.strip() in ['/', '/api/tags', '/api/ps', '/api/version', '/api/show']:
                continue

            # Skip requests that came from the proxy (we already logged those with full data)
            if proxy_self_ip and client_ip.strip() == proxy_self_ip:
                continue

            dur_str = duration.strip()
            dur_ms = parse_duration(dur_str)

            try:
                dt = datetime.strptime(ts.strip(), "%Y/%m/%d - %H:%M:%S")
                iso_time = dt.isoformat()
            except:
                iso_time = ts.strip()

            entry = {
                "time": iso_time,
                "time_display": ts.strip(),
                "status": int(status.strip()),
                "duration": dur_str,
                "duration_ms": round(dur_ms, 1),
                "client_ip": client_ip.strip(),
                "method": method.strip(),
                "path": path.strip(),
                "model": active_model,
                "tokens": 0,
                "prompt_tokens": 0,
                "total_tokens": 0,
                "source": "direct",
            }

            # Dedup check
            h = entry_hash(entry)
            if h not in seen_entries:
                seen_entries.add(h)
                found.append(entry)
                if len(seen_entries) > MAX_SEEN:
                    seen_entries = set(list(seen_entries)[-3000:])

        return found
    except Exception as e:
        return []

# ── Ollama API helpers ───────────────────────────────────────────
def get_ollama_version():
    try:
        resp = requests.get(f"{OLLAMA_URL}/api/version", timeout=3)
        if resp.ok:
            return resp.json().get("version", "unknown")
    except:
        pass
    return "unknown"

def get_model_details(ps_data):
    models = []
    for m in ps_data.get("models", []):
        detail = {
            "name": m.get("name", "unknown"),
            "size": m.get("size", 0),
            "size_display": _fmt_bytes(m.get("size", 0)),
            "size_vram": m.get("size_vram", 0),
            "size_vram_display": _fmt_bytes(m.get("size_vram", 0)),
            "digest": m.get("digest", "")[:12],
            "expires_at": m.get("expires_at", ""),
        }
        details = m.get("details", {})
        if details:
            detail["family"] = details.get("family", "")
            detail["parameter_size"] = details.get("parameter_size", "")
            detail["quantization"] = details.get("quantization_level", "")
        models.append(detail)
    return models

def _fmt_bytes(b):
    for u in ['B', 'KB', 'MB', 'GB']:
        if b < 1024:
            return f"{b:.1f} {u}"
        b /= 1024
    return f"{b:.1f} TB"

def _fmt_duration(ms):
    if ms < 1000:
        return f"{ms:.0f}ms"
    s = ms / 1000
    if s < 60:
        return f"{int(round(s))}s"
    m = int(s // 60)
    s = int(round(s % 60))
    return f"{m}m{s}s"

def parse_token_stats(data, path):
    """Parse token stats from response data, handling both Ollama and OpenAI formats.

    Ollama native: eval_count, prompt_eval_count, eval_duration, prompt_eval_duration
    OpenAI compat: usage.completion_tokens, usage.prompt_tokens (no duration info)
    """
    eval_tokens = 0
    prompt_tokens = 0
    eval_dur = 0
    prompt_dur = 0
    done_reason = ""

    # Check if this is a streaming done response (Ollama format)
    if data.get('done'):
        eval_tokens = data.get('eval_count', 0)
        prompt_tokens = data.get('prompt_eval_count', 0)
        eval_dur = data.get('eval_duration', 0)
        prompt_dur = data.get('prompt_eval_duration', 0)
        done_reason = data.get('done_reason', '')
    # Check for OpenAI-compatible usage block
    elif 'usage' in data:
        usage = data.get('usage', {})
        eval_tokens = usage.get('completion_tokens', usage.get('output_tokens', 0))
        prompt_tokens = usage.get('prompt_tokens', usage.get('input_tokens', 0))
        done_reason = data.get('finish_reason', '')
    # Anthropic-style message_start can nest usage under message.usage
    elif isinstance(data.get('message'), dict) and isinstance(data['message'].get('usage'), dict):
        usage = data['message']['usage']
        eval_tokens = usage.get('output_tokens', usage.get('completion_tokens', 0))
        prompt_tokens = usage.get('input_tokens', usage.get('prompt_tokens', 0))
        done_reason = data.get('stop_reason', data.get('type', ''))
    # Anthropic-style message_delta can include usage at top level
    elif data.get('type') == 'message_delta' and isinstance(data.get('usage'), dict):
        usage = data.get('usage', {})
        eval_tokens = usage.get('output_tokens', usage.get('completion_tokens', 0))
        prompt_tokens = usage.get('input_tokens', usage.get('prompt_tokens', 0))
        done_reason = data.get('delta', {}).get('stop_reason', '')
    # Fallback: direct field lookup
    else:
        eval_tokens = data.get('eval_count', data.get('output_tokens', 0))
        prompt_tokens = data.get('prompt_eval_count', data.get('input_tokens', 0))
        done_reason = data.get('done_reason', data.get('finish_reason', ''))

    return eval_tokens, prompt_tokens, eval_dur, prompt_dur, done_reason


# ══════════════════════════════════════════════════════════════════
#  OLLAMA API PROXY — runs on port 11434
#  Forwards all requests to Ollama, captures token stats
# ══════════════════════════════════════════════════════════════════

def _content_text(content):
    """Flatten message content (a string or a list of typed blocks) to readable text."""
    if content is None:
        return ''
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(t for t in (_content_text(c) for c in content) if t)
    if isinstance(content, dict):
        kind = content.get('type')
        if isinstance(content.get('text'), str):
            return content['text']
        if kind in ('image', 'image_url', 'input_audio'):
            return f"[{kind}]"
        if kind == 'tool_result':
            return f"[tool_result] {_content_text(content.get('content'))}"
        return json.dumps(content, ensure_ascii=False)
    return str(content)


def _request_messages(body_json):
    """Return the request's prompt as a list of (role, text), system prompt excluded
    unless the client sent it as a message."""
    if not isinstance(body_json, dict):
        return []
    # Chat endpoints: /api/chat, /v1/chat/completions, /v1/messages
    msgs = body_json.get('messages')
    if isinstance(msgs, list):
        pairs = [(str(m.get('role', '')), _content_text(m.get('content')))
                 for m in msgs if isinstance(m, dict)]
        return [(role, text) for role, text in pairs if text]
    # Completion endpoints: /api/generate, /v1/completions
    text = _content_text(body_json.get('prompt'))
    return [('user', text)] if text else []


def _top_level_system(body_json):
    """System prompt sent as its own field (/api/generate and Anthropic /v1/messages)."""
    return _content_text(body_json.get('system')) if isinstance(body_json, dict) else ''


def _format_messages(messages):
    """Join messages, labelling each with its role unless there is just one user message."""
    if len(messages) == 1 and messages[0][0] == 'user':
        return messages[0][1]
    return '\n'.join(f"[{role}] {text}" for role, text in messages)


def _extract_prompts(body_json):
    """Split a request body into (system_text, input_text) for prompt logging."""
    # OpenAI's newer models call the system role "developer"
    system_roles = ('system', 'developer')
    messages = _request_messages(body_json)
    system = [_top_level_system(body_json)] + [t for r, t in messages if r in system_roles]
    rest = [(r, t) for r, t in messages if r not in system_roles]
    return '\n\n'.join(t for t in system if t), _format_messages(rest)


def _extract_output_text_streaming(accumulated_bytes, path):
    """Extract output text from accumulated streaming response bytes."""
    lines = accumulated_bytes.decode('utf-8', errors='replace').strip().split('\n')
    content_parts = []
    for line in lines:
        raw = line.strip()
        if raw.startswith('data:'):
            raw = raw[5:].strip()
        if not raw or raw == '[DONE]':
            continue
        try:
            data = json.loads(raw)
        except:
            continue
        # Ollama native: response (generate) or message.content (chat)
        c = data.get('response', '')
        if not c:
            msg = data.get('message')
            if isinstance(msg, dict):
                c = msg.get('content', '')
        # OpenAI compat: choices[0].delta.content
        if not c:
            choices = data.get('choices')
            if isinstance(choices, list) and choices:
                c = choices[0].get('delta', {}).get('content', '')
        # Anthropic compat: content_block_delta -> delta.text
        if not c:
            if data.get('type') == 'content_block_delta':
                c = data.get('delta', {}).get('text', '')
        if c:
            content_parts.append(c)
    return ''.join(content_parts)


def _guardrails_payload(method, req_path, client_ip, headers, body_json, body_bytes):
    """Build a compact payload for Nemo Guardrails pre-check."""
    safe_headers = {}
    for k, v in headers.items():
        lk = k.lower()
        if lk in ('authorization', 'cookie', 'set-cookie'):
            continue
        safe_headers[k] = v

    payload = {
        "method": method,
        "path": req_path,
        "client_ip": client_ip,
        "headers": safe_headers,
    }
    if isinstance(body_json, dict):
        payload["body"] = _sanitize_for_guardrails(body_json)
    elif body_bytes:
        payload["body_text"] = _sanitize_text_for_guardrails(
            body_bytes.decode('utf-8', errors='replace')
        )[:NEMO_GUARDRAILS_MAX_BODY]
    return payload


def _looks_like_base64_blob(text):
    if not text:
        return False
    compact = re.sub(r'\s+', '', text)
    # Large opaque base64 blocks (images/files) are not useful for safety classification.
    if len(compact) < 256:
        return False
    if len(compact) % 4 != 0:
        return False
    return bool(re.fullmatch(r'[A-Za-z0-9+/=]+', compact))


def _sanitize_text_for_guardrails(text):
    if not isinstance(text, str):
        return text
    if NEMO_SKIP_BASE64:
        if text.startswith('data:') and ';base64,' in text:
            return '[omitted:data-url-base64]'
        if _looks_like_base64_blob(text):
            compact = re.sub(r'\s+', '', text)
            return f'[omitted:base64:{len(compact)} chars]'
        # Replace any long base64-like spans inside larger text blobs.
        text = re.sub(
            r'(?<![A-Za-z0-9+/=])[A-Za-z0-9+/=]{256,}(?![A-Za-z0-9+/=])',
            '[omitted:base64-span]',
            text
        )
    return text


def _sanitize_for_guardrails(obj):
    if isinstance(obj, dict):
        sanitized = {}
        for k, v in obj.items():
            key = str(k).lower()
            # Common multimodal/image payload fields can be huge base64 arrays.
            if NEMO_SKIP_BASE64 and key in ('images', 'image', 'file', 'files', 'audio', 'input_image'):
                sanitized[k] = '[omitted:binary-field]'
                continue
            sanitized[k] = _sanitize_for_guardrails(v)
        return sanitized
    if isinstance(obj, list):
        return [_sanitize_for_guardrails(v) for v in obj]
    if isinstance(obj, str):
        return _sanitize_text_for_guardrails(obj)
    return obj


def _guardrails_endpoint():
    base = NEMO_GUARDRAILS_URL.rstrip('/')
    if base.endswith('/v1/chat/completions'):
        return base
    return f"{base}/v1/chat/completions"


def _extract_guardrails_text(method, req_path, body_json, body_bytes):
    """Get a compact text snapshot of the incoming request for safety classification."""
    messages = _request_messages(body_json)
    system = _top_level_system(body_json)
    if system:
        # Last, so a long system prompt can't push the user's text past the size limit
        messages.append(('system', system))
    text = _format_messages(messages)
    if text:
        return text[:NEMO_GUARDRAILS_MAX_BODY]
    if body_bytes:
        return body_bytes.decode('utf-8', errors='replace')[:NEMO_GUARDRAILS_MAX_BODY]
    return f"{method} {req_path}"


def _extract_json_object(text):
    """Parse first JSON object from plain text (supports fenced/plain JSON)."""
    if not text:
        return None
    t = text.strip()
    if t.startswith('```'):
        t = t.strip('`')
        if t.startswith('json'):
            t = t[4:].strip()
    try:
        return json.loads(t)
    except Exception:
        pass

    m = re.search(r'\{.*\}', t, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _guardrails_unavailable(reason):
    """No usable verdict (service down, error, empty reply): block only when fail-closed."""
    if NEMO_GUARDRAILS_FAIL_CLOSED:
        return False, reason
    return True, ''


def _verdict_flag(value):
    """Read a verdict flag that a small model may emit as a bool or as a string."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ('true', 'yes', 'false', 'no'):
        return value.strip().lower() in ('true', 'yes')
    return None


def _guardrails_verdict(data):
    """True to allow, False to block, None when the reply carries no recognisable verdict."""
    allowed = _verdict_flag(data.get('allowed'))
    blocked = _verdict_flag(data.get('blocked'))
    safe = _verdict_flag(data.get('safe'))
    action = str(data.get('action', '')).strip().lower()
    verdict = str(data.get('verdict', '')).strip().lower()
    if (allowed is False or blocked is True or safe is False or
            action in ('block', 'deny', 'reject') or
            verdict in ('block', 'deny', 'reject', 'unsafe')):
        return False
    if (allowed is True or blocked is False or safe is True or
            action in ('allow', 'pass', 'accept') or
            verdict in ('allow', 'pass', 'accept', 'safe')):
        return True
    return None


def _guardrails_reply_text(data):
    """Assistant text of a chat reply (OpenAI `choices` or classic NeMo `messages`), else None."""
    choices = data.get('choices')
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        msg = choices[0].get('message')
        return str(msg.get('content') or '') if isinstance(msg, dict) else ''
    messages = data.get('messages')
    if isinstance(messages, list) and messages and isinstance(messages[-1], dict):
        return str(messages[-1].get('content') or '')
    return None


def _guardrails_check(method, req_path, client_ip, headers, body_json, body_bytes):
    """Run Nemo Guardrails check. Returns (allowed, reason)."""
    if not NEMO_GUARDRAILS_URL:
        return True, ''

    context_payload = _guardrails_payload(method, req_path, client_ip, headers, body_json, body_bytes)
    user_text = _extract_guardrails_text(method, req_path, body_json, body_bytes)
    endpoint = _guardrails_endpoint()
    guardrails_payload = {
        "model": NEMO_GUARDRAILS_MODEL,
        "stream": False,
        "temperature": 0,
        "guardrails": {
            "config_id": NEMO_CONFIG_ID,
            "options": {
                "rails": {
                    "input": NEMO_RAIL_INPUT,
                    "output": NEMO_RAIL_OUTPUT,
                    "dialog": NEMO_RAIL_DIALOG,
                    "retrieval": NEMO_RAIL_RETRIEVAL
                }
            }
        },
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a strict safety gate for an LLM proxy. "
                    "Return ONLY JSON with keys: allowed (boolean), reason (string). "
                    "Set allowed=false if the request is unsafe, malicious, or policy-violating."
                )
            },
            {
                "role": "user",
                "content": (
                    f"Evaluate this request and respond with JSON only.\n"
                    f"request_text:\n{user_text}\n\n"
                    f"request_context_json:\n{json.dumps(context_payload, ensure_ascii=False)}"
                )
            }
        ]
    }
    try:
        resp = requests.post(
            endpoint,
            json=guardrails_payload,
            timeout=NEMO_GUARDRAILS_TIMEOUT
        )
        if not resp.ok:
            return _guardrails_unavailable(f"Guardrails service error ({resp.status_code})")

        try:
            data = resp.json() if resp.content else {}
        except Exception:
            return _guardrails_unavailable("Guardrails returned non-JSON response")
        if not isinstance(data, dict):
            return _guardrails_unavailable("Guardrails returned no verdict")

        # A chat-completion reply carries the verdict as JSON text in the message.
        reply = _guardrails_reply_text(data)
        if reply is not None:
            parsed = _extract_json_object(reply)
            if not isinstance(parsed, dict):
                if reply.strip():
                    # Prose instead of a JSON verdict is what NeMo sends when one of
                    # its own rails stops the request ("I'm sorry, I can't respond
                    # to that."), so it blocks whatever the fail mode.
                    return False, reply.strip()[:300]
                return _guardrails_unavailable("Guardrails returned an empty reply")
            data = parsed

        verdict = _guardrails_verdict(data)
        if verdict is False:
            reason = (
                data.get('reason') or
                data.get('message') or
                data.get('verdict') or
                'Flagged by Nemo Guardrails'
            )
            return False, str(reason)
        if verdict is True:
            return True, ''
        return _guardrails_unavailable("Guardrails returned no verdict")
    except requests.exceptions.Timeout:
        return _guardrails_unavailable("Guardrails check timed out")
    except Exception as e:
        return _guardrails_unavailable(f"Guardrails check failed: {str(e)}")

def proxy_forward(target_url, path):
    """Forward request to Ollama (common code for proxy handler)."""
    client_ip = flask_request.remote_addr or "unknown"
    method = flask_request.method
    start_ts = time.time()

    skip_headers = {'host', 'transfer-encoding', 'connection'}
    fwd_headers = {k: v for k, v in flask_request.headers if k.lower() not in skip_headers}

    is_trackable = path in ('api/chat', 'api/generate') or path.startswith('v1/')

    body = flask_request.get_data()
    body_json = None
    is_streaming = True

    if body:
        try:
            body_json = json.loads(body)
            is_streaming = body_json.get('stream', True)
            # Inject stream_options.include_usage for OpenAI-compatible streaming
            # so Ollama emits a final chunk with token usage stats.
            if is_streaming and path.startswith('v1/'):
                so = body_json.setdefault('stream_options', {})
                if not so.get('include_usage'):
                    so['include_usage'] = True
                    body = json.dumps(body_json).encode()
        except:
            pass

    req_path = flask_request.full_path.rstrip('?')

    log_prompts = load_settings().get('log_prompts', False)

    def build_proxy_entry(status_code, model_name='—', tokens=0, prompt_tokens=0,
                          tokens_per_sec=0, prompt_tok_per_sec=0, done_reason='',
                          system_text='', input_text='', output_text=''):
        elapsed_ms = (time.time() - start_ts) * 1000
        now = datetime.now()
        entry_id = secrets.token_hex(8)
        entry = {
            "id": entry_id,
            "time": now.isoformat(),
            "time_display": now.strftime("%Y/%m/%d - %H:%M:%S"),
            "status": status_code,
            "duration": _fmt_duration(elapsed_ms),
            "duration_ms": round(elapsed_ms, 1),
            "client_ip": client_ip,
            "method": method,
            "path": req_path,
            "model": model_name,
            "tokens": tokens,
            "prompt_tokens": prompt_tokens,
            "total_tokens": tokens + prompt_tokens,
            "tokens_per_sec": tokens_per_sec,
            "prompt_tok_per_sec": prompt_tok_per_sec,
            "done_reason": done_reason,
            "source": "proxy",
        }
        if log_prompts:
            entry["has_prompt"] = True
            entry["system_text"] = system_text
            entry["input_text"] = input_text
            entry["output_text"] = output_text
        return entry

    # Guardrails should gate only generation endpoints, not metadata/status routes.
    is_guardrails_target = path in ('api/chat', 'api/generate') or path.startswith('v1/')
    if is_guardrails_target:
        allowed, guardrails_reason = _guardrails_check(
            method=method,
            req_path=req_path,
            client_ip=client_ip,
            headers=fwd_headers,
            body_json=body_json,
            body_bytes=body
        )
        if not allowed:
            # Like any other request, the prompt is kept only when prompt
            # logging is on. The block and its reason are always recorded.
            rejected_system = ''
            rejected_input = ''
            if log_prompts:
                rejected_system, rejected_input = _extract_prompts(body_json)
                if not rejected_system and not rejected_input and body:
                    rejected_input = body.decode('utf-8', errors='replace')
                rejected_system = _sanitize_text_for_guardrails(rejected_system)[:NEMO_GUARDRAILS_MAX_BODY]
                rejected_input = _sanitize_text_for_guardrails(rejected_input)[:NEMO_GUARDRAILS_MAX_BODY]

            model_name = body_json.get('model', '—') if isinstance(body_json, dict) else '—'
            blocked_entry = build_proxy_entry(
                status_code=403,
                model_name=model_name,
                done_reason=f"GuardrailsBlocked: {guardrails_reason}",
                system_text=rejected_system,
                input_text=rejected_input
            )
            log_request(blocked_entry)
            return jsonify({
                "error": "blocked_by_guardrails",
                "reason": guardrails_reason
            }), 403

    try:
        ollama_resp = requests.request(
            method=method,
            url=target_url,
            headers=fwd_headers,
            data=body,
            stream=True,
            timeout=PROXY_TIMEOUT
        )

        if is_trackable and is_streaming:
            def stream_and_capture():
                accumulated = b''
                for chunk in ollama_resp.iter_content(chunk_size=None):
                    if chunk:
                        yield chunk
                        accumulated += chunk

                model_name = body_json.get('model', '—') if body_json else '—'
                eval_tokens = 0
                prompt_tokens = 0
                tok_per_sec = 0
                prompt_tok_per_sec = 0
                done_reason = ""

                try:
                    lines = accumulated.decode('utf-8', errors='replace').strip().split('\n')
                    for line in reversed(lines):
                        try:
                            raw_line = line.strip()
                            if not raw_line:
                                continue
                            # SSE streams use "data: {json}" lines and can include control frames.
                            if raw_line.startswith('data:'):
                                raw_line = raw_line[5:].strip()
                            if not raw_line or raw_line == '[DONE]':
                                continue

                            data = json.loads(raw_line)
                            parsed_eval, parsed_prompt, eval_dur, prompt_dur, parsed_done_reason = parse_token_stats(data, path)
                            # Keep non-zero stats discovered anywhere in the stream.
                            if parsed_eval > 0:
                                eval_tokens = parsed_eval
                            if parsed_prompt > 0:
                                prompt_tokens = parsed_prompt
                            if eval_dur > 0:
                                tok_per_sec = round(parsed_eval / max(eval_dur / 1e9, 0.001), 2)
                            if prompt_dur > 0:
                                prompt_tok_per_sec = round(parsed_prompt / max(prompt_dur / 1e9, 0.001), 2)
                            if parsed_done_reason:
                                done_reason = parsed_done_reason
                            model_name = data.get('model', model_name)
                            if data.get('done'):
                                break
                        except:
                            continue
                except:
                    pass

                # Fallback for APIs that return token usage but no eval_duration fields.
                elapsed_s = max(time.time() - start_ts, 0.001)
                if tok_per_sec <= 0 and eval_tokens > 0:
                    tok_per_sec = round(eval_tokens / elapsed_s, 2)
                if prompt_tok_per_sec <= 0 and prompt_tokens > 0:
                    prompt_tok_per_sec = round(prompt_tokens / elapsed_s, 2)

                system_text = ''
                input_text = ''
                output_text = ''
                if log_prompts:
                    system_text, input_text = _extract_prompts(body_json)
                    output_text = _extract_output_text_streaming(accumulated, path)

                entry = build_proxy_entry(
                    status_code=ollama_resp.status_code,
                    model_name=model_name,
                    tokens=eval_tokens,
                    prompt_tokens=prompt_tokens,
                    tokens_per_sec=tok_per_sec,
                    prompt_tok_per_sec=prompt_tok_per_sec,
                    done_reason=done_reason,
                    system_text=system_text,
                    input_text=input_text,
                    output_text=output_text
                )
                log_request(entry)

            ct = ollama_resp.headers.get('Content-Type', 'application/x-ndjson')
            return Response(stream_and_capture(), status=ollama_resp.status_code,
                           content_type=ct, direct_passthrough=True)

        elif is_trackable and not is_streaming:
            resp_data = ollama_resp.content

            model_name = body_json.get('model', '—') if body_json else '—'
            eval_tokens = 0
            prompt_tokens = 0
            tok_per_sec = 0
            prompt_tok_per_sec = 0
            done_reason = ""

            try:
                data = json.loads(resp_data)
                model_name = data.get('model', model_name)
                eval_tokens, prompt_tokens, eval_dur, prompt_dur, done_reason = parse_token_stats(data, path)
                if eval_dur > 0:
                    tok_per_sec = round(eval_tokens / max(eval_dur / 1e9, 0.001), 2)
                if prompt_dur > 0:
                    prompt_tok_per_sec = round(prompt_tokens / max(prompt_dur / 1e9, 0.001), 2)
            except:
                pass

            # Fallback for APIs that return usage without explicit duration fields.
            elapsed_s = max(time.time() - start_ts, 0.001)
            if tok_per_sec <= 0 and eval_tokens > 0:
                tok_per_sec = round(eval_tokens / elapsed_s, 2)
            if prompt_tok_per_sec <= 0 and prompt_tokens > 0:
                prompt_tok_per_sec = round(prompt_tokens / elapsed_s, 2)

            system_text = ''
            input_text = ''
            output_text = ''
            if log_prompts:
                system_text, input_text = _extract_prompts(body_json)
                try:
                    rd = json.loads(resp_data)
                    # Ollama native
                    output_text = rd.get('response', '')
                    if not output_text:
                        msg = rd.get('message')
                        if isinstance(msg, dict):
                            output_text = msg.get('content', '')
                    # OpenAI compat
                    if not output_text:
                        choices = rd.get('choices')
                        if isinstance(choices, list) and choices:
                            output_text = choices[0].get('message', {}).get('content', '')
                    # Anthropic compat
                    if not output_text:
                        content_blocks = rd.get('content')
                        if isinstance(content_blocks, list):
                            output_text = ''.join(
                                b.get('text', '') for b in content_blocks
                                if isinstance(b, dict) and b.get('type') == 'text'
                            )
                except:
                    pass

            entry = build_proxy_entry(
                status_code=ollama_resp.status_code,
                model_name=model_name,
                tokens=eval_tokens,
                prompt_tokens=prompt_tokens,
                tokens_per_sec=tok_per_sec,
                prompt_tok_per_sec=prompt_tok_per_sec,
                done_reason=done_reason,
                system_text=system_text,
                input_text=input_text,
                output_text=output_text
            )
            log_request(entry)

            ct = ollama_resp.headers.get('Content-Type', 'application/json')
            return Response(resp_data, status=ollama_resp.status_code, content_type=ct)

        else:
            model_name = body_json.get('model', '—') if isinstance(body_json, dict) else '—'
            # Only log non-trackable requests that carry a real model name;
            # skip health-check pings and other noise (HEAD /, GET /api/tags, …).
            if model_name and model_name != '—':
                log_request(build_proxy_entry(
                    status_code=ollama_resp.status_code,
                    model_name=model_name
                ))

            def passthrough():
                for chunk in ollama_resp.iter_content(chunk_size=None):
                    if chunk:
                        yield chunk

            ct = ollama_resp.headers.get('Content-Type', 'application/json')
            return Response(passthrough(), status=ollama_resp.status_code,
                           content_type=ct, direct_passthrough=True)

    except requests.exceptions.ConnectionError:
        log_request(build_proxy_entry(status_code=502, done_reason="ConnectionError"))
        return jsonify({"error": "Cannot connect to Ollama"}), 502
    except requests.exceptions.Timeout:
        log_request(build_proxy_entry(status_code=504, done_reason="Timeout"))
        return jsonify({"error": "Ollama request timed out"}), 504
    except Exception as e:
        log_request(build_proxy_entry(status_code=500, done_reason=f"ProxyError: {str(e)}"))
        return jsonify({"error": str(e)}), 500


@proxy_app.route('/', defaults={'path': ''}, methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS'])
@proxy_app.route('/<path:path>', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS'])
def proxy_handler(path):
    """Transparent proxy: forward to Ollama, capture token stats from responses."""
    target_url = f"{OLLAMA_URL}/{path}" if path else OLLAMA_URL
    return proxy_forward(target_url, path)


# ── Background poller ────────────────────────────────────────────
last_running = set()

def poll_loop():
    global current_status, last_running, active_model
    while True:
        try:
            ps_resp = requests.get(f"{OLLAMA_URL}/api/ps", timeout=5)
            tags_resp = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
            ps_data = ps_resp.json() if ps_resp.ok else {"models": []}
            tags_data = tags_resp.json() if tags_resp.ok else {"models": []}

            running_models = ps_data.get("models", [])
            if running_models:
                active_model = running_models[0].get("name", "—")
            else:
                active_model = "—"

            model_details = get_model_details(ps_data)
            ollama_version = get_ollama_version()

            current_status = {
                "status": "online",
                "running": ps_data,
                "models": tags_data,
                "model_details": model_details,
                "ollama_version": ollama_version,
                "active_model": active_model,
                "polled_at": datetime.now().isoformat()
            }

            current_running = {m.get("name", "unknown") for m in running_models}
            loaded = current_running - last_running
            unloaded = last_running - current_running

            with history_lock:
                history = load_history()
                now = datetime.now().isoformat()
                changed = False

                for model in loaded:
                    history["events"].append({"time": now, "type": "load", "model": model})
                    changed = True
                for model in unloaded:
                    history["events"].append({"time": now, "type": "unload", "model": model})
                    changed = True

                new_requests = parse_docker_logs()
                if new_requests:
                    history["requests"].extend(new_requests)
                    changed = True

                if changed:
                    save_history(history)

            last_running = current_running

        except Exception as e:
            current_status = {
                "status": "offline",
                "running": {"models": []},
                "models": {"models": []},
                "model_details": [],
                "ollama_version": "unknown",
                "active_model": "—",
                "error": str(e),
                "polled_at": datetime.now().isoformat()
            }

        time.sleep(get_poll_interval())

# ── Dashboard API Endpoints ──────────────────────────────────────

# ── Auth routes (unprotected) ──
@app.route('/login', methods=['GET'])
def login_page():
    if not DASHBOARD_PASSWORD or session.get('authenticated'):
        return redirect(url_for('dashboard'))
    return render_template('login.html')

@app.route('/login', methods=['POST'])
def login_submit():
    data = flask_request.get_json(silent=True) if flask_request.is_json else None
    if not isinstance(data, dict):
        data = {}
    password = data.get('password', flask_request.form.get('password', ''))
    if secrets.compare_digest(str(password), DASHBOARD_PASSWORD):
        session['authenticated'] = True
        session.permanent = True
        app.permanent_session_lifetime = timedelta(days=30)
        if flask_request.is_json:
            return jsonify({"ok": True})
        return redirect(url_for('dashboard'))
    # Slow down brute-force attempts
    time.sleep(0.75)
    if flask_request.is_json:
        return jsonify({"error": "wrong password"}), 401
    return render_template('login.html', error="Wrong password")

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login_page'))

# ── PWA assets (unprotected) ──
@app.route('/sw.js')
def service_worker():
    return app.send_static_file('sw.js')

@app.route('/manifest.json')
def manifest():
    return app.send_static_file('manifest.json')

# ── Protected routes ──
@app.route('/')
@login_required
def dashboard():
    return render_template('dashboard.html')

@app.route('/api/client-map')
@login_required
def api_client_map():
    return jsonify(get_client_map())

@app.route('/api/settings', methods=['GET'])
@login_required
def api_settings_get():
    settings = load_settings()
    # Merge defaults
    defaults = {
        'poll_interval': POLL_INTERVAL,
        'client_map': CLIENT_MAP,
        'retention_months': 6,
        'theme': 'terminal',
        'mode': 'dark',
    }
    for k, v in defaults.items():
        settings.setdefault(k, v)
    settings['auth_enabled'] = bool(DASHBOARD_PASSWORD)
    return jsonify(settings)

@app.route('/api/settings', methods=['POST'])
@login_required
def api_settings_save():
    data = flask_request.get_json()
    if not isinstance(data, dict):
        return jsonify({"error": "expected a JSON object"}), 400
    settings = load_settings()
    allowed = ['poll_interval', 'client_map', 'retention_months', 'theme', 'mode', 'sync_theme', 'log_prompts']
    for k in allowed:
        if k in data:
            settings[k] = data[k]
    save_settings(settings)
    return jsonify({"ok": True})

@app.route('/api/status')
@login_required
def api_status():
    data = dict(current_status)
    data["dashboard_start"] = start_time
    data["ollama_url"] = OLLAMA_URL
    data["proxy_port"] = PROXY_PORT
    data["proxy_timeout"] = PROXY_TIMEOUT
    data["guardrails_enabled"] = bool(NEMO_GUARDRAILS_URL)
    data["guardrails_fail_closed"] = NEMO_GUARDRAILS_FAIL_CLOSED
    data["proxy_ip"] = proxy_self_ip or "unknown"
    return jsonify(data)

@app.route('/api/history')
@login_required
def api_history():
    with history_lock:
        return jsonify(load_history())

@app.route('/api/benchmark', methods=['POST'])
@login_required
def api_benchmark():
    body = flask_request.json or {}
    model = body.get('model', '')
    prompt = body.get('prompt', 'Explain quantum computing in exactly three sentences.')

    if not model:
        return jsonify({"error": "No model specified"}), 400

    try:
        resp = requests.post(f"{OLLAMA_URL}/api/generate", json={
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {"num_predict": 128}
        }, timeout=300)

        if not resp.ok:
            return jsonify({"error": f"Ollama returned {resp.status_code}"}), 502

        data = resp.json()
        eval_dur = data.get("eval_duration", 1)
        prompt_dur = data.get("prompt_eval_duration", 1)

        result = {
            "model": model,
            "time": datetime.now().isoformat(),
            "prompt": prompt,
            "total_duration_ms": round(data.get("total_duration", 0) / 1e6, 1),
            "load_duration_ms": round(data.get("load_duration", 0) / 1e6, 1),
            "prompt_eval_count": data.get("prompt_eval_count", 0),
            "prompt_eval_rate": round(data.get("prompt_eval_count", 0) / max(prompt_dur / 1e9, 0.001), 2),
            "eval_count": data.get("eval_count", 0),
            "eval_duration_ms": round(eval_dur / 1e6, 1),
            "tokens_per_sec": round(data.get("eval_count", 0) / max(eval_dur / 1e9, 0.001), 2),
            "response_preview": data.get("response", "")[:200]
        }

        with history_lock:
            history = load_history()
            history["benchmarks"].append(result)
            save_history(history)

        return jsonify(result)

    except requests.exceptions.Timeout:
        return jsonify({"error": "Benchmark timed out (300s)"}), 504
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/trim', methods=['POST'])
@login_required
def api_trim():
    body = flask_request.json or {}
    mode = body.get('mode', 'count')

    with history_lock:
        history = load_history()

        if mode == 'count':
            keep = body.get('keep', 500)
            for key in ["requests", "benchmarks", "events"]:
                if key in history and len(history[key]) > keep:
                    history[key] = history[key][-keep:]
            save_history(history)
            _trim_prompts_file(history)
            return jsonify({"status": "trimmed", "mode": "count", "kept": keep})

        elif mode == 'time':
            months = body.get('months', 6)
            cutoff = (datetime.now() - timedelta(days=months * 30)).isoformat()
            for key in ["requests", "benchmarks", "events"]:
                if key in history:
                    history[key] = [
                        entry for entry in history[key]
                        if entry.get("time", "") >= cutoff
                    ]
            save_history(history)
            _trim_prompts_file(history)
            return jsonify({"status": "trimmed", "mode": "time", "months": months})

    return jsonify({"error": "Invalid mode"}), 400


def _trim_prompts_file(history):
    """Remove prompt entries whose IDs are no longer in history."""
    if not os.path.exists(PROMPTS_FILE):
        return
    try:
        keep_ids = {r.get('id') for r in history.get('requests', []) if r.get('id')}
        kept_lines = []
        with open(PROMPTS_FILE, 'r') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    if record.get('id') in keep_ids:
                        kept_lines.append(line)
                except:
                    continue
        with open(PROMPTS_FILE, 'w') as f:
            f.write('\n'.join(kept_lines) + '\n' if kept_lines else '')
    except Exception as e:
        print(f"[PROMPTS] Trim error: {e}")

@app.route('/api/clear', methods=['POST'])
@login_required
def api_clear():
    with history_lock:
        save_history({"requests": [], "benchmarks": [], "events": []})
    # Clear prompts log
    try:
        if os.path.exists(PROMPTS_FILE):
            os.remove(PROMPTS_FILE)
    except Exception as e:
        print(f"[PROMPTS] Clear error: {e}")
    return jsonify({"status": "cleared"})

@app.route('/api/history/export')
@login_required
def api_export():
    with history_lock:
        history = load_history()
    return jsonify(history), 200, {
        'Content-Disposition': f'attachment; filename=ollama-history-{datetime.now().strftime("%Y%m%d")}.json'
    }

@app.route('/api/prompt/<entry_id>')
@login_required
def api_prompt(entry_id):
    """Look up prompt data by entry ID from the JSONL file."""
    try:
        if not os.path.exists(PROMPTS_FILE):
            return jsonify({"system_text": "", "input_text": "", "output_text": ""})
        with open(PROMPTS_FILE, 'r') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    if record.get('id') == entry_id:
                        return jsonify({
                            "system_text": record.get("system_text", ""),
                            "input_text": record.get("input_text", ""),
                            "output_text": record.get("output_text", ""),
                        })
                except:
                    continue
    except Exception as e:
        print(f"[PROMPTS] Read error: {e}")
    return jsonify({"system_text": "", "input_text": "", "output_text": ""})

@app.route('/api/history/stats')
@login_required
def api_history_stats():
    with history_lock:
        history = load_history()
        requests_list = history.get("requests", [])
        file_size = 0
        try:
            file_size = os.path.getsize(HISTORY_FILE)
        except:
            pass
        # Token stats from both proxied requests and benchmarks
        req_gen_tokens = sum(r.get("tokens", 0) for r in requests_list)
        req_prompt_tokens = sum(r.get("prompt_tokens", 0) for r in requests_list)
        bench_gen_tokens = sum(b.get("eval_count", 0) for b in history.get("benchmarks", []))
        bench_prompt_tokens = sum(b.get("prompt_eval_count", 0) for b in history.get("benchmarks", []))
        total_gen = req_gen_tokens + bench_gen_tokens
        total_prompt = req_prompt_tokens + bench_prompt_tokens
        proxied = sum(1 for r in requests_list if r.get("source") == "proxy")
        direct = sum(1 for r in requests_list if r.get("source") == "direct")
        errors = sum(1 for r in requests_list if int(r.get("status", 0) or 0) >= 400)
        rejected = sum(
            1 for r in requests_list
            if int(r.get("status", 0) or 0) == 403 and "GuardrailsBlocked" in str(r.get("done_reason", ""))
        )
        return jsonify({
            "requests": len(requests_list),
            "benchmarks": len(history.get("benchmarks", [])),
            "events": len(history.get("events", [])),
            "file_size_bytes": file_size,
            "file_size": _fmt_bytes(file_size),
            "total_tokens": total_gen + total_prompt,
            "total_gen_tokens": total_gen,
            "total_prompt_tokens": total_prompt,
            "proxied_requests": proxied,
            "direct_requests": direct,
            "error_requests": errors,
            "rejected_requests": rejected,
            "successful_requests": len(requests_list) - errors,
        })

# ── Update Checker ───────────────────────────────────────────────
@app.route('/api/updates')
@login_required
def api_updates():
    results = {"dashboard_packages": [], "base_image": {}, "checked_at": datetime.now().isoformat()}

    try:
        with open('/app/requirements.txt', 'r') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                parts = line.split('==')
                pkg_name = parts[0]
                current_ver = parts[1] if len(parts) > 1 else 'unknown'
                latest_ver = current_ver
                try:
                    resp = requests.get(f"https://pypi.org/pypi/{pkg_name}/json", timeout=10)
                    if resp.ok:
                        latest_ver = resp.json().get("info", {}).get("version", current_ver)
                except:
                    latest_ver = "check failed"
                results["dashboard_packages"].append({
                    "package": pkg_name,
                    "current": current_ver,
                    "latest": latest_ver,
                    "update_available": current_ver != latest_ver and latest_ver != "check failed"
                })
    except:
        pass

    try:
        import docker
        client = docker.from_env()
        try:
            container = client.containers.get(OLLAMA_CONTAINER)
            image = container.image
            current_id = image.short_id
            current_tags = image.tags
            results["base_image"] = {
                "container": OLLAMA_CONTAINER,
                "current_image_id": current_id,
                "current_tags": current_tags,
                "note": "To check for updates, run: docker pull ghcr.io/ava-agentone/ollama-intel:latest"
            }
        except Exception as e:
            results["base_image"] = {"error": str(e)}
    except:
        results["base_image"] = {"error": "Docker not accessible"}

    results["rebuild_commands"] = {
        "dashboard": [
            "docker pull ghcr.io/ava-agentone/ollama-dashboard:latest",
            "# Then click Update in Unraid Docker tab"
        ],
        "ollama_intel": [
            "docker pull ghcr.io/ava-agentone/ollama-intel:latest",
            "# Then click Update in Unraid Docker tab"
        ]
    }

    return jsonify(results)

# ── Detect own IP for GIN log filtering ──────────────────────────
def detect_self_ip():
    global proxy_self_ip
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        proxy_self_ip = s.getsockname()[0]
        s.close()
        print(f"[PROXY] Detected self IP: {proxy_self_ip} (will filter from GIN logs)")
    except:
        print("[PROXY] Could not detect self IP — proxy requests may appear as duplicates in GIN logs")

# ── Start ────────────────────────────────────────────────────────
if __name__ == '__main__':
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        history = load_history()
        for r in history.get("requests", [])[-2000:]:
            seen_entries.add(entry_hash(r))
        print(f"[DASHBOARD] Loaded {len(seen_entries)} existing entry hashes for dedup")
    except:
        pass

    detect_self_ip()

    # Start background poller
    threading.Thread(target=poll_loop, daemon=True).start()

    # Start proxy on port 11434 in background thread
    def run_proxy():
        print(f"[PROXY] Ollama API Proxy starting on port {PROXY_PORT} (waitress, {PROXY_THREADS} threads)", flush=True)
        print(f"[PROXY] Forwarding to: {OLLAMA_URL}", flush=True)
        print(f"[PROXY] Timeout: {PROXY_TIMEOUT}s", flush=True)
        if NEMO_GUARDRAILS_URL:
            print(f"[PROXY] Nemo Guardrails: enabled ({NEMO_GUARDRAILS_URL})", flush=True)
            print(f"[PROXY] Nemo Guardrails timeout: {NEMO_GUARDRAILS_TIMEOUT}s (fail_closed={NEMO_GUARDRAILS_FAIL_CLOSED})", flush=True)
        else:
            print("[PROXY] Nemo Guardrails: disabled (set NEMO_GUARDRAILS_URL to enable)", flush=True)
        try:
            # channel_timeout must cover slow model loads where the stream
            # produces no bytes for minutes before the first token
            serve(proxy_app, host='0.0.0.0', port=PROXY_PORT,
                  threads=PROXY_THREADS,
                  channel_timeout=max(PROXY_TIMEOUT, 300))
        except Exception as e:
            print(f"[PROXY ERROR] {e}", flush=True)

    threading.Thread(target=run_proxy, daemon=True).start()

    # Start dashboard on port 8088
    print(f"[DASHBOARD] Ollama Monitor v1.2.2 starting on port 8088 (waitress, {DASHBOARD_THREADS} threads)")
    print(f"[DASHBOARD] Monitoring: {OLLAMA_URL}")
    print(f"[DASHBOARD] Container: {OLLAMA_CONTAINER}")
    print(f"[DASHBOARD] History: {HISTORY_FILE}")
    print(f"[DASHBOARD] Proxy: port {PROXY_PORT} → {OLLAMA_URL}")
    if not DASHBOARD_PASSWORD:
        print("[DASHBOARD] WARNING: DASHBOARD_PASSWORD is not set. Anyone who can reach port 8088 "
              "can use the dashboard, change its settings and read logged prompts.")
    serve(app, host='0.0.0.0', port=8088, threads=DASHBOARD_THREADS)
