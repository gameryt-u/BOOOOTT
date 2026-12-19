"""Reusable helpers: formatting, validation and async subprocess execution."""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from .constants import STATUS_META

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------
def utcnow() -> datetime:
    return datetime.now(UTC)


def now_iso() -> str:
    return utcnow().isoformat(timespec="seconds")


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        text = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def discord_timestamp(dt: datetime | str | None, style: str = "R") -> str:
    """Return a Discord relative timestamp tag (e.g. ``<t:...:R>``)."""

    parsed = parse_iso(dt) if not isinstance(dt, datetime) else dt
    if parsed is None:
        return "—"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return f"<t:{int(parsed.timestamp())}:{style}>"


def format_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "—"
    seconds = int(max(0, seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes and not days:
        parts.append(f"{minutes}m")
    if secs and not days and not hours:
        parts.append(f"{secs}s")
    return " ".join(parts) or "0s"


def format_uptime(seconds: float | int) -> str:
    return format_duration(seconds)


# ---------------------------------------------------------------------------
# Number / resource formatting
# ---------------------------------------------------------------------------
def format_bytes(value: float | int | None) -> str:
    if value is None:
        return "—"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(size) < 1024.0 or unit == "PiB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} PiB"


def format_mb(mb: float | int | None) -> str:
    if mb is None:
        return "—"
    mb = float(mb)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.0f} MB"


def format_gb(gb: float | int | None) -> str:
    if gb is None:
        return "—"
    return f"{float(gb):.0f} GB"


def percent(used: float | int | None, total: float | int | None) -> float:
    if not total:
        return 0.0
    try:
        return max(0.0, min(100.0, (float(used) / float(total)) * 100.0))
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def progress_bar(value: float, length: int = 12, filled: str = "█", empty: str = "░") -> str:
    try:
        pct = max(0.0, min(100.0, float(value)))
    except (TypeError, ValueError):
        pct = 0.0
    count = int(round((pct / 100.0) * length))
    count = max(0, min(length, count))
    return f"{filled * count}{empty * (length - count)}"


def sparkline(values: Sequence[float | int | None], width: int = 24) -> str:
    """Render a compact Unicode sparkline for a numeric series."""

    blocks = "▁▂▃▄▅▆▇█"
    data: list[float] = []
    for value in values:
        try:
            data.append(float(value))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    if not data:
        return "—"
    width = max(1, int(width))
    if len(data) > width:
        bucket = len(data) / width
        reduced: list[float] = []
        for index in range(width):
            start = int(index * bucket)
            end = max(start + 1, int((index + 1) * bucket))
            chunk = data[start:end] or [data[min(start, len(data) - 1)]]
            reduced.append(sum(chunk) / len(chunk))
        data = reduced
    low = min(data)
    high = max(data)
    if high <= low:
        return blocks[0] * len(data)
    span = high - low
    return "".join(blocks[min(7, max(0, int(round((value - low) / span * 7))))] for value in data)


def usage_line(label: str, used: float, total: float, fmt: Callable[[float], str] | None = None) -> str:
    pct = percent(used, total)
    fmt = fmt or (lambda v: f"{v:.1f}")
    return (
        f"`{progress_bar(pct, 14)}` **{pct:.1f}%**\n"
        f"-# {label}: {fmt(used)} / {fmt(total)}"
    )


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
def truncate(text: str | None, limit: int, suffix: str = "…") -> str:
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(suffix))] + suffix


def code_block(text: str | None, language: str = "") -> str:
    body = (text or "").replace("```", "'''")
    return f"```{language}\n{body}\n```"


def short_id(value: str, length: int = 8) -> str:
    return (value or "")[:length]


def status_badge(status: str | None) -> str:
    meta = STATUS_META.get((status or "unknown").lower(), STATUS_META["unknown"])
    return f"{meta['emoji']} {meta['label']}"


def status_color(status: str | None) -> int:
    meta = STATUS_META.get((status or "unknown").lower(), STATUS_META["unknown"])
    return int(meta["color"])  # type: ignore[arg-type]


def chunked(items: Sequence[T], size: int) -> list[list[T]]:
    if size <= 0:
        return [list(items)]
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


def paginate(items: Sequence[T], page: int, per_page: int) -> tuple[list[T], int, int]:
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    start = (page - 1) * per_page
    return list(items[start : start + per_page]), page, total_pages


# ---------------------------------------------------------------------------
# Validation / parsing
# ---------------------------------------------------------------------------
_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,18}[a-z0-9])?$")
_MEMORY_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?i?b?)?\s*$", re.IGNORECASE)
_SSH_KEY_RE = re.compile(
    r"^(ssh-(?:rsa|ed25519|dss)|ecdsa-sha2-nistp(?:256|384|521)|"
    r"sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)"
    r"\s+[A-Za-z0-9+/=]+(?:\s+[^\r\n]{0,128})?$"
)


def sanitize_name(value: str | None) -> str | None:
    """Validate an optional human friendly container suffix."""

    if value is None:
        return None
    cleaned = re.sub(r"\s+", "-", value.strip().lower())
    cleaned = re.sub(r"[^a-z0-9-]", "", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    if not cleaned:
        return None
    if len(cleaned) > 20:
        cleaned = cleaned[:20].rstrip("-")
    if not _NAME_RE.match(cleaned):
        return None
    return cleaned


def generate_instance_id() -> str:
    return secrets.token_hex(3)  # 6 hex characters


def generate_password(length: int = 20) -> str:
    upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lower = "abcdefghijkmnopqrstuvwxyz"
    digits = "23456789"
    symbols = "!@#%+=-_"
    alphabet = upper + lower + digits + symbols
    while True:
        pwd = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(c in upper for c in pwd)
            and any(c in lower for c in pwd)
            and any(c in digits for c in pwd)
            and any(c in symbols for c in pwd)
        ):
            return pwd


def validate_ssh_key(key: str | None) -> str | None:
    if not key:
        return None
    raw = key.strip()
    if "\n" in raw or "\r" in raw or len(raw) > 4096:
        return None
    if not _SSH_KEY_RE.match(raw):
        return None
    return raw


def parse_memory_mb(value: str | int | float | None) -> int | None:
    """Parse values such as ``512m``, ``2g``, ``1024`` into MiB."""

    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    match = _MEMORY_RE.match(text)
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "m").lower()
    if unit in {"b", ""}:
        mb = number / (1024 * 1024)
    elif unit in {"k", "kb", "kib"}:
        mb = number / 1024
    elif unit in {"m", "mb", "mib"}:
        mb = number
    elif unit in {"g", "gb", "gib"}:
        mb = number * 1024
    elif unit in {"t", "tb", "tib"}:
        mb = number * 1024 * 1024
    else:
        return None
    return int(round(mb))


def parse_cpu(value: str | int | float | None) -> int | None:
    if value is None:
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def parse_positive_int(value: str | int | None) -> int | None:
    if value is None:
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number


def clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, value))


# ---------------------------------------------------------------------------
# Async subprocess helpers
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration: float
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def combined(self) -> str:
        return "\n".join(part for part in (self.stdout.strip(), self.stderr.strip()) if part).strip()

    def tail(self, limit: int = 1200) -> str:
        text = self.combined()
        if len(text) <= limit:
            return text
        return "…" + text[-limit:]


async def run_command(
    argv: Sequence[str],
    *,
    input_data: bytes | str | None = None,
    timeout: float | None = 60.0,
    label: str | None = None,
) -> CommandResult:
    """Run a command without a shell and capture its output safely."""

    args = tuple(str(a) for a in argv)
    started = time.monotonic()
    if isinstance(input_data, str):
        input_bytes = input_data.encode("utf-8")
    else:
        input_bytes = input_data

    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE if input_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        return CommandResult(args, 127, "", f"command not found: {args[0] if args else ''} ({exc})", time.monotonic() - started)
    except PermissionError as exc:
        return CommandResult(args, 126, "", f"permission denied: {args[0] if args else ''} ({exc})", time.monotonic() - started)
    except Exception as exc:  # pragma: no cover - defensive
        return CommandResult(args, 1, "", f"failed to launch command: {exc}", time.monotonic() - started)

    timed_out = False
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(input=input_bytes), timeout=timeout)
        rc = int(proc.returncode or 0)
    except TimeoutError:
        timed_out = True
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            out_b, err_b = await proc.communicate()
        except Exception:
            out_b, err_b = b"", b""
        rc = 124

    stdout = (out_b or b"").decode("utf-8", errors="replace")
    stderr = (err_b or b"").decode("utf-8", errors="replace")
    if timed_out and not stderr:
        stderr = f"command timed out after {timeout}s"
    duration = time.monotonic() - started
    _ = label  # reserved for future structured logging
    return CommandResult(args, rc, stdout, stderr, duration, timed_out)


async def run_command_with_progress(
    argv: Sequence[str],
    *,
    timeout: float | None = 900.0,
    tick: float = 5.0,
    progress: Callable[[float], Awaitable[None] | None] | None = None,
    input_data: bytes | str | None = None,
) -> CommandResult:
    """Run a long command and call ``progress(elapsed_seconds)`` periodically."""

    args = tuple(str(a) for a in argv)
    started = time.monotonic()
    if isinstance(input_data, str):
        input_bytes = input_data.encode("utf-8")
    else:
        input_bytes = input_data

    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE if input_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        return CommandResult(args, 127, "", f"command not found: {args[0] if args else ''} ({exc})", 0.0)
    except Exception as exc:  # pragma: no cover - defensive
        return CommandResult(args, 1, "", f"failed to launch command: {exc}", 0.0)

    finished = asyncio.Event()

    async def ticker() -> None:
        if progress is None:
            return
        while not finished.is_set():
            try:
                await asyncio.wait_for(finished.wait(), timeout=tick)
            except TimeoutError:
                pass
            if finished.is_set():
                break
            elapsed = time.monotonic() - started
            try:
                result = progress(elapsed)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                pass

    ticker_task = asyncio.create_task(ticker()) if progress is not None else None
    timed_out = False
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(input=input_bytes), timeout=timeout)
        rc = int(proc.returncode or 0)
    except TimeoutError:
        timed_out = True
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            out_b, err_b = await proc.communicate()
        except Exception:
            out_b, err_b = b"", b""
        rc = 124
    finally:
        finished.set()
        if ticker_task is not None:
            ticker_task.cancel()
            try:
                await ticker_task
            except (asyncio.CancelledError, Exception):
                pass

    stdout = (out_b or b"").decode("utf-8", errors="replace")
    stderr = (err_b or b"").decode("utf-8", errors="replace")
    if timed_out and not stderr:
        stderr = f"command timed out after {timeout}s"
    return CommandResult(args, rc, stdout, stderr, time.monotonic() - started, timed_out)


def parse_lxc_human_bytes(text: str | None) -> int:
    """Parse sizes printed by ``lxc-info`` (e.g. ``12.50 MiB``)."""

    if not text:
        return 0
    match = re.match(r"^\s*([\d.]+)\s*([A-Za-z]*)\s*$", text)
    if not match:
        return 0
    number = float(match.group(1))
    unit = (match.group(2) or "B").lower()
    factors = {
        "b": 1,
        "bytes": 1,
        "byte": 1,
        "kib": 1024,
        "kb": 1000,
        "mib": 1024**2,
        "mb": 1000**2,
        "gib": 1024**3,
        "gb": 1000**3,
        "tib": 1024**4,
        "tb": 1000**4,
    }
    return int(number * factors.get(unit, 1))


def parse_lxc_seconds(text: str | None) -> float:
    if not text:
        return 0.0
    match = re.match(r"^\s*([\d.]+)", text)
    return float(match.group(1)) if match else 0.0


def human_list(items: Iterable[str], empty: str = "None") -> str:
    values = [str(i) for i in items if i]
    return ", ".join(values) if values else empty


def relative_time(value: datetime | str | None) -> str:
    dt = parse_iso(value) if not isinstance(value, datetime) else value
    if dt is None:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    delta = dt - utcnow()
    seconds = delta.total_seconds()
    if abs(seconds) < 60:
        return "just now" if seconds <= 0 else "in a few seconds"
    if seconds < 0:
        return f"{format_duration(-seconds)} ago"
    return f"in {format_duration(seconds)}"


def expiry_status(expires_at: datetime | str | None) -> str:
    dt = parse_iso(expires_at) if not isinstance(expires_at, datetime) else expires_at
    if dt is None:
        return "♾️ Never"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    delta = (dt - utcnow()).total_seconds()
    stamp = discord_timestamp(dt, "R")
    if delta <= 0:
        return f"⚠️ Expired {stamp}"
    return f"{stamp}"


def add_days(days: int, base: datetime | None = None) -> datetime:
    return (base or utcnow()) + timedelta(days=days)
