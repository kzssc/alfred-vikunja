#!/usr/bin/env python3
"""Vikunja Alfred workflow backend. Subcommands are invoked by Info.plist objects."""
import calendar
import difflib
import glob
import html
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone

TIMEOUT = 8
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTH_NAMES = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


class ConfigError(Exception):
    pass


class ApiError(Exception):
    pass


class NetworkError(ApiError):
    """Server unreachable, timed out, or answering 5xx: worth retrying later."""


# ---------------------------------------------------------------------------
# Config / env

def env(name, default=""):
    return os.environ.get(name, default) or default


LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


def api_base():
    url = env("VIKUNJA_URL").strip()
    if not url:
        raise ConfigError(
            "VIKUNJA_URL is not set. Open this workflow's configuration in "
            "Alfred Preferences and fill in VIKUNJA_URL and VIKUNJA_API_TOKEN."
        )
    if "://" not in url:
        url = "https://" + url
    url = url.rstrip("/")

    scheme, _, rest = url.partition("://")
    scheme = scheme.lower()
    host = rest.split("/", 1)[0].split(":", 1)[0].lower()
    if scheme not in ("https", "http"):
        raise ConfigError(
            f"VIKUNJA_URL uses '{scheme}://', which is not supported. Use https:// "
            "(or http:// for localhost)."
        )
    if scheme == "http" and host not in LOOPBACK_HOSTS:
        raise ConfigError(
            "VIKUNJA_URL uses http://, which would send your API token "
            "unencrypted over the network. Use https:// instead (http:// is "
            "only allowed for localhost)."
        )

    if url.endswith("/api/v1"):
        return url
    return url + "/api/v1"


def web_base():
    return api_base()[: -len("/api/v1")]


def api_token():
    token = env("VIKUNJA_API_TOKEN").strip()
    if not token:
        raise ConfigError(
            "VIKUNJA_API_TOKEN is not set. Create a token in Vikunja under "
            "Settings > API Tokens, then add it to this workflow's configuration."
        )
    return token


def redact(text):
    """Strip the live API token (and any 'Bearer ...' credential) out of text
    before it reaches Alfred's UI or stdout, in case a future error path ever
    stringifies something that contains it."""
    text = str(text)
    token = env("VIKUNJA_API_TOKEN").strip()
    if token:
        text = text.replace(token, "[REDACTED]")
    return re.sub(r"Bearer\s+\S+", "Bearer [REDACTED]", text)


def cache_dir():
    d = env("alfred_workflow_cache") or os.path.join(env("TMPDIR", "/tmp"), "vikunja-alfred-cache")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def cache_ttl():
    try:
        return max(5, int(env("VIKUNJA_CACHE_TTL", "60")))
    except ValueError:
        return 60


def normalize_range(val):
    if not val:
        return None
    val = val.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    if val in ("today", "todays", "day"):
        return "today"
    if val in ("tomorrow", "tmrw", "tmw"):
        return "tomorrow"
    if val in ("week", "thisweek", "currentweek"):
        return "week"
    if val in ("all", "any", "everything"):
        return "all"

    # Match d/w/m/y patterns (e.g. 7d, 8d, 1w, 2w, 3m, 6m, 1y)
    m_days = re.match(r"^(\d+)(?:d|days?)$", val)
    if m_days:
        return f"{m_days.group(1)}d"

    m_weeks = re.match(r"^(\d+)(?:w|weeks?)$", val)
    if m_weeks:
        return f"{m_weeks.group(1)}w"

    m_months = re.match(r"^(\d+)(?:m|months?|mons?)$", val)
    if m_months:
        return f"{m_months.group(1)}m"

    m_years = re.match(r"^(\d+)(?:y|years?|yrs?)$", val)
    if m_years:
        return f"{m_years.group(1)}y"

    return None


def configured_range():
    raw = env("VIKUNJA_RANGE", "today")
    norm = normalize_range(raw)
    return norm if norm else "today"


def local_timezone_name():
    try:
        link = os.readlink("/etc/localtime")
        idx = link.find("zoneinfo/")
        if idx != -1:
            return link[idx + len("zoneinfo/"):]
    except OSError:
        pass
    return "UTC"


# ---------------------------------------------------------------------------
# HTTP

def _api_call(method, path, body=None, query=None):
    """Perform one API call and return (parsed_json_or_None, response_headers)."""
    url = api_base() + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    data = None
    headers = {
        "Authorization": "Bearer " + api_token(),
        "Accept": "application/json",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
            resp_headers = resp.headers
    except urllib.error.HTTPError as e:
        raw = e.read()
        text = raw.decode("utf-8", "replace").strip()
        try:
            msg = json.loads(raw).get("message", text)
        except (json.JSONDecodeError, AttributeError):
            msg = text
        detail = ""
        if e.code >= 500:
            # A 5xx message is usually a bare "Internal Server Error"; the raw body and
            # the request payload are what a server-side bug report needs.
            if text and text != msg:
                detail += f" | response: {text[:500]}"
            if body is not None:
                detail += f" | payload: {json.dumps(body, ensure_ascii=False)[:500]}"
        err = NetworkError if e.code >= 500 else ApiError
        raise err(f"{method} {path} -> {e.code}: {msg}{detail}") from None
    except urllib.error.URLError as e:
        raise NetworkError(f"Could not reach {api_base()}: {e.reason}") from None
    except socket.timeout:
        raise NetworkError(f"Vikunja did not respond within {TIMEOUT} s ({api_base()})") from None
    return (json.loads(raw) if raw else None), resp_headers


def api_request(method, path, body=None, query=None):
    return _api_call(method, path, body=body, query=query)[0]


MAX_PAGES = 20


def api_request_all(path, query=None):
    """GET every page of a list endpoint. The server caps per_page (Vikunja
    defaults to 50), so one request silently truncates larger lists."""
    items = []
    page, total_pages = 1, 1
    while page <= min(total_pages, MAX_PAGES):
        data, headers = _api_call("GET", path, query={**(query or {}), "page": str(page)})
        items.extend(data or [])
        try:
            total_pages = int(headers.get("x-pagination-total-pages", 1))
        except (TypeError, ValueError):
            total_pages = 1
        page += 1
    return items


# ---------------------------------------------------------------------------
# Caching

def cache_path(name):
    return os.path.join(cache_dir(), name)


def read_cache_entry(name):
    path = cache_path(name)
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None, True
    is_stale = (time.time() - st.st_mtime > cache_ttl())
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f), is_stale
    except (OSError, json.JSONDecodeError):
        return None, True


def read_cache(name):
    data, _ = read_cache_entry(name)
    return data


def write_cache(name, data):
    path = cache_path(name)
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def trigger_bg_refresh(target, *args):
    lock_name = f".lock_{target}" + (f"_{'_'.join(args)}" if args else "")
    lock_file = cache_path(lock_name)
    now = time.time()
    try:
        st = os.stat(lock_file)
        if now - st.st_mtime < 15:
            return
    except FileNotFoundError:
        pass

    try:
        with open(lock_file, "w") as f:
            f.write(str(now))
    except OSError:
        pass

    cmd = [sys.executable, os.path.abspath(__file__), "bg-refresh", target, *args]
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


PENDING_NOTIFY_INTERVAL = 30 * 60


def notify_pending():
    """Tell the user that saved-offline tasks are still waiting, now that Vikunja answered.

    Runs after a successful background refresh, and at most once per PENDING_NOTIFY_INTERVAL so
    keystroke-driven refreshes don't repeat it. It only notifies: retrying stays manual, since
    a request that timed out may still have reached the server and would then create a duplicate.
    """
    count = len(load_pending())
    if not count:
        return
    marker = cache_path(".pending_notified")
    try:
        if time.time() - os.stat(marker).st_mtime < PENDING_NOTIFY_INTERVAL:
            return
    except FileNotFoundError:
        pass
    noun = "task" if count == 1 else "tasks"
    message = f"{count} unsent {noun} saved while offline. Open v to retry."
    try:
        with open(marker, "w") as f:
            f.write(str(time.time()))
        subprocess.run(
            ["osascript", "-e", f"display notification {json.dumps(message)} with title \"Vikunja\""],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def cmd_bg_refresh(*args):
    if not args:
        return
    target = args[0]
    target_args = args[1:]
    lock_name = f".lock_{target}" + (f"_{'_'.join(target_args)}" if target_args else "")
    lock_file = cache_path(lock_name)
    try:
        if target == "tasks":
            range_key = target_args[0] if target_args else "today"
            fetch_tasks(range_key, force=True, allow_bg=False)
        elif target == "projects":
            fetch_projects(force=True, allow_bg=False)
        elif target == "user":
            fetch_user(force=True, allow_bg=False)
        elif target == "scope-tasks":
            if target_args:
                fetch_scope_tasks(target_args[0], force=True, allow_bg=False)
        elif target == "project-detail":
            if target_args:
                fetch_project_detail(target_args[0], force=True, allow_bg=False)
        elif target == "all":
            range_key = configured_range()
            fetch_tasks(range_key, force=True, allow_bg=False)
            fetch_projects(force=True, allow_bg=False)
            fetch_user(force=True, allow_bg=False)
        notify_pending()
    except Exception:
        pass
    finally:
        try:
            if os.path.exists(lock_file):
                os.remove(lock_file)
        except OSError:
            pass


def optimistic_remove_task(task_id):
    try:
        tid = int(task_id)
    except (ValueError, TypeError):
        return
    for pattern in ("tasks_*.json", "scope_tasks_*.json"):
        for path in glob.glob(cache_path(pattern)):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    tasks = json.load(f)
                if isinstance(tasks, list):
                    new_tasks = [t for t in tasks if t.get("id") != tid]
                    if len(new_tasks) != len(tasks):
                        write_cache(os.path.basename(path), new_tasks)
            except Exception:
                pass


def optimistic_update_task(task_id, new_due_str):
    try:
        tid = int(task_id)
    except (ValueError, TypeError):
        return
    for pattern in ("tasks_*.json", "scope_tasks_*.json"):
        for path in glob.glob(cache_path(pattern)):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    tasks = json.load(f)
                if isinstance(tasks, list):
                    updated = False
                    for t in tasks:
                        if t.get("id") == tid:
                            if new_due_str == "CLEAR":
                                t["due_date"] = "0001-01-01T00:00:00Z"
                            else:
                                t["due_date"] = new_due_str
                            updated = True
                    if updated:
                        write_cache(os.path.basename(path), tasks)
            except Exception:
                pass


def optimistic_add_task(task):
    if not isinstance(task, dict) or "id" not in task:
        return
    tid = task["id"]
    for pattern in ("tasks_*.json", "scope_tasks_*.json"):
        for path in glob.glob(cache_path(pattern)):
            scope = re.fullmatch(r"scope_tasks_(-?\d+)\.json", os.path.basename(path))
            if scope and int(scope.group(1)) != task.get("project_id"):
                continue  # another project, or a saved filter we can't evaluate locally
            try:
                with open(path, "r", encoding="utf-8") as f:
                    tasks = json.load(f)
                if isinstance(tasks, list):
                    tasks = [t for t in tasks if t.get("id") != tid]
                    tasks.insert(0, task)
                    write_cache(os.path.basename(path), tasks)
            except Exception:
                pass


def invalidate_cache(*names):
    for name in names:
        try:
            os.remove(cache_path(name))
        except FileNotFoundError:
            pass


def invalidate_task_caches():
    for path in glob.glob(cache_path("tasks_*.json")):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
    for path in glob.glob(cache_path("scope_tasks_*.json")):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# Data fetch (cached)

def fetch_projects(force=False, allow_bg=True):
    if not force:
        cached, is_stale = read_cache_entry("projects.json")
        if cached is not None:
            if is_stale and allow_bg:
                trigger_bg_refresh("projects")
            return cached
    projects = api_request_all("/projects", query={"per_page": "250"})
    write_cache("projects.json", projects)
    return projects


NO_COLOR = "9a9a9a"

ICON_FONT = b"AvenirNext-Bold"
_CG = None


def _coregraphics():
    """CoreGraphics through ctypes (macOS only), or None when it can't be loaded."""
    global _CG
    if _CG is None:
        try:
            import ctypes as C
            cg = C.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            ptr, dbl = C.c_void_p, C.c_double
            cg.CGColorSpaceCreateDeviceGray.restype = ptr
            cg.CGBitmapContextCreate.restype = ptr
            cg.CGBitmapContextCreate.argtypes = [ptr, C.c_size_t, C.c_size_t, C.c_size_t, C.c_size_t, ptr, C.c_uint32]
            cg.CGContextSetGrayFillColor.argtypes = [ptr, dbl, dbl]
            cg.CGContextSelectFont.argtypes = [ptr, C.c_char_p, dbl, C.c_int]
            cg.CGContextSetTextDrawingMode.argtypes = [ptr, C.c_int]
            cg.CGContextSetTextPosition.argtypes = [ptr, dbl, dbl]
            cg.CGContextShowText.argtypes = [ptr, C.c_char_p, C.c_size_t]
            cg.CGContextSetShouldSmoothFonts.argtypes = [ptr, C.c_bool]
            cg.CGContextRelease.argtypes = [ptr]
            cg.CGColorSpaceRelease.argtypes = [ptr]
            _CG = (C, cg)
        except Exception:  # noqa: BLE001 - icons are cosmetic; fall back to a plain disc
            _CG = False
    return _CG or None


def _text_mask(text, font_size, side):
    """Rasterise text white-on-black into a side x side grey bitmap; row 0 is the top."""
    C, cg = _coregraphics()
    buf = (C.c_ubyte * (side * side))()
    space = cg.CGColorSpaceCreateDeviceGray()
    ctx = cg.CGBitmapContextCreate(buf, side, side, 8, side, space, 0)
    try:
        cg.CGContextSetShouldSmoothFonts(ctx, False)
        cg.CGContextSetGrayFillColor(ctx, 1.0, 1.0)
        cg.CGContextSelectFont(ctx, ICON_FONT, font_size, 1)
        cg.CGContextSetTextDrawingMode(ctx, 0)
        cg.CGContextSetTextPosition(ctx, side * 0.25, side * 0.4)
        cg.CGContextShowText(ctx, text, len(text))
    finally:
        cg.CGContextRelease(ctx)
        cg.CGColorSpaceRelease(space)
    return bytes(buf)


def label_coverage(label, size):
    """{(x, y): 0..1} coverage of the label, sized for a disc of `size` px and centred in it."""
    if not label or _coregraphics() is None:
        return {}
    text = label.replace("-", "\u2013").encode("mac_roman")  # en dash reads better than a hyphen
    side = size * 2
    target_h, max_w = size * {1: 0.52, 2: 0.46}.get(len(label), 0.4), size * 0.7
    font_size = size * 0.7
    for _ in range(2):  # measure, then rescale once to the target height / width
        mask = _text_mask(text, font_size, side)
        rows = [y for y in range(side) if any(mask[y * side:(y + 1) * side])]
        if not rows:
            return {}
        cols = [x for x in range(side) if any(mask[y * side + x] for y in range(rows[0], rows[-1] + 1))]
        w, h = cols[-1] - cols[0] + 1, rows[-1] - rows[0] + 1
        scale = min(target_h / h, max_w / w)
        if abs(scale - 1) < 0.03:
            break
        font_size *= scale
    ox, oy = cols[0] - round((size - w) / 2), rows[0] - round((size - h) / 2)
    return {
        (x - ox, y - oy): mask[y * side + x] / 255
        for y in range(rows[0], rows[-1] + 1)
        for x in range(cols[0], cols[-1] + 1)
        if mask[y * side + x]
    }


def days_until_label(due_date_str):
    """Whole local calendar days from today to the due date ('-3' once overdue), or '' without one."""
    if not due_date_str or due_date_str.startswith("0001-01-01"):
        return ""
    try:
        due = parse_api_datetime(due_date_str)
    except ValueError:
        return ""
    days = (due.astimezone().date() - now_local().date()).days
    return str(max(-99, min(999, days)))


def project_icon(project, due_date_str=None):
    """Alfred icon dict: a disc in the project's colour (grey when it has none), with the days
    until the task is due written inside."""
    color = (project.get("hex_color") or "").lstrip("#").lower()
    if not re.fullmatch(r"[0-9a-f]{6}", color):
        color = NO_COLOR
    label = days_until_label(due_date_str)
    path = os.path.join(cache_dir(), f"project-disc3-{color}{'-' + label if label else ''}.png")
    if not os.path.exists(path):
        try:
            write_color_disc(path, tuple(int(color[i:i + 2], 16) for i in (0, 2, 4)), label)
        except OSError:
            return {}
    return {"icon": {"path": path}}


def write_color_disc(path, rgb, label="", size=128):
    """Write an anti-aliased disc with a centred label as a PNG (CoreGraphics rasterises the text)."""
    mid, radius = size / 2, size / 2 - 4
    luma = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    ink = (0, 0, 0) if luma > 150 else (255, 255, 255)

    ink_cover = label_coverage(label, size)

    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            d = ((x + 0.5 - mid) ** 2 + (y + 0.5 - mid) ** 2) ** 0.5
            alpha = max(0.0, min(1.0, radius - d + 0.5))
            c = ink_cover.get((x, y), 0.0)
            pixel = tuple(round(r + (k - r) * c) for r, k in zip(rgb, ink))
            row += bytes(pixel) + bytes([round(alpha * 255)])
        rows.append(bytes(row))

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "wb") as f:
        f.write(png)
    os.replace(tmp, path)


def project_map():
    return {p["id"]: p for p in fetch_projects()}


def fetch_tasks(range_key, force=False, allow_bg=True):
    norm = normalize_range(range_key) or "today"
    cache_name = f"tasks_{norm}.json"
    if not force:
        cached, is_stale = read_cache_entry(cache_name)
        if cached is not None:
            if is_stale and allow_bg:
                trigger_bg_refresh("tasks", norm)
            return cached
    tz = local_timezone_name()
    if norm == "all":
        filt = "done = false"
    else:
        end = range_end(norm)
        filt = f"done = false && due_date <= '{end.strftime('%Y-%m-%dT%H:%M:%S')}'"
    tasks = api_request_all(
        "/tasks",
        query={
            "filter": filt,
            "filter_timezone": tz,
            "sort_by": "due_date",
            "order_by": "asc",
            "per_page": "250",
        },
    )
    if norm != "all":
        tasks = [t for t in tasks if t.get("due_date", "0001-01-01T00:00:00Z") > "0001-01-01T00:00:01Z"]
    write_cache(cache_name, tasks)
    return tasks


def fetch_project_detail(project_id, force=False, allow_bg=True):
    cache_name = f"project_detail_{project_id}.json"
    if not force:
        cached, is_stale = read_cache_entry(cache_name)
        if cached is not None:
            if is_stale and allow_bg:
                trigger_bg_refresh("project-detail", str(project_id))
            return cached
    detail = api_request("GET", f"/projects/{project_id}")
    write_cache(cache_name, detail)
    return detail


def fetch_scope_tasks(scope_id, force=False, allow_bg=True):
    cache_name = f"scope_tasks_{scope_id}.json"
    if not force:
        cached, is_stale = read_cache_entry(cache_name)
        if cached is not None:
            if is_stale and allow_bg:
                trigger_bg_refresh("scope-tasks", str(scope_id))
            return cached
    detail = fetch_project_detail(scope_id, allow_bg=allow_bg)
    list_view = next((v for v in detail.get("views", []) if v.get("view_kind") == "list"), None)
    if list_view is None:
        return []
    tasks = api_request_all(
        f"/projects/{scope_id}/views/{list_view['id']}/tasks",
        query={"sort_by": "due_date", "order_by": "asc", "per_page": "100"},
    )
    tasks = [t for t in tasks if not t.get("done")]
    write_cache(cache_name, tasks)
    return tasks


def fetch_user(force=False, allow_bg=True):
    if not force:
        cached, is_stale = read_cache_entry("user.json")
        if cached is not None:
            if is_stale and allow_bg:
                trigger_bg_refresh("user")
            return cached
    user = api_request("GET", "/user")
    write_cache("user.json", user)
    return user


def fetch_task(task_id):
    return api_request("GET", f"/tasks/{task_id}")


def verify_task_write(task_id, checks):
    """Re-fetch a task after a write and confirm the server reflects the expected fields."""
    fresh = fetch_task(task_id)
    for field, expected in checks.items():
        actual = fresh.get(field)
        if actual != expected:
            raise ApiError(
                f"Task {task_id} update did not persist: expected {field}={expected!r}, "
                f"got {actual!r}. Check Vikunja directly."
            )
    return fresh


# ---------------------------------------------------------------------------
# Date helpers

def now_local():
    return datetime.now().astimezone()


def parse_api_datetime(s):
    """Parse a Vikunja timestamp: 'Z' or a numeric offset, with or without fractional
    seconds of any precision (Vikunja sends nanoseconds after completing a repeating task)."""
    s = s.strip().replace("Z", "+00:00")
    m = re.match(r"^(.*?T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", s)
    if m:
        frac = f".{m.group(2)[:6].ljust(6, '0')}" if m.group(2) else ""
        s = m.group(1) + frac + m.group(3)
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def range_end(range_key):
    norm = normalize_range(range_key) or "today"
    now = now_local()
    today_end = now.replace(hour=23, minute=59, second=59, microsecond=0)
    if norm == "today":
        return today_end
    if norm == "tomorrow":
        return today_end + timedelta(days=1)
    if norm == "week":
        days_left = 6 - now.weekday()  # Monday=0 .. Sunday=6
        return today_end + timedelta(days=days_left)

    m = re.match(r"^(\d+)([dwmy])$", norm)
    if m:
        num, unit = int(m.group(1)), m.group(2)
        if unit == "d":
            return today_end + timedelta(days=num)
        if unit == "w":
            return today_end + timedelta(days=num * 7)
        if unit == "m":
            return today_end + timedelta(days=num * 30)
        if unit == "y":
            return today_end + timedelta(days=num * 365)

    return today_end


def range_human_label(range_key):
    norm = normalize_range(range_key) or "today"
    if norm == "today":
        return "today"
    if norm == "tomorrow":
        return "tomorrow"
    if norm == "week":
        return "this week"
    if norm == "all":
        return "all open tasks"

    m = re.match(r"^(\d+)([dwmy])$", norm)
    if m:
        num, unit = int(m.group(1)), m.group(2)
        unit_names = {
            "d": ("day", "days"),
            "w": ("week", "weeks"),
            "m": ("month", "months"),
            "y": ("year", "years"),
        }
        singular, plural = unit_names.get(unit, ("unit", "units"))
        name = singular if num == 1 else plural
        return f"the next {num} {name}"

    return norm


def range_due_target(range_key):
    norm = normalize_range(range_key) or "today"
    now = now_local()
    today_evening = now.replace(hour=18, minute=0, second=0, microsecond=0)
    if norm == "today":
        return today_evening
    if norm == "tomorrow":
        return today_evening + timedelta(days=1)
    if norm == "week":
        days_left = 6 - now.weekday()
        return today_evening + timedelta(days=days_left)

    m = re.match(r"^(\d+)([dwmy])$", norm)
    if m:
        num, unit = int(m.group(1)), m.group(2)
        if unit == "d":
            return today_evening + timedelta(days=num)
        if unit == "w":
            return today_evening + timedelta(days=num * 7)
        if unit == "m":
            return today_evening + timedelta(days=num * 30)
        if unit == "y":
            return today_evening + timedelta(days=num * 365)

    return today_evening


_MERIDIEM_RE = re.compile(r"(\d)(?:\s*([ap])\.m\.?|\s+([ap])m\b|([ap])\b)", re.IGNORECASE)


def normalize_meridiem(text):
    """'2 pm', '2 p.m.', '2p.m.', '2p' -> '2pm' (and the same for am), so 12-hour times
    written any common way parse. A lone 'a'/'p' only counts when attached to the number."""
    return _MERIDIEM_RE.sub(lambda m: m.group(1) + (m.group(2) or m.group(3) or m.group(4)).lower() + "m", text)


def parse_time_component(time_str):
    """Parses strings like '5pm', '5 p.m.', '5:30pm', '17:00', '9am', 'noon', 'midnight'."""
    s = normalize_meridiem(time_str.strip().lower())
    if s in ("noon", "midday"):
        return (12, 0)
    if s in ("midnight",):
        return (23, 59)
    if s in ("morning",):
        return (9, 0)
    if s in ("afternoon",):
        return (14, 0)
    if s in ("evening",):
        return (19, 0)
    if s in ("tonight",):
        return (20, 0)

    # 12-hour format: 5pm, 5:30pm, 5.30pm, 11:45am, 9am
    m = re.match(r"^(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)$", s)
    if m:
        h = int(m.group(1))
        min_val = int(m.group(2)) if m.group(2) else 0
        meridiem = m.group(3)
        if meridiem == "pm" and h < 12:
            h += 12
        elif meridiem == "am" and h == 12:
            h = 0
        if 0 <= h <= 23 and 0 <= min_val <= 59:
            return (h, min_val)

    # 24-hour format: 17:00, 09:30, 14.30
    m = re.match(r"^(\d{1,2})[:.](\d{2})$", s)
    if m:
        h = int(m.group(1))
        min_val = int(m.group(2))
        if 0 <= h <= 23 and 0 <= min_val <= 59:
            return (h, min_val)

    return None


class DueRange(datetime):
    """A due datetime that also carries the end of a time window ('tomorrow 10-12').

    It is the start (used as the due date); `.end` is when the window ends. Arithmetic and
    astimezone() return plain datetimes, so read `.end` before converting.
    """
    end = None


def make_due_range(start, end):
    r = DueRange(start.year, start.month, start.day, start.hour, start.minute, tzinfo=start.tzinfo)
    r.end = end
    return r


_RANGE_PART = r"\d{1,2}(?:[:.]\d{2})?(?:am|pm)?"
TIME_RANGE_RE = re.compile(rf"^({_RANGE_PART})[-–—]({_RANGE_PART})$")


def _range_time(s, meridiem=None):
    if meridiem and not s.endswith(("am", "pm")):
        s += meridiem
    t = parse_time_component(s)
    if t is None and s.isdigit() and int(s) <= 23:
        t = (int(s), 0)
    return t


def parse_time_range(token):
    """'10-12', '10:30-12', '9am-1pm', '2-4pm', '22:00-01:00' -> ((h, m), (h, m)), else None.

    Bare hours are 24-hour. A start without am/pm borrows the end's ('2-4pm' is 14-16),
    unless that would put it after the end ('11-1pm' is 11am-1pm); an end without am/pm
    likewise follows the start ('2pm-4' is 14-16, '10am-2' is 10-14).
    """
    m = TIME_RANGE_RE.match(token)
    if not m:
        return None
    a, b = m.groups()
    end = _range_time(b)
    if end is None:
        return None
    has_a, has_b = a.endswith(("am", "pm")), b.endswith(("am", "pm"))
    if has_b and not has_a:
        start = _range_time(a, b[-2:])
        if start is not None and start > end:
            start = _range_time(a, "am" if b.endswith("pm") else "pm")
    else:
        start = _range_time(a)
    if start is None:
        return None
    if has_a and not has_b:
        # '2pm-4' is 14-16 and '10am-2' is 10-14: the end takes whichever half of the day
        # puts it after the start.
        same = _range_time(b, a[-2:])
        other = _range_time(b, "am" if a.endswith("pm") else "pm")
        end = same if same is not None and same > start else (other or end)
    return start, end


def parse_due_range(text_lower):
    """'<date> 10-12' (or a bare '10:00-12:00') -> DueRange, else None.

    A range with no date in front must show it's a time (':' or am/pm), so titles such as
    'Read chapters 1-2' keep their numbers.
    """
    text_lower = re.sub(r"(\d(?:am|pm)?)\s*(?:[-–—]|\s(?:to|until|till)\s)\s*(?=\d)", r"\1-", text_lower)
    tokens = text_lower.replace(" at ", " ").split()
    if not tokens:
        return None
    rng = parse_time_range(tokens[-1])
    if rng is None:
        return None
    (sh, sm), (eh, em) = rng
    date_text = " ".join(tokens[:-1])
    if not date_text and not re.search(r"[:.]|am|pm", tokens[-1]):
        return None
    start = parse_due_date(f"{date_text} {sh}:{sm:02d}".strip())
    if not isinstance(start, datetime):
        return None
    end = start.replace(hour=eh, minute=em)
    if end <= start:
        end += timedelta(days=1)  # '22-1' ends after midnight
    return make_due_range(start, end)


def due_preview(dt):
    """friendly_date, plus the end of a time window: 'Tomorrow 10:00–12:00'."""
    label = friendly_date(dt)
    end = getattr(dt, "end", None)
    if end is not None:
        same_day = end.astimezone().date() == dt.astimezone().date()
        label += "–" + (end.astimezone().strftime("%H:%M") if same_day else friendly_date(end))
    return label


def due_variables(dt):
    """Alfred variables carrying a parsed due date (and the end of its time window) to dispatch."""
    out = {"new_due": dt.isoformat()}
    if getattr(dt, "end", None) is not None:
        out["new_end"] = dt.end.isoformat()
    return out


def parse_relative_duration(text):
    """
    Parses relative duration expressions like:
    - 'in 9 hours', '9hours', '9h', '+9h', 'in 9 hrs'
    - 'in 30 mins', '30m', '+30m', 'in 30 minutes'
    - 'in 2 hours 30 mins', '2h30m', '1h 45min'
    - 'in 3 days', '3d', '+3d'
    - 'in 2 weeks', '2w'
    - 'in 1 month', '3m'
    - 'in 1 year', '1y'
    """
    s = text.strip().lower()
    if s.startswith("in "):
        s = s[3:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()

    now = now_local()

    # Composite hours + minutes: 2h30m, 2h 30min, 1 hour 45 minutes
    m_hm = re.match(r"^(\d+)\s*(?:h|hrs?|hours?)\s*(?:and\s*)?(\d+)\s*(?:m|mins?|minutes?)$", s)
    if m_hm:
        hrs = int(m_hm.group(1))
        mins = int(m_hm.group(2))
        return now + timedelta(hours=hrs, minutes=mins)

    # Single hours: 9h, 9 hours, 9 hrs, 1.5h
    m_h = re.match(r"^(\d+(?:\.\d+)?)\s*(?:h|hrs?|hours?)$", s)
    if m_h:
        hrs = float(m_h.group(1))
        return now + timedelta(hours=hrs)

    # Single minutes: 30m, 30 mins, 45 minutes
    m_min = re.match(r"^(\d+)\s*(?:m|mins?|minutes?)$", s)
    if m_min:
        mins = int(m_min.group(1))
        return now + timedelta(minutes=mins)

    # Single days: 3d, 3 days, 3 day
    m_d = re.match(r"^(\d+)\s*(?:d|days?)$", s)
    if m_d:
        days = int(m_d.group(1))
        return now.replace(hour=18, minute=0, second=0, microsecond=0) + timedelta(days=days)

    # Single weeks: 2w, 2 weeks
    m_w = re.match(r"^(\d+)\s*(?:w|weeks?)$", s)
    if m_w:
        weeks = int(m_w.group(1))
        return now.replace(hour=18, minute=0, second=0, microsecond=0) + timedelta(days=weeks * 7)

    # Single months: 1m, 3 months
    m_m = re.match(r"^(\d+)\s*(?:m|months?|mons?)$", s)
    if m_m:
        months = int(m_m.group(1))
        return add_months(now.replace(hour=18, minute=0, second=0, microsecond=0), months)

    # Single years: 1y, 2 years
    m_y = re.match(r"^(\d+)\s*(?:y|years?|yrs?)$", s)
    if m_y:
        years = int(m_y.group(1))
        return add_months(now.replace(hour=18, minute=0, second=0, microsecond=0), years * 12)

    return None


def strip_ordinal(tok):
    m = re.match(r"^(\d{1,2})(?:st|nd|rd|th)$", tok)
    return m.group(1) if m else tok


def next_occurrence_year(month, day):
    """Year of the next occurrence of month/day on or after today."""
    now = now_local()
    try:
        if datetime(now.year, month, day).date() < now.date():
            return now.year + 1
    except ValueError:
        pass
    return now.year


def parse_month_name_date(tokens):
    """Parses 'June 12 [year]' or '12 June [year]' style dates (ordinals like '21st' allowed)."""
    if not tokens:
        return None
    if len(tokens) == 1 or (tokens[0] in MONTH_NAMES and not strip_ordinal(tokens[1]).isdigit()):
        # Bare month ("dec", "december 9am"): 1st of the next occurrence of that month.
        if tokens[0] not in MONTH_NAMES:
            return None
        now = now_local()
        month = MONTH_NAMES[tokens[0]]
        year = now.year if datetime(now.year, month, 1).date() >= now.date() else now.year + 1
        return datetime(year, month, 1).date(), tokens[1:]
    first, second = strip_ordinal(tokens[0]), strip_ordinal(tokens[1])

    if tokens[0] in MONTH_NAMES and second.isdigit():
        month, day = MONTH_NAMES[tokens[0]], int(second)
        rest = tokens[2:]
    elif first.isdigit() and tokens[1] in MONTH_NAMES:
        month, day = MONTH_NAMES[tokens[1]], int(first)
        rest = tokens[2:]
    else:
        return None

    year = next_occurrence_year(month, day)
    if rest and rest[0].isdigit() and len(rest[0]) in (2, 4):
        year = int(rest[0])
        if year < 100:
            year += 2000
        rest = rest[1:]

    try:
        return datetime(year, month, day).date(), rest
    except ValueError:
        return None


def parse_numeric_date(tokens):
    """Parses 'D/M[/Y]' dates, falling back to M/D when D/M is invalid (e.g. '12/25').

    Returns (date, remaining_tokens) or None.
    """
    m = re.match(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?$", tokens[0])
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    year = None
    if m.group(3):
        year = int(m.group(3))
        if year < 100:
            year += 2000
    for day, month in ((a, b), (b, a)):
        try:
            return datetime(year or next_occurrence_year(month, day), month, day).date(), tokens[1:]
        except ValueError:
            continue
    return None


def parse_due_date(text):
    """Best-effort parse of free text into a local datetime. Returns None if unparseable."""
    raw = text.strip()
    if not raw:
        return None
    raw = normalize_meridiem(raw)
    text_lower = raw.lower()
    for prefix in ("on ", "at "):
        if text_lower.startswith(prefix):
            raw = raw[len(prefix):].strip()
            text_lower = raw.lower()
            break
    now = now_local()

    if text_lower in ("none", "clear", "no date", "remove", "nodate"):
        return "CLEAR"

    # 0. Time window (e.g. "tomorrow 10-12", "fri 9am-1pm", "14:00-15:30")
    if re.search(r"\d(?:am|pm)?\s*(?:[-–—]|\s(?:to|until|till)\s)\s*\d", text_lower):
        rng = parse_due_range(text_lower)
        if rng is not None:
            return rng

    # 1. Relative duration (e.g. "in 9 hours", "30m", "2h30m", "+3d")
    rel_dt = parse_relative_duration(text_lower)
    if rel_dt is not None:
        return rel_dt

    # 2. Pure time of day (e.g. "5pm", "17:00", "9am", "noon", "midnight")
    time_comp = parse_time_component(text_lower)
    if time_comp is not None:
        h, m = time_comp
        target = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if target < now:
            target += timedelta(days=1)
        return target

    # 3. Keywords with optional time (e.g. "tomorrow 9am", "today 14:00", "friday 2pm", "tonight")
    tokens = text_lower.replace(" at ", " ").split()
    if tokens:
        target_date = None
        remaining_time_tokens = []

        if tokens[0] in ("today", "todays"):
            target_date = now.date()
            remaining_time_tokens = tokens[1:]
        elif tokens[0] in ("tomorrow", "tmrw", "tmw"):
            target_date = (now + timedelta(days=1)).date()
            remaining_time_tokens = tokens[1:]
        elif tokens[0] in ("tonight",):
            target_date = now.date()
            if len(tokens) > 1:
                remaining_time_tokens = tokens[1:]
            else:
                return now.replace(hour=20, minute=0, second=0, microsecond=0)
        elif tokens[0] in ("weekend", "thisweekend"):
            days_left = (5 - now.weekday()) % 7 or 7
            target_date = (now + timedelta(days=days_left)).date()
            remaining_time_tokens = tokens[1:]
        elif tokens[0] == "this" and len(tokens) > 1 and tokens[1] in ("week", "weekend"):
            if tokens[1] == "week":
                days_left = 6 - now.weekday()
                target_date = (now + timedelta(days=days_left)).date()
            else:
                days_left = (5 - now.weekday()) % 7 or 7
                target_date = (now + timedelta(days=days_left)).date()
            remaining_time_tokens = tokens[2:]
        elif tokens[0] == "next" and len(tokens) > 1 and tokens[1] == "month":
            target_date = add_months(now, 1).date().replace(day=1)
            remaining_time_tokens = tokens[2:]
        elif tokens[:3] == ["end", "of", "month"] or tokens[0] == "eom":
            target_date = now.date().replace(day=calendar.monthrange(now.year, now.month)[1])
            remaining_time_tokens = tokens[1:] if tokens[0] == "eom" else tokens[3:]
        elif re.match(r"^\d{1,2}(?:st|nd|rd|th)$", tokens[0]) or (
            tokens[0] == "the" and len(tokens) > 1 and re.match(r"^\d{1,2}(?:st|nd|rd|th)?$", tokens[1])
        ):
            # Bare day of month ("20th", "the 3rd"): its next occurrence, skipping months too short for it.
            skip = 1 if tokens[0] == "the" else 0
            day = int(strip_ordinal(tokens[skip]))
            for n in range(13):
                y, mo = divmod(now.year * 12 + now.month - 1 + n, 12)
                if day <= calendar.monthrange(y, mo + 1)[1] and datetime(y, mo + 1, day).date() >= now.date():
                    target_date = datetime(y, mo + 1, day).date()
                    break
            remaining_time_tokens = tokens[skip + 1:]
        elif tokens[0] == "next" and len(tokens) > 1:
            if tokens[1] in ("week",):
                days_left = (7 - now.weekday()) % 7 or 7
                target_date = (now + timedelta(days=days_left)).date()
                remaining_time_tokens = tokens[2:]
            else:
                for i, wd in enumerate(WEEKDAYS):
                    if wd.startswith(tokens[1]) and len(tokens[1]) >= 3:
                        days_left = ((i - now.weekday()) % 7 or 7) + 7
                        target_date = (now + timedelta(days=days_left)).date()
                        remaining_time_tokens = tokens[2:]
                        break
        elif tokens[0] in MONTH_NAMES or (len(tokens) > 1 and strip_ordinal(tokens[0]).isdigit() and tokens[1] in MONTH_NAMES):
            parsed = parse_month_name_date(tokens)
            if parsed is not None:
                target_date, remaining_time_tokens = parsed
        elif re.match(r"^\d{1,2}/\d{1,2}", tokens[0]):
            parsed = parse_numeric_date(tokens)
            if parsed is not None:
                target_date, remaining_time_tokens = parsed
        else:
            for i, wd in enumerate(WEEKDAYS):
                if wd.startswith(tokens[0]) and len(tokens[0]) >= 3:
                    days_left = (i - now.weekday()) % 7 or 7
                    target_date = (now + timedelta(days=days_left)).date()
                    remaining_time_tokens = tokens[1:]
                    break

        if target_date is not None:
            if remaining_time_tokens:
                time_str = " ".join(remaining_time_tokens)
                t_comp = parse_time_component(time_str)
                if t_comp is None and time_str.isdigit() and int(time_str) <= 23:
                    t_comp = (int(time_str), 0)  # bare hour after a date: "tomorrow 9"
                if t_comp is None:
                    # Trailing tokens didn't parse as a time - the input isn't a
                    # clean date expression, so don't silently drop them.
                    return None
                h, m = t_comp
                return datetime(target_date.year, target_date.month, target_date.day, h, m, tzinfo=now.tzinfo)
            return datetime(target_date.year, target_date.month, target_date.day, 18, 0, tzinfo=now.tzinfo)

    # 4. Standard explicit date formats
    for fmt in (
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %I:%M%p",
        "%Y-%m-%d %I%p",
        "%Y-%m-%d",
    ):
        try:
            parsed = datetime.strptime(raw, fmt)
            parsed = parsed.replace(
                year=parsed.year if parsed.year != 1900 else now.year,
                hour=parsed.hour if ":" in raw or "am" in text_lower or "pm" in text_lower else 18,
                minute=parsed.minute,
            )
            return parsed.replace(tzinfo=now.tzinfo)
        except ValueError:
            continue

    return None


# Vikunja repeat modes: 0 = add repeat_after to the due date, 1 = same day each calendar
# month (ignores repeat_after), 2 = add repeat_after to the completion date.
REPEAT_MODE_FIXED = 0
REPEAT_MODE_MONTHLY = 1
REPEAT_MODE_AFTER_DONE = 2


def add_months(dt, n):
    year, month = divmod(dt.year * 12 + dt.month - 1 + n, 12)
    month += 1
    return dt.replace(year=year, month=month, day=min(dt.day, calendar.monthrange(year, month)[1]))


_REPEAT_UNITS = {
    "d": "day", "day": "day", "days": "day",
    "w": "week", "week": "week", "weeks": "week",
    "m": "month", "month": "month", "months": "month",
    "y": "year", "yr": "year", "yrs": "year", "year": "year", "years": "year",
}


def parse_repeat(tokens, after_done=False):
    """Parses 'every wednesday [9am]', 'every 3 days [at 5pm]', 'every other week', 'every month'.

    Returns {"seconds", "mode", "first_due", "label"} or None. The first due date is the
    next matching weekday, or one interval from now for 'every N <unit>'; time defaults to 18:00.
    By default a repeat counts from the due date; after_done=True counts from completion instead.
    """
    toks = [t.lower() for t in tokens]
    if len(toks) < 2 or toks[0] != "every":
        return None
    rest = toks[1:]
    n, unit, weekday = 1, None, None

    if rest[0] == "other":
        n, rest = 2, rest[1:]
    elif rest[0].isdigit():
        n, rest = int(rest[0]), rest[1:]
    else:
        m = re.match(r"^(\d+)([a-z]+)$", rest[0])
        if m and m.group(2) in _REPEAT_UNITS:
            n, rest = int(m.group(1)), [m.group(2)] + rest[1:]
    if not rest or n < 1 or n > 1000:
        return None

    if rest[0] in _REPEAT_UNITS:
        unit = _REPEAT_UNITS[rest[0]]
    elif n == 1 and len(rest[0]) >= 3:
        for i, wd in enumerate(WEEKDAYS):
            if wd.startswith(rest[0]):
                weekday = i
                break
    if unit is None and weekday is None:
        return None

    time_toks = [t for t in rest[1:] if t != "at"]
    if time_toks:
        hm = parse_time_component(" ".join(time_toks))
        if hm is None:
            return None
    else:
        hm = (18, 0)

    now = now_local()
    base = now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    mode = REPEAT_MODE_AFTER_DONE if after_done else REPEAT_MODE_FIXED
    if weekday is not None:
        seconds = 7 * 86400
        first = base + timedelta(days=(weekday - now.weekday()) % 7)
        if first <= now:
            first += timedelta(days=7)
        label = f"Every {WEEKDAYS[weekday].capitalize()}"
    elif unit == "day":
        seconds, first = n * 86400, base + timedelta(days=n)
        label = "Every day" if n == 1 else f"Every {n} days"
    elif unit == "week":
        seconds, first = n * 7 * 86400, base + timedelta(days=7 * n)
        label = "Every week" if n == 1 else f"Every {n} weeks"
    elif unit == "month":
        # Calendar-month repeat only exists for one month; longer spans are 30-day multiples.
        seconds = n * 30 * 86400
        if n == 1 and not after_done:
            seconds, mode = 0, REPEAT_MODE_MONTHLY
        first = add_months(base, n)
        label = "Every month" if n == 1 else f"Every {n} months"
    else:
        seconds, first = n * 365 * 86400, add_months(base, 12 * n)
        label = "Every year" if n == 1 else f"Every {n} years"
    return {"seconds": seconds, "mode": mode, "first_due": first, "label": label}


def extract_repeat_from_title(title, after_done=False):
    """Pull a trailing 'every ...' expression out of a task title.

    Returns (title_without_it, repeat_dict_or_None, phrase). The title must keep at
    least one word before the expression.
    """
    tokens = title.split()
    for start in range(1, len(tokens)):
        if tokens[start].lower() != "every":
            continue
        rep = parse_repeat(tokens[start:], after_done=after_done)
        if rep is not None:
            return " ".join(tokens[:start]), rep, " ".join(tokens[start:])
    return title, None, ""


def relative_due_label(due_date_str):
    if not due_date_str or due_date_str.startswith("0001-01-01"):
        return "No due date"
    due = parse_api_datetime(due_date_str)
    due_local = due.astimezone()
    now = now_local()
    delta_days = (due_local.date() - now.date()).days
    time_part = due_local.strftime("%H:%M")
    if delta_days < 0:
        n = -delta_days
        return f"Overdue {n} day{'s' if n != 1 else ''} ({due_local.strftime('%b %d')})"
    if delta_days == 0:
        return f"Today {time_part}"
    if delta_days == 1:
        return f"Tomorrow {time_part}"
    if delta_days < 7:
        return due_local.strftime("%A") + f" {time_part}"
    return due_local.strftime("%b %d")


def friendly_date(dt):
    """'Today 18:00' / 'Tomorrow 09:00' / 'Friday, Dec 12 18:00' for a local datetime."""
    dt = dt.astimezone()
    days = (dt.date() - now_local().date()).days
    time_part = dt.strftime("%H:%M")
    if days == 0:
        return f"Today {time_part}"
    if days == 1:
        return f"Tomorrow {time_part}"
    if days == -1:
        return f"Yesterday {time_part}"
    return dt.strftime("%A, %b %d ") + time_part


def format_datetime_str(dt_str):
    if not dt_str or dt_str.startswith("0001-01-01"):
        return None
    try:
        dt = parse_api_datetime(dt_str)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return dt_str


def format_repeat(seconds, mode=0):
    if mode == 1:
        return "Every month"
    if not seconds:
        return None
    if seconds % 86400 == 0:
        days = seconds // 86400
        if days % 365 == 0:
            years = days // 365
            interval = "Every year" if years == 1 else f"Every {years} years"
        elif days % 30 == 0 and days >= 30 and days % 7 != 0:
            months = days // 30
            interval = "Every month" if months == 1 else f"Every {months} months"
        elif days % 7 == 0:
            weeks = days // 7
            interval = "Every week" if weeks == 1 else f"Every {weeks} weeks"
        elif days == 1:
            interval = "Every day"
        else:
            interval = f"Every {days} days"
    elif seconds % 3600 == 0:
        hours = seconds // 3600
        interval = "Every hour" if hours == 1 else f"Every {hours} hours"
    elif seconds % 60 == 0:
        minutes = seconds // 60
        interval = f"Every {minutes} minutes"
    else:
        interval = f"Every {seconds}s"

    if mode == 2:
        interval += " (after completion)"
    return interval


def task_details_text(t, project_title=""):
    lines = []
    title = str(t.get("title", ""))
    identifier = t.get("identifier")
    if identifier:
        lines.append(f"Title: {title} ({identifier})")
    else:
        lines.append(f"Title: {title}")

    if project_title:
        lines.append(f"Project: {project_title}")

    status = "Completed" if t.get("done") else "Open"
    percent = t.get("percent_done", 0)
    if percent and not t.get("done"):
        status += f" ({int(percent * 100 if percent <= 1 else percent)}%)"
    lines.append(f"Status: {status}")

    due_str = format_datetime_str(t.get("due_date"))
    if due_str:
        rel = relative_due_label(t.get("due_date"))
        lines.append(f"Due: {due_str} ({rel})")

    start_str = format_datetime_str(t.get("start_date"))
    if start_str:
        lines.append(f"Start: {start_str}")

    end_str = format_datetime_str(t.get("end_date"))
    if end_str:
        lines.append(f"End: {end_str}")

    rep = format_repeat(t.get("repeat_after", 0), t.get("repeat_mode", 0))
    if rep:
        lines.append(f"Repeat: {rep}")

    priority = t.get("priority", 0)
    if priority:
        p_names = {1: "Low", 2: "Medium", 3: "High", 4: "Urgent", 5: "DO NOW"}
        lines.append(f"Priority: {p_names.get(priority, str(priority))}")

    labels = [l.get("title") for l in t.get("labels") or [] if l.get("title")]
    if labels:
        lines.append(f"Labels: {', '.join(labels)}")

    assignees = [a.get("name", "").strip() or a.get("username", "") for a in t.get("assignees") or [] if a]
    assignees = [a for a in assignees if a]
    if assignees:
        lines.append(f"Assignees: {', '.join(assignees)}")

    task_id = t.get("id")
    if task_id:
        lines.append(f"URL: {web_base()}/tasks/{task_id}")

    desc = description_text(t.get("description"))
    if desc:
        lines.append(f"\nDescription:\n{desc}")

    return "\n".join(lines)


HTML_TAG_RE = re.compile(r"<[a-zA-Z/!][^>]*>")
HTML_LINK_RE = re.compile(r"<a\b[^>]*\bhref=[\"']([^\"']*)[\"'][^>]*>(.*?)</a>", re.I | re.S)


def description_text(desc):
    """Vikunja's rich-text (HTML) description as plain text for copying and Large Type.
    Plain-text descriptions (e.g. from Mail Drop) are returned as they are."""
    desc = (desc or "").strip()
    if not HTML_TAG_RE.search(desc):
        return desc

    def link(m):
        href, text = html.unescape(m.group(1)), HTML_TAG_RE.sub("", m.group(2)).strip()
        return href if not text or html.unescape(text) == href else f"{text} ({href})"

    text = HTML_LINK_RE.sub(link, desc)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<li\b[^>]*>", "\n• ", text, flags=re.I)
    text = re.sub(r"</(p|div|h[1-6]|blockquote|pre|ul|ol|tr)>", "\n", text, flags=re.I)
    text = html.unescape(HTML_TAG_RE.sub("", text))
    text = "\n".join(line.rstrip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---------------------------------------------------------------------------
# Alfred output

def alfred_output(items, cache_seconds=None):
    # Keep the workflow's own ordering: Alfred's usage knowledge would otherwise float often-used
    # rows to the top. Task rows also carry no uid, so older Alfred builds that ignore
    # skipknowledge have nothing to learn from.
    payload = {"items": items, "skipknowledge": True}
    if cache_seconds:
        payload["cache"] = {"seconds": cache_seconds, "loosereload": True}
    print(json.dumps(payload))


def error_item(message):
    return {
        "title": "Vikunja error",
        "subtitle": message,
        "valid": False,
        "icon": {"path": "icon.png"},
    }


def run_guarded(fn):
    try:
        fn()
    except (ConfigError, ApiError) as e:
        alfred_output([error_item(redact(e))])
    except Exception as e:  # noqa: BLE001 - last resort so Alfred always gets valid JSON
        alfred_output([error_item(redact(f"Unexpected error: {e}"))])


# ---------------------------------------------------------------------------
# Subcommands

_FULLWIDTH_ASCII_OFFSET = 0xFEE0


def normalize_fullwidth(text):
    """Convert full-width ASCII punctuation/letters/digits to normal ASCII.

    CJK input methods commonly substitute full-width forms for plain ASCII
    (e.g. '@' -> '＠'), which silently fails to match syntax like '@Project'
    with no error. Actual CJK characters (kanji/kana) sit outside this block
    and are left untouched.
    """
    if not text:
        return text
    chars = []
    for ch in text:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - _FULLWIDTH_ASCII_OFFSET))
        elif ch == "　":
            chars.append(" ")
        else:
            chars.append(ch)
    return "".join(chars)


# Zero-width space, ZWNJ, ZWJ, LRM, RLM, word joiner, BOM, soft hyphen.
_INVISIBLE_RE = re.compile("[\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\xad]")


def strip_invisible(text):
    """Remove invisible Unicode formatting characters (zero-width space/joiners,
    word joiner, BOM, directional marks, soft hyphen).

    Text copied from share sheets (e.g. social apps) sometimes carries these as
    line-wrap hints. Left in place, they can silently break whitespace-boundary
    parsing like '@Project' / '/Project' tag detection without being visible.
    This only ever deletes characters - it never inserts a space - so it can't
    turn part of a URL into a false tag match.
    """
    if not text:
        return text
    return _INVISIBLE_RE.sub("", text)


def normalize_query_text(text):
    return normalize_fullwidth(strip_invisible(text or ""))


def add_repeat_alternatives(items):
    """For each create row whose title has a trailing 'every ...' repeat, say how it will repeat
    and add a second row that repeats after completion instead of from the due date."""
    out = []
    for item in items:
        variables = item.get("variables") or {}
        if not item.get("uid", "").startswith("fallback-create") or variables.get("action") != "create":
            out.append(item)
            continue
        main, _ = split_notes(variables["new_title"])
        main = extract_project_tag(main)[0] or main  # a trailing '/project' would hide the repeat
        _, from_due, _ = extract_repeat_from_title(main)
        _, after_done, _ = extract_repeat_from_title(main, after_done=True)
        if from_due is None:
            out.append(item)
            continue
        from_label = format_repeat(from_due["seconds"], from_due["mode"])
        after_label = format_repeat(after_done["seconds"], after_done["mode"])
        out.append({**item, "subtitle": f"{item['subtitle']} · {from_label} from due date"})
        out.append(
            {
                **item,
                "uid": item["uid"] + "-after-done",
                "title": f"{item['title']} · repeat after completion",
                "subtitle": f"{after_label} · next due counts from when you complete it · ↩ to create",
                "variables": {**variables, "new_repeat_mode": "after_done"},
            }
        )
    return out


def add_create_preview(items):
    """On each create row, hide any '@tag'/'/tag' and '-- notes' from the row title, show the
    project the tag resolves to (or why it doesn't), and flag that notes will be attached."""
    out = []
    for item in items:
        variables = item.get("variables") or {}
        if not item.get("uid", "").startswith("fallback-create") or variables.get("action") != "create":
            out.append(item)
            continue
        main, notes = split_notes(variables["new_title"])
        bare, tag = extract_project_tag(main)
        auto, auto_problem = None, None
        if not tag and bare:
            try:
                auto = autofile_project(f"{bare}\n{notes or ''}")
            except ConfigError as e:
                auto_problem = str(e)
            except ApiError:
                pass  # can't resolve rules now; create_task will try again
        if (not tag and not notes and auto is None and not auto_problem) or not bare:
            out.append(item)
            continue
        subtitle, valid = item["subtitle"], item.get("valid", True)
        projects = None
        if tag:
            try:
                projects = fetch_projects()
            except (ConfigError, ApiError):
                bare = main  # can't resolve the tag, so leave it in the title
        if projects is not None:
            try:
                project = match_project(tag, projects)
                problem = None if project else f"No project matches '{tag}'"
            except ConfigError as e:
                project, problem = None, str(e)
            if project:
                if "default project" in subtitle:
                    subtitle = subtitle.replace("default project", f"'{project['title']}'")
                else:
                    subtitle = f"→ '{project['title']}' · {subtitle}"
            else:
                subtitle, valid = problem, False
        if auto_problem:
            subtitle, valid = auto_problem, False
        elif auto is not None:
            if "default project" in subtitle:
                subtitle = subtitle.replace("default project", f"'{auto['title']}'")
            else:
                subtitle = f"→ '{auto['title']}' · {subtitle}"
        if notes and valid:
            subtitle += " · with notes"
        title = item["title"].replace(variables["new_title"], bare)
        out.append({**item, "title": title, "subtitle": subtitle, "valid": valid})
    return out


def add_create_open_mod(items):
    """Give each valid create row a ⌘ modifier that creates the task and opens it in the browser."""
    out = []
    for item in items:
        variables = item.get("variables") or {}
        if (
            item.get("uid", "").startswith("fallback-create")
            and variables.get("action") == "create"
            and item.get("valid", True)
        ):
            mods = {
                **(item.get("mods") or {}),
                "cmd": {
                    "subtitle": "Create and open in browser",
                    "variables": {**variables, "action": "create-open"},
                },
            }
            item = {**item, "mods": mods}
        out.append(item)
    return out


def snooze_mods(task):
    """⌃ pushes a task back a day, ⇧ a week."""
    def mod(days, label):
        return {
            "subtitle": f"Snooze {label}: '{task['title']}'",
            "variables": {
                "action": "snooze",
                "task_id": str(task["id"]),
                "task_title": task["title"],
                "snooze_days": str(days),
            },
        }

    return {"ctrl": mod(1, "1 day"), "shift": mod(7, "1 week")}


# ---------------------------------------------------------------------------
# Batch actions via Alfred's File Buffer: every task row is backed by a small stub file
# (<id>.vikunjatask), so ⌥↑ / ⌥↓ add tasks to the buffer like files. File Action triggers
# limited to that file type then act on all buffered tasks at once.

TASK_FILE_EXT = ".vikunjatask"


def task_file(task):
    """Path of the stub file standing in for a task (written only when it changes)."""
    d = os.path.join(cache_dir(), "task-files")
    os.makedirs(d, mode=0o700, exist_ok=True)
    path = os.path.join(d, f"{task['id']}{TASK_FILE_EXT}")
    content = json.dumps({"id": task["id"], "title": task.get("title", "")})
    try:
        with open(path, "r", encoding="utf-8") as f:
            if f.read() == content:
                return path
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def task_file_fields(task):
    """Item fields that make a task row a file Alfred can buffer. Quick Look shows the task
    page rather than the stub file."""
    try:
        path = task_file(task)
    except OSError:
        return {}
    return {"type": "file", "arg": path, "quicklookurl": f"{web_base()}/tasks/{task['id']}"}


def tasks_from_files(args):
    """(id, title) for each buffered stub file. Alfred passes several files tab-separated
    or as separate arguments; anything that isn't a task stub is ignored."""
    out, seen = [], set()
    for arg in args:
        for p in re.split(r"[\t\n]+", arg or ""):
            p = p.strip()
            m = re.search(r"(\d+)" + re.escape(TASK_FILE_EXT) + "$", p)
            if not m or m.group(1) in seen:
                continue
            title = m.group(1)
            try:
                with open(p, "r", encoding="utf-8") as f:
                    title = json.load(f).get("title") or title
            except (OSError, ValueError):
                pass
            seen.add(m.group(1))
            out.append((m.group(1), title))
    return out


def plural_tasks(n):
    return f"{n} task" if n == 1 else f"{n} tasks"


def move_task(task_id, project_id, undo_sink):
    """Move a task to another project and verify it. Returns False if it was already there."""
    task = fetch_task(task_id)
    old = task.get("project_id")
    if old == project_id:
        return False
    task["project_id"] = project_id
    api_request("POST", f"/tasks/{task_id}", body=task)
    verify_task_write(task_id, {"project_id": project_id})
    title = task.get("title") or task_id
    undo_sink.append({"task_id": str(task_id), "title": title, "prev": {"project_id": old}})
    return True


def run_batch(action, tasks, new_due=None, project=None):
    """Apply one action to every (id, title) in `tasks`; one undo entry covers them all."""
    titles = dict(tasks)
    ids = [tid for tid, _ in tasks]
    if action == "batch-open":
        open_urls([u for tid in ids for u in task_open_urls(tid, titles.get(tid, ""))])
        return f"Opened {plural_tasks(len(ids))}"

    verbs = {
        "batch-complete": "completed",
        "batch-snooze": "snoozed",
        "batch-reschedule": "rescheduled",
        "batch-move": "moved",
    }
    verb = verbs.get(action)
    if verb is None:
        return f"Unknown batch action: {action}"
    sink, ok, skipped, failed = [], [], [], []
    for tid in ids:
        try:
            if action == "batch-complete":
                complete_task(tid, titles.get(tid, ""), undo_sink=sink)
            elif action == "batch-snooze":
                task = fetch_task(tid)
                target = snoozed_due(task.get("due_date"), int(env("snooze_days") or 1))
                apply_due(tid, target.isoformat(), task, verb="snoozed", undo_sink=sink, refresh=False)
            elif action == "batch-move":
                if not move_task(tid, project[0], sink):
                    skipped.append(tid)
                    continue
            else:
                apply_due(tid, new_due, verb="rescheduled", undo_sink=sink, refresh=False)
            ok.append(tid)
        except Exception as e:  # noqa: BLE001 - keep going, report every failure at the end
            failed.append(f"{titles.get(tid, tid)} ({redact(e)})")
    record_undo_batch(sink, verb)
    if action == "batch-move":
        # A move changes which project caches hold the task, so patching them isn't enough.
        invalidate_task_caches()
    trigger_bg_refresh("tasks", configured_range())
    msg = f"{verb.capitalize()} {plural_tasks(len(ok))}"
    if action == "batch-move":
        msg += f" to {project[1]}"
        if skipped:
            msg += f"; {len(skipped)} already there"
    if action == "batch-reschedule" and ok:
        if new_due == "CLEAR":
            msg += " (due date cleared)"
        else:
            due = datetime.fromisoformat(new_due).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            msg += f" -> {relative_due_label(due)}"
    if failed:
        msg += f"; {len(failed)} failed: " + "; ".join(failed)
    return msg


def cmd_batch_files(args):
    """File Action on buffered tasks: complete / snooze / open them all."""
    tasks = tasks_from_files(args)
    if not tasks:
        print("No Vikunja tasks in the buffer.")
        return
    print(run_batch(env("action"), tasks))


def cmd_move_options(query):
    """Project picker for the 'Move tasks to project' File Action."""
    projects = fetch_projects()
    titles = {p["id"]: p["title"] for p in projects}
    count = plural_tasks(len(tasks_from_files([env("task_files")])))
    q = (query or "").strip().lower()

    items = []
    for p in sorted(projects, key=lambda p: p["title"].lower()):
        if p["id"] < 0 or p.get("is_archived"):  # saved filters can't hold tasks
            continue
        if q and q not in p["title"].lower():
            continue
        parent = titles.get(p.get("parent_project_id"))
        items.append(
            {
                "title": p["title"],
                "subtitle": f"Move {count} here" + (f" · in {parent}" if parent else ""),
                "arg": str(p["id"]),
                "autocomplete": p["title"],
                "variables": {"project_id": str(p["id"]), "project_title": p["title"]},
                **project_icon(p),
            }
        )
    if not items:
        items.append({"title": "No matching projects", "valid": False})
    alfred_output(items)


def cmd_apply_move():
    tasks = tasks_from_files([env("task_files")])
    project_id = env("project_id")
    if not tasks or not project_id:
        print("Missing tasks or project.")
        return
    project = (int(project_id), env("project_title", project_id))
    print(run_batch("batch-move", tasks, project=project))


def task_mods(task):
    """Modifier actions on a task row: ⌘ completes, ⌥ reschedules, ⌃/⇧ snooze."""
    tid, title = str(task["id"]), task["title"]
    base = {"task_id": tid, "task_title": title}
    return {
        "cmd": {
            "subtitle": f"Complete task: '{title}'",
            "variables": {**base, "action": "complete"},
        },
        "alt": {
            "subtitle": f"Reschedule task: '{title}'",
            "arg": "",
            "variables": {**base, "action": "reschedule"},
        },
        **snooze_mods(task),
    }


def search_rank(task, query, labels=False):
    """How well a task matches a lower-cased search: 0 title starts with it, 1 a word in the
    title starts with it, 2 it appears inside a title word, 3 (with labels=True) a label
    contains it. None when it doesn't match."""
    title = task["title"].lower()
    if title.startswith(query):
        return 0
    pos = title.find(query)
    if pos != -1:
        while pos != -1:
            if not title[pos - 1].isalnum():
                return 1
            pos = title.find(query, pos + 1)
        return 2
    if labels and any(query in (l.get("title") or "").lower() for l in task.get("labels") or []):
        return 3
    return None


SOON_DAYS = 3


def due_group(task, today=None):
    """Display bucket, in local calendar days like the 'Overdue n days' label and the disc:
    0 due today through SOON_DAYS days out, 1 overdue (before today), 2 later or no due date."""
    due_str = task.get("due_date") or ""
    if not due_str or due_str.startswith("0001-01-01"):
        return 2
    try:
        due = parse_api_datetime(due_str).astimezone()
    except ValueError:
        return 2
    days = (due.date() - (today or now_local().date())).days
    if days < 0:
        return 1
    return 0 if days <= SOON_DAYS else 2


def order_tasks(tasks):
    """Due within SOON_DAYS first, then overdue, then everything later; due date order inside
    each group (the API already returns tasks sorted by due date, and sorted() is stable)."""
    today = now_local().date()
    return sorted(tasks, key=lambda t: due_group(t, today))


def search_tasks(tasks, query, labels=False):
    """Tasks matching `query`, best matches first; ties keep the due-group order."""
    tasks = order_tasks(tasks)
    if not query:
        return tasks
    ranked = [(r, t) for t in tasks for r in [search_rank(t, query, labels)] if r is not None]
    return [t for _, t in sorted(ranked, key=lambda rt: rt[0])]


def window_end_label(t):
    """'–12:00' when a task's due date starts a same-day time window (start = due, end set)."""
    due, start, end = (t.get(k) or "" for k in ("due_date", "start_date", "end_date"))
    if not due or due.startswith("0001-01-01") or not end or end.startswith("0001-01-01"):
        return ""
    try:
        due_dt, start_dt, end_dt = (parse_api_datetime(x).astimezone() for x in (due, start, end))
    except ValueError:
        return ""
    if start_dt != due_dt or end_dt <= due_dt or end_dt.date() != due_dt.date():
        return ""
    if (due_dt.date() - now_local().date()).days >= 7 or due_dt.date() < now_local().date():
        return ""  # those labels show only a date
    return "–" + end_dt.strftime("%H:%M")


def task_row(t, proj, show_project=True):
    """One task as an Alfred row: ↩ opens it, ⌘ completes, ⌥ reschedules, ⌃/⇧ snooze."""
    proj_title = proj.get("title", f"Project {t['project_id']}")
    due_label = relative_due_label(t.get("due_date")) + window_end_label(t)
    rep = format_repeat(t.get("repeat_after", 0), t.get("repeat_mode", 0))
    parts = [due_label] + ([rep] if rep else []) + ([proj_title] if show_project else [])
    details = task_details_text(t, proj_title)
    return {
        "title": t["title"],
        "subtitle": " · ".join(parts),
        "arg": str(t["id"]),
        **task_file_fields(t),
        "autocomplete": t["title"],
        "variables": {"action": "open", "task_id": str(t["id"]), "task_title": t["title"]},
        "mods": task_mods(t),
        "text": {"copy": details, "largetype": details},
        **project_icon(proj, t.get("due_date")),
    }


# 'v /groc' or 'v @groc' as the first word opens that project.
PROJECT_NAV_RE = re.compile(r"^[@/]\S*$")


def project_candidates(tag, projects):
    """Active, real projects (not saved filters) whose name could be what `tag` means."""
    projects = [p for p in projects if p["id"] > 0 and not p.get("is_archived")]
    key = _norm_project_name(tag)
    if not key:
        return sorted(projects, key=lambda p: p["title"].lower())
    try:
        best = match_project(tag, projects)
    except ConfigError:
        best = None
    if best is not None:
        return [best]
    named = [(p, _norm_project_name(p["title"])) for p in projects]
    hits = [p for p, n in named if key in n]
    return sorted(hits, key=lambda p: (not _norm_project_name(p["title"]).startswith(key), p["title"].lower()))


def cmd_project_view(tag_token, rest):
    """'v /proj' lists matching projects, or the project's open tasks when only one fits.

    Inside a project, the rest of the query filters its tasks, and a create row adds the rest
    as a new task in that project (with any due date / repeat it ends with).
    """
    sigil, tag = tag_token[0], tag_token[1:]
    candidates = project_candidates(tag, fetch_projects())

    if len(candidates) != 1:
        if not candidates:
            alfred_output([{
                "title": f"No project matches '{tag}'",
                "subtitle": "Type 'v /' to list all projects",
                "valid": False,
            }])
            return
        items = []
        for p in candidates:
            compact = re.sub(r"\s+", "", p["title"])
            go = f"{sigil}{compact} "
            items.append({
                "uid": f"project-nav-{p['id']}",
                "title": p["title"],
                "subtitle": "↩ or ⇥ to open this project's tasks",
                "autocomplete": go + rest if rest else go,
                "valid": False,
                **project_icon(p),
            })
        alfred_output(items)
        return

    alfred_output(project_task_items(candidates[0], rest, tag_token), cache_seconds=cache_ttl())


def project_tag_token(project):
    """A '/Name' tag that create_task resolves back to this project (exact match wins)."""
    return "/" + re.sub(r"\s+", "", project["title"])


def project_task_items(project, rest, tag_token=None):
    """Rows for one project: its open tasks filtered by `rest`, plus a row creating `rest` in it."""
    tag_token = tag_token or project_tag_token(project)
    tasks = fetch_scope_tasks(project["id"])
    items = [task_row(t, project, show_project=False) for t in search_tasks(tasks, rest.lower(), labels=True)]

    if rest:
        parsed_title, parsed_due = extract_due_from_title(rest)
        create_title = parsed_title if parsed_due is not None else rest
        main, notes = split_notes(create_title)
        new_title = f"{tag_token} {main}" + (f" -- {notes}" if notes else "")
        variables = {"action": "create", "new_title": new_title}
        if parsed_due is not None:
            variables.update(due_variables(parsed_due))
            subtitle = f"Press ↩ to create, due {due_preview(parsed_due)}"
        else:
            subtitle = "Press ↩ to create · end with a date (14d, fri, tomorrow 9am) to set one"
        row = {
            "uid": f"fallback-create-project-{project['id']}-{rest}",
            "title": f"Create task: '{new_title}'",
            "subtitle": subtitle,
            "arg": "create",
            "variables": variables,
            "valid": True,
        }
        items = [row] + items if not items else items + [row]
    elif not items:
        items.append({
            "title": f"No open tasks in '{project['title']}'",
            "subtitle": "Type a title to add one, e.g. 'Milk 14d'",
            "valid": False,
            **project_icon(project),
        })

    return add_create_open_mod(add_create_preview(add_repeat_alternatives(items)))


def cmd_list(query):
    raw_query = normalize_query_text((query or "").strip())
    parts = raw_query.split(None, 1)
    first = parts[0].lower() if parts else ""
    raw_rest = parts[1].strip() if len(parts) > 1 else ""

    norm_first = normalize_range(first)
    if norm_first is not None:
        active_range = norm_first
        task_title = raw_rest
        text_filter = raw_rest.lower()
        is_scoped_range = (norm_first != "all")
    elif not raw_query:
        active_range = configured_range()
        task_title = ""
        text_filter = ""
        is_scoped_range = (active_range != "all")
    else:
        # Generic search query (e.g. 'v Call Optometrist') searches across ALL open tasks!
        active_range = "all"
        task_title = raw_query
        text_filter = raw_query.lower()
        is_scoped_range = False

    if PROJECT_NAV_RE.match(first):
        cmd_project_view(first, raw_rest)
        return

    pending_rows = (undo_items() + pending_items()) if not raw_query else []
    try:
        tasks = fetch_tasks(active_range)
        projects = project_map()
    except ApiError as e:
        if not pending_rows:
            raise
        alfred_output(pending_rows + [error_item(redact(e))])
        return

    items = []
    for t in search_tasks(tasks, text_filter, labels=True):
        items.append(task_row(t, projects.get(t["project_id"], {})))

    if not items:
        if is_scoped_range:
            label = range_human_label(active_range)
            if text_filter:
                parsed_title, parsed_due = extract_due_from_title(task_title)
                if parsed_due is not None:
                    create_title = parsed_title
                    due_vars = due_variables(parsed_due)
                    due_label = due_preview(parsed_due)
                else:
                    create_title = task_title
                    due_target = range_due_target(active_range)
                    due_vars = {"new_due": due_target.isoformat() if isinstance(due_target, datetime) else ""}
                    due_label = label
                items.append(
                    {
                        "uid": f"fallback-create-{active_range}-{text_filter}",
                        "title": f"Create task: '{create_title}'",
                        "subtitle": f"Add to default project due {due_label} · ↩ to create",
                        "arg": "create",
                        "variables": {"action": "create", "new_title": create_title, **due_vars},
                        "valid": True,
                    }
                )
                items.append(
                    {
                        "uid": f"fallback-search-all-{text_filter}",
                        "title": f"Search all open tasks for '{task_title}'",
                        "subtitle": f"Widen search beyond tasks due {label}",
                        "autocomplete": text_filter,
                        "valid": False,
                    }
                )
            else:
                items.append(
                    {
                        "title": f"No open tasks due {label}",
                        "subtitle": "Type 'v 1w', 'v 2w', 'v 1m' to switch range, or type to search/create",
                        "valid": False,
                    }
                )
        else:
            if text_filter:
                parsed_title, parsed_due = extract_due_from_title(task_title)
                create_title = parsed_title if parsed_due is not None else task_title
                variables = {"action": "create", "new_title": create_title}
                if parsed_due is not None:
                    variables.update(due_variables(parsed_due))
                    subtitle = f"Press ↩ to create, due {due_preview(parsed_due)}"
                else:
                    subtitle = "No matching tasks found · Press ↩ to create in default project"
                items.append(
                    {
                        "uid": f"fallback-create-{text_filter}",
                        "title": f"Create task: '{create_title}'",
                        "subtitle": subtitle,
                        "arg": "create",
                        "variables": variables,
                        "valid": True,
                    }
                )
            else:
                items.append(
                    {
                        "title": "No open tasks",
                        "subtitle": "You have no open tasks across all projects",
                        "valid": False,
                    }
                )
    elif text_filter and not is_scoped_range:
        # If tasks matched a generic search, also offer a create item at the bottom
        parsed_title, parsed_due = extract_due_from_title(task_title)
        create_title = parsed_title if parsed_due is not None else task_title
        variables = {"action": "create", "new_title": create_title}
        if parsed_due is not None:
            variables.update(due_variables(parsed_due))
            subtitle = f"Press ↩ to create, due {due_preview(parsed_due)}"
        else:
            subtitle = "Press ↩ to create in default project"
        items.append(
            {
                "uid": f"fallback-create-extra-{text_filter}",
                "title": f"Create new task: '{create_title}'",
                "subtitle": subtitle,
                "arg": "create",
                "variables": variables,
                "valid": True,
            }
        )

    items = add_create_open_mod(add_create_preview(add_repeat_alternatives(items)))
    # Don't let Alfred cache the list while undo/saved-task rows are shown: they change on use.
    alfred_output(pending_rows + items, cache_seconds=None if pending_rows else cache_ttl())


_TITLE_URL_RE = re.compile(r"(?<![\w@/.])(?:https?://|www\.)[^\s<>\"]+", re.IGNORECASE)


def _trim_url(url):
    # Drop sentence punctuation stuck to the end ("see https://x.com."), and
    # closing brackets only when unbalanced, so wiki-style "(foo)" paths survive.
    while url:
        last = url[-1]
        if last in ".,;:!?'":
            url = url[:-1]
        elif last in ")]}" and url.count(last) > url.count({")": "(", "]": "[", "}": "{"}[last]):
            url = url[:-1]
        else:
            break
    return url


def title_urls(title):
    """Return every URL found in a task title (in order, de-duplicated)."""
    links = []
    for m in _TITLE_URL_RE.finditer(title or ""):
        url = _trim_url(m.group(0))
        if not url or url.lower().rstrip("/") in ("http:", "https:", "www."):
            continue
        if "://" not in url:
            url = f"https://{url}"
        if url not in links:
            links.append(url)
    return links


def task_open_urls(task_id, title):
    """The task page followed by any URLs contained in the title."""
    return [f"{web_base()}/tasks/{task_id}"] + title_urls(title)


def open_urls(urls):
    """Open URLs with a single `open` call. Firing one `open` per URL in quick succession
    lets the browser drop all but one of them (especially while it is still launching)."""
    urls = list(dict.fromkeys(u for u in urls if u))
    if urls:
        subprocess.run(["open", *urls], check=False)


def open_task(task_id, title):
    """Open the task page, plus any URLs contained in the title."""
    open_urls(task_open_urls(task_id, title))
    return title_urls(title)


def complete_task(task_id, fallback_title="", undo_sink=None):
    """Mark a task done and verify it. Returns (title, note); note says when a repeating
    task rolled forward. The undo snapshot goes to `undo_sink` (a list) when given."""
    task = fetch_task(task_id)
    title = task.get("title") or fallback_title or task_id
    # Vikunja never leaves a repeating task done: completing it rolls the due
    # date forward and resets done=False, so "done" can't be the check there.
    repeating = bool(task.get("repeat_after")) or task.get("repeat_mode") == 1
    old_due = task.get("due_date")
    snapshot = undo_snapshot(task)
    task["done"] = True
    # Verify against the POST response rather than re-fetching: one round
    # trip fewer, and it carries the server-computed state (incl. the rolled
    # due date for repeating tasks).
    fresh = api_request("POST", f"/tasks/{task_id}", body=task) or {}
    if repeating:
        if fresh.get("done") or fresh.get("due_date") == old_due:
            raise ApiError(
                f"Task {task_id} is repeating but its due date did not advance. "
                "Check Vikunja directly."
            )
    elif not fresh.get("done"):
        raise ApiError(
            f"Task {task_id} update did not persist: expected done=True, "
            f"got {fresh.get('done')!r}. Check Vikunja directly."
        )
    if undo_sink is None:
        record_undo(task_id, title, "completed", snapshot)
    else:
        undo_sink.append({"task_id": str(task_id), "title": title, "prev": snapshot})
    if repeating:
        invalidate_task_caches()
        return title, f" (next due: {relative_due_label(fresh.get('due_date'))})"
    optimistic_remove_task(task_id)
    return title, ""


def cmd_dispatch():
    action = env("action", "open")
    task_id = env("task_id")
    task_title = env("task_title")
    new_title = env("new_title")
    new_due = env("new_due")
    new_end = env("new_end")

    if action in ("create", "create-open"):
        if not new_title:
            print("No task title provided.")
            return
        task, project_id = create_task_or_queue(
            new_title, due_date=new_due if new_due else None, repeat_mode=env("new_repeat_mode") or None,
            end_date=new_end or None,
        )
        if action == "create-open":
            open_task(task["id"], task.get("title") or new_title)
        rep_lbl = format_repeat(task.get("repeat_after", 0), task.get("repeat_mode", 0))
        end_lbl = ""
        if new_end and task.get("end_date") and not task["end_date"].startswith("0001-01-01"):
            end_lbl = "–" + parse_api_datetime(task["end_date"]).astimezone().strftime("%H:%M")
        due_lbl = f" (due: {relative_due_label(task.get('due_date'))}{end_lbl}{' · ' + rep_lbl if rep_lbl else ''})" if new_due else ""
        print(f"Created: {task.get('title')}{due_lbl}")
        return

    if action in ("retry-pending", "discard-pending"):
        entries = load_pending()
        entry = next((e for e in entries if e["id"] == env("pending_id")), None)
        if entry is None:
            print("That saved task no longer exists.")
            return
        if action == "discard-pending":
            save_pending([e for e in entries if e["id"] != entry["id"]])
            print(f"Discarded: {entry['title']}")
            return
        task, _ = create_task(
            entry["title"], due_date=entry.get("due") or None, repeat_mode=entry.get("repeat_mode") or None,
            end_date=entry.get("end") or None,
        )
        save_pending([e for e in load_pending() if e["id"] != entry["id"]])
        print(f"Created: {task.get('title')}")
        return

    if action == "undo":
        print(undo_last())
        return
    if action == "dismiss-undo":
        clear_undo()
        print("Kept the change.")
        return

    if not task_id:
        print("No task selected.")
        return

    if action == "snooze":
        task = fetch_task(task_id)
        target = snoozed_due(task.get("due_date"), int(env("snooze_days") or 1))
        print(apply_due(task_id, target.isoformat(), task, verb="snoozed"))
        return

    if action == "complete":
        title, note = complete_task(task_id, task_title)
        trigger_bg_refresh("tasks", configured_range())
        print(f"Completed: {title}{note}")
        return

    # default: open in browser (plus any URLs in the title)
    links = open_task(task_id, task_title)
    title = task_title or f"Task {task_id}"
    print(f"Opened link + task: {title}" if links else f"Opened in browser: {title}")


def cmd_due_tasks(query):
    # Searches every open task (not just the configured range) so you can
    # reschedule anything, including tasks only surfaced via a filter/project.
    tasks = fetch_tasks("all")
    projects = project_map()
    q = (query or "").strip().lower()

    items = []
    for t in search_tasks(tasks, q):
        proj = projects.get(t["project_id"], {})
        proj_title = proj.get("title", "")
        rep = format_repeat(t.get("repeat_after", 0), t.get("repeat_mode", 0))
        parts = [relative_due_label(t.get("due_date"))] + ([rep] if rep else []) + [proj_title]
        subtitle = " · ".join(parts)
        details = task_details_text(t, proj_title)
        items.append(
            {
                "title": t["title"],
                "subtitle": subtitle,
                "arg": "",
                "autocomplete": t["title"],
                "variables": {"task_id": str(t["id"]), "task_title": t["title"]},
                "text": {"copy": details, "largetype": details},
                **project_icon(proj, t.get("due_date")),
            }
        )
    if not items:
        items.append({"title": "No matching tasks", "valid": False})
    alfred_output(items, cache_seconds=cache_ttl())


def confirm_items(action):
    """⌥ on the main list is wired to this menu, so discard/dismiss rows land here too."""
    if action == "discard-pending":
        entry = next((e for e in load_pending() if e["id"] == env("pending_id")), None)
        if entry is None:
            return [{"title": "That saved task no longer exists", "valid": False, "icon": {"path": PENDING_ICON}}]
        return [
            {
                "title": f"Discard saved task: {entry['title']}",
                "subtitle": "↩ to discard it for good · esc to keep it",
                "arg": "confirm",
                "icon": {"path": PENDING_ICON},
            }
        ]
    entry = load_undo()
    if entry is None:
        return [{"title": "Nothing left to undo", "valid": False, "icon": {"path": UNDO_ICON}}]
    return [
        {
            "title": f"Keep the change: {entry['verb']} '{entry['title']}'",
            "subtitle": "↩ to dismiss the undo · esc to go back",
            "arg": "confirm",
            "icon": {"path": UNDO_ICON},
        }
    ]


def cmd_due_options(query):
    action = env("action")
    if action in ("discard-pending", "dismiss-undo"):
        alfred_output(confirm_items(action))
        return

    task_title = env("task_title", "task")
    task_id = env("task_id", "")
    if action == "batch-reschedule":
        task_title = plural_tasks(len(tasks_from_files([env("task_files")])))
        task_id = ""
    q = (query or "").strip()

    # Omit random task ID numbers in input if passed through from Alfred query
    if q and task_id and q == task_id:
        q = ""

    items = []

    parsed = parse_due_date(q) if q else None
    if parsed == "CLEAR":
        items.append(
            {
                "title": "Clear due date",
                "subtitle": f"Remove the due date from '{task_title}'",
                "arg": "CLEAR",
            }
        )
    elif parsed is not None:
        items.append(
            {
                "title": f"Set due date to {friendly_date(parsed)}",
                "subtitle": f"For '{task_title}'",
                "arg": parsed.isoformat(),
            }
        )

    quick = [
        ("in 1 hour", "In 1 hour"),
        ("in 3 hours", "In 3 hours"),
        ("tonight", "Tonight (20:00)"),
        ("tomorrow", "Tomorrow (18:00)"),
        ("weekend", "This weekend (Saturday 18:00)"),
        ("next week", "Next week (Monday 18:00)"),
        ("none", "Clear due date"),
    ]
    for key, label in quick:
        if q and q.lower() not in key and q.lower() not in label.lower():
            continue
        resolved = parse_due_date(key)
        arg = "CLEAR" if resolved == "CLEAR" else resolved.isoformat()
        items.append(
            {
                "title": label,
                "subtitle": f"For '{task_title}'",
                "arg": arg,
            }
        )

    # A partial word that still matches presets ("to" -> tonight/tomorrow) needs no warning.
    if parsed is None and (not q or not items):
        items.append(
            {
                "title": f"Can't read '{q}' as a date yet" if q else "Custom date: just type it",
                "subtitle": "e.g. dec 3 5pm, 3/12, 2026-12-03 14:00, the 20th, next friday, in 2 weeks, eom",
                "valid": False,
                "icon": {"path": "icon.png"},
            }
        )

    alfred_output(items)


def snoozed_due(due_str, days):
    """Due date `days` later than max(its current due date, today), keeping the time of day
    (18:00 when there is no due date), so an overdue task lands in the future."""
    today = now_local().date()
    if due_str and not due_str.startswith("0001"):
        due = parse_api_datetime(due_str).astimezone()
        day, hour, minute = max(due.date(), today), due.hour, due.minute
    else:
        day, hour, minute = today, 18, 0
    day += timedelta(days=days)
    return datetime(day.year, day.month, day.day, hour, minute).astimezone()


def apply_due(task_id, new_due, task=None, verb="rescheduled", undo_sink=None, refresh=True):
    """Set (or with 'CLEAR', remove) a task's due date. Returns the confirmation message.
    With `undo_sink` (a list) the undo snapshot is collected there instead of recorded."""
    task = task or fetch_task(task_id)
    snapshot = undo_snapshot(task)
    if new_due == "CLEAR":
        task["due_date"] = "0001-01-01T00:00:00Z"
        iso_due = "CLEAR"
    else:
        dt = datetime.fromisoformat(new_due).astimezone(timezone.utc)
        task["due_date"] = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        iso_due = task["due_date"]
    api_request("POST", f"/tasks/{task_id}", body=task)
    verify_task_write(task_id, {"due_date": task["due_date"]})
    if undo_sink is None:
        record_undo(task_id, task.get("title") or task_id, verb, snapshot)
    else:
        undo_sink.append({"task_id": str(task_id), "title": task.get("title") or task_id, "prev": snapshot})
    optimistic_update_task(task_id, iso_due)
    if refresh:
        trigger_bg_refresh("tasks", configured_range())
    if new_due == "CLEAR":
        return f"Cleared due date on: {task.get('title')}"
    return f"Due date updated: {task.get('title')} -> {relative_due_label(task['due_date'])}"


def cmd_apply_due():
    if env("action") in ("discard-pending", "dismiss-undo"):
        cmd_dispatch()
        return
    new_due = sys.argv[2] if len(sys.argv) > 2 else ""
    if env("action") == "batch-reschedule":
        tasks = tasks_from_files([env("task_files")])
        if not tasks or not new_due:
            print("Missing tasks or date.")
            return
        print(run_batch("batch-reschedule", tasks, new_due))
        return
    task_id = env("task_id")
    if not task_id or not new_due:
        print("Missing task or date.")
        return
    print(apply_due(task_id, new_due))


def cmd_projects(query):
    projects = fetch_projects()
    q = (query or "").strip().lower()
    default_id = None
    try:
        default_id = fetch_user().get("settings", {}).get("default_project_id")
    except (ConfigError, ApiError):
        pass

    items = []
    for p in sorted(projects, key=lambda p: p["title"].lower()):
        if p["id"] < 0:  # saved filters are not valid task-creation targets
            continue
        if p.get("is_archived"):
            continue
        if q and q not in p["title"].lower():
            continue
        star = " (default)" if p["id"] == default_id else ""
        items.append(
            {
                "uid": f"project-{p['id']}",
                "title": p["title"] + star,
                "subtitle": f"Set as default project for new tasks (id {p['id']})",
                "arg": str(p["id"]),
                "autocomplete": p["title"],
                "variables": {"project_id": str(p["id"]), "project_title": p["title"]},
                **project_icon(p),
            }
        )
    if not items:
        items.append({"title": "No matching projects", "valid": False})
    alfred_output(items, cache_seconds=cache_ttl())


def cmd_set_default_project():
    project_id = env("project_id")
    project_title = env("project_title", project_id)
    if not project_id:
        print("No project selected.")
        return
    user = fetch_user(force=True, allow_bg=False)
    settings = user.get("settings", {})
    settings["default_project_id"] = int(project_id)
    api_request("POST", "/user/settings/general", body=settings)
    write_cache("user.json", user)
    print(f"Default project for new tasks set to: {project_title}")


def cmd_scopes(query):
    """List projects and saved filters together, to browse into either one's tasks.
    ⌘↩ on a project makes it the default project for new tasks."""
    scopes = fetch_projects()
    q = (query or "").strip().lower()
    default_id = None
    try:
        default_id = fetch_user().get("settings", {}).get("default_project_id")
    except (ConfigError, ApiError):
        pass

    items = []
    for s in sorted(scopes, key=lambda s: s["title"].lower()):
        if s.get("is_archived"):
            continue
        if q and q not in s["title"].lower():
            continue
        is_filter = s["id"] < 0
        is_default = s["id"] == default_id
        if is_filter:
            set_default = {"subtitle": "Saved filters can't be the default project", "valid": False}
        elif is_default:
            set_default = {"subtitle": "Already the default project for new tasks", "valid": False}
        else:
            set_default = {
                "subtitle": f"Make '{s['title']}' the default project for new tasks",
                "variables": {"project_id": str(s["id"]), "project_title": s["title"]},
            }
        kind = "Filter" if is_filter else "Project"
        items.append(
            {
                "uid": f"scope-{s['id']}",
                "title": s["title"] + (" (default)" if is_default else ""),
                "subtitle": f"{kind} · ↩ browse, add tasks with due dates" + ("" if is_filter else " · ⌘↩ set as default"),
                "arg": "",
                "autocomplete": s["title"],
                "variables": {"scope_id": str(s["id"]), "scope_title": s["title"]},
                "mods": {"cmd": set_default},
                **({} if is_filter else project_icon(s)),
            }
        )
    if not items:
        items.append({"title": "No matching projects or filters", "valid": False})
    alfred_output(items, cache_seconds=cache_ttl())


def cmd_scope_tasks(query):
    scope_id = env("scope_id")
    scope_title = env("scope_title", "this scope")
    if not scope_id:
        alfred_output([error_item("No project or filter selected.")])
        return

    project = next((p for p in fetch_projects() if str(p["id"]) == scope_id), None)
    if project is not None and project["id"] > 0:
        rest = normalize_query_text((query or "").strip())
        alfred_output(project_task_items(project, rest), cache_seconds=cache_ttl())
        return

    tasks = fetch_scope_tasks(scope_id)
    q = (query or "").strip().lower()

    items = []
    for t in search_tasks(tasks, q):
        details = task_details_text(t, scope_title)
        items.append(
            {
                "title": t["title"],
                "subtitle": relative_due_label(t.get("due_date")),
                "arg": str(t["id"]),
                **task_file_fields(t),
                "autocomplete": t["title"],
                "variables": {"action": "open", "task_id": str(t["id"]), "task_title": t["title"]},
                "mods": task_mods(t),
                "text": {"copy": details, "largetype": details},
                "icon": {"path": "icon.png"},
            }
        )
    if not items:
        items.append({"title": f"No open tasks in '{scope_title}'", "valid": False})
    alfred_output(items, cache_seconds=cache_ttl())


PROJECT_TAG_RE = re.compile(r"(?:^|\s)[@/](\S+)")


def extract_project_tag(title):
    """Pull a trailing/inline '@ProjectName' or '/ProjectName' tag out of a task title, if present."""
    match = None
    for match in PROJECT_TAG_RE.finditer(title):
        pass  # keep the last match so "@" only takes effect once
    if not match:
        return title, None
    start, end = match.span()
    new_title = re.sub(r"\s+", " ", (title[:start] + title[end:])).strip()
    return new_title, match.group(1)


def _norm_project_name(name):
    """Casefold and keep only letters/digits, so 'To Watch', 'to-watch' and 'towatch' agree."""
    return re.sub(r"[\W_]+", "", name.casefold())


def match_project(tag, projects):
    """Fuzzy-match a project tag to a project. Returns the project, or None if nothing fits.

    Tiers, best first: exact, prefix, substring, close spelling (all on normalised names).
    Two projects tied in the best tier raise ConfigError rather than guess.
    """
    key = _norm_project_name(tag)
    if not key:
        return None
    named = [(p, _norm_project_name(p["title"])) for p in projects]
    named = [(p, n) for p, n in named if n]
    tiers = (
        [p for p, n in named if n == key],
        [p for p, n in named if n.startswith(key)],
        [p for p, n in named if key in n],
    )
    close = difflib.get_close_matches(key, [n for _, n in named], n=len(named), cutoff=0.8)
    tiers += ([p for p, n in named if n in close],)
    for candidates in tiers:
        if len(candidates) == 1:
            return candidates[0]
        if candidates:
            titles = ", ".join(f"'{p['title']}'" for p in candidates)
            raise ConfigError(f"'{tag}' matches several projects: {titles}. Type more of the name.")
    return None


def autofile_rules():
    """[(patterns, project name)] from VIKUNJA_AUTOFILE: one rule per line,
    'pattern, pattern => Project'. Blank lines and lines starting with '#' are ignored."""
    rules = []
    for line in env("VIKUNJA_AUTOFILE").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=>" not in line:
            continue
        left, _, name = line.rpartition("=>")
        patterns = [x.strip().lower() for x in left.split(",") if x.strip()]
        if patterns and name.strip():
            rules.append((patterns, name.strip()))
    return rules


def autofile_project(text):
    """The project a task should be filed in, from the first auto-file rule whose pattern
    appears (case-insensitively) in `text`; None when no rule fits. A rule naming a project that
    doesn't exist, or that fits several, raises ConfigError instead of filing the task wrongly."""
    rules = autofile_rules()
    if not rules:
        return None
    haystack = (text or "").lower()
    for patterns, name in rules:
        if not any(pat in haystack for pat in patterns):
            continue
        projects = [p for p in fetch_projects() if p["id"] > 0 and not p.get("is_archived")]
        try:
            project = match_project(name, projects)
        except ConfigError as e:
            raise ConfigError(f"Auto-filing rule for '{name}': {e}") from None
        if project is None:
            raise ConfigError(
                f"Auto-filing rule names project '{name}', but no project matches it. "
                "Fix VIKUNJA_AUTOFILE in the workflow configuration."
            )
        return project
    return None


# Single trailing word that's safe to treat as a date on its own, without a
# "next"/"this" or digit alongside it. Excludes 3-letter weekday abbreviations
# (e.g. "sat", "sun", "fri") since those collide with common English words.
_TITLE_DATE_SAFE_WORDS = {
    "today", "todays", "tomorrow", "tmrw", "tmw", "tonight",
    "weekend", "thisweekend", "noon", "midnight",
} | set(WEEKDAYS) | {
    # Full month names only; "may"/"march" double as ordinary words and abbreviations
    # ("dec", "mar", "jun") are too easily part of a title.
    name for name in MONTH_NAMES if len(name) > 4 and name not in ("march", "sept")
}


NOTES_SEP_RE = re.compile(r"\s+--(?:\s+|$)")


def split_notes(text):
    """Split 'Title -- notes' at the first standalone '--'. Returns (title, notes).

    Tags, dates and repeats are read from the title only, so words in the notes never act on them.
    """
    parts = NOTES_SEP_RE.split(text, maxsplit=1)
    if len(parts) == 2:
        title, notes = parts[0].strip(), parts[1].strip()
    else:
        title, notes = text, ""
    return _limit_title(title, notes)


MAX_TITLE_LEN = 1000  # Vikunja rejects longer titles with a 412


def _pop_trailing(text, extractor):
    """Remove the trailing phrase that `extractor` (a title parser) recognises from `text`.

    Returns (text_without_phrase, phrase). The phrase may span lines; whitespace in `text` is kept.
    """
    result = extractor(text)
    if result[1] is None:
        return text, ""
    n = len(text.split()) - len(result[0].split())
    if n <= 0:
        return text, ""
    tail = text.split()[-n:]
    pattern = r"\s+".join(re.escape(t) for t in tail) + r"\s*$"
    stripped = re.sub(pattern, "", text)
    return (stripped.rstrip(), " ".join(tail)) if stripped != text else (text, "")


def _limit_title(title, notes):
    """Keep the title to its first line and to MAX_TITLE_LEN characters.

    Pasted text often has several lines and no '--'. The first non-empty line becomes the title;
    everything else moves to the front of the notes, so no text is lost.
    """
    title = title.strip()
    lines = title.splitlines()
    if len(lines) <= 1 and len(title) <= MAX_TITLE_LEN:
        return title, notes

    # A trailing '@Project' tag, due date or 'every ...' repeat typed after pasted text belongs
    # to the task, not to the notes, so carry each onto the title.
    suffix = []
    m = re.search(r"\s[@/]\S+$", title)
    if m:
        suffix.append(m.group(0).strip())
        title = title[: m.start()].rstrip()
    title, repeat_phrase = _pop_trailing(title, extract_repeat_from_title)
    title, due_phrase = _pop_trailing(title, _extract_due_from_title)
    suffix = [p for p in (due_phrase, repeat_phrase) if p] + suffix
    suffix = " ".join(suffix)
    lines = title.splitlines()

    if len(lines) > 1:
        title = lines[0].strip()
        overflow = "\n".join(lines[1:]).strip()
        notes = "\n".join(p for p in (overflow, notes) if p)
    limit = MAX_TITLE_LEN - (len(suffix) + 1 if suffix else 0)
    if len(title) > limit:
        cut = title.rfind(" ", 0, limit + 1)
        if cut < limit // 2:
            cut = limit
        overflow = title[cut:].strip()
        title = title[:cut].rstrip()
        notes = "\n".join(p for p in (overflow, notes) if p)
    if suffix:
        title = f"{title} {suffix}"
    return title, notes


def extract_due_from_title(title):
    """Like _extract_due_from_title, but understands a trailing 'every ...' repeat.

    With a repeat, the phrase stays in the returned title (create_task strips it and sets
    repeat_after) and the due date is any explicit date before it, else the first occurrence.
    Notes after a standalone '--' are left alone and kept on the returned title.
    A '@Project'/'/Project' tag (e.g. 'Milk 14d /groceries') doesn't hide the date: the date is read
    from the title without the tag, and the tag is put back at the end for create_task.
    """
    main, notes = split_notes(title)
    untagged, tag = extract_project_tag(main)
    if tag and untagged:
        rest, due = extract_due_from_title(untagged)
        if due is not None:
            token = list(PROJECT_TAG_RE.finditer(main))[-1].group(0).strip()  # keeps '@' or '/'
            rest = f"{rest} {token}"
            return (f"{rest} -- {notes}" if notes else rest), due
    bare, rep, phrase = extract_repeat_from_title(main)
    if rep is None:
        rest, due = _extract_due_from_title(main)
    else:
        rest, due = _extract_due_from_title(bare)
        rest, due = f"{rest} {phrase}", due or rep["first_due"]
    return (f"{rest} -- {notes}" if notes else rest), due


def _extract_due_from_title(title):
    """Pull a trailing natural-language date/time expression out of a task title, if present.

    Tries the longest trailing word-sequence first so multi-word expressions
    like 'next friday 2pm' are captured whole rather than partially.
    """
    tokens = title.split()
    for start in range(1, len(tokens)):
        suffix_tokens = tokens[start:]
        candidate = " ".join(suffix_tokens)
        if len(suffix_tokens) == 1:
            word = candidate.lower()
            looks_like_time_or_date = bool(re.search(r"[\d:/+-]", word)) or word.endswith(("am", "pm"))
            if word not in _TITLE_DATE_SAFE_WORDS and not looks_like_time_or_date:
                continue
        parsed = parse_due_date(candidate)
        if isinstance(parsed, datetime):
            new_title = " ".join(tokens[:start]).strip()
            if new_title:
                return new_title, parsed
    return title, None


def data_path(name):
    # Prefer Alfred's data dir (survives cache clears); fall back to the cache dir.
    d = env("alfred_workflow_data")
    if d:
        os.makedirs(d, mode=0o700, exist_ok=True)
        return os.path.join(d, name)
    return cache_path(name)


def pending_path():
    return data_path("pending_tasks.json")


# ---------------------------------------------------------------------------
# Undo: the last complete/snooze/reschedule/move can be reverted for a while.

UNDO_WINDOW = 15 * 60
# Completing a repeating task moves all of these forward, so all are restored.
UNDO_FIELDS = ("done", "due_date", "start_date", "end_date", "reminders")


def undo_snapshot(task):
    """The fields an undo restores, taken before the task is changed."""
    return {k: task.get(k) for k in UNDO_FIELDS if k in task}


def record_undo(task_id, title, verb, snapshot):
    write_undo({"task_id": str(task_id), "title": title, "verb": verb, "prev": snapshot, "at": time.time()})


def record_undo_batch(sink, verb):
    """One undo entry covering every task a batch action changed."""
    if len(sink) == 1:
        record_undo(sink[0]["task_id"], sink[0]["title"], verb, sink[0]["prev"])
    elif sink:
        items = [{"task_id": s["task_id"], "prev": s["prev"]} for s in sink]
        write_undo({"items": items, "title": plural_tasks(len(sink)), "verb": verb, "at": time.time()})


def write_undo(entry):
    tmp = data_path(f"undo.json.tmp.{os.getpid()}")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entry, f)
    os.replace(tmp, data_path("undo.json"))


def load_undo():
    try:
        with open(data_path("undo.json"), "r", encoding="utf-8") as f:
            entry = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(entry, dict) or time.time() - entry.get("at", 0) > UNDO_WINDOW:
        return None
    return entry


def clear_undo():
    try:
        os.remove(data_path("undo.json"))
    except FileNotFoundError:
        pass


UNDO_ICON = "/System/Library/CoreServices/CoreTypes.bundle/Contents/Resources/BackwardArrowIcon.icns"


def undo_items():
    entry = load_undo()
    if not entry:
        return []
    mins = int((time.time() - entry["at"]) // 60)
    ago = "just now" if mins < 1 else f"{mins} min ago"
    return [
        {
            "uid": "undo-last",
            "title": f"Undo: {entry['verb']} " + (entry["title"] if entry.get("items") else f"'{entry['title']}'"),
            "subtitle": f"{ago.capitalize()} · ↩ to undo · ⌥ to dismiss",
            "arg": "undo",
            "variables": {"action": "undo"},
            "mods": {"alt": {"subtitle": "Dismiss (keep the change)", "variables": {"action": "dismiss-undo"}}},
            "icon": {"path": UNDO_ICON},
            "valid": True,
        }
    ]


def same_due(a, b):
    zero = lambda s: not s or s.startswith("0001")
    if zero(a) or zero(b):
        return zero(a) and zero(b)
    return parse_api_datetime(a) == parse_api_datetime(b)


def undo_last():
    entry = load_undo()
    if not entry:
        return "Nothing to undo."
    items = entry.get("items") or [{"task_id": entry["task_id"], "prev": entry["prev"]}]
    remaining, fresh = [], {}
    for item in items:
        task_id, prev = item["task_id"], item["prev"]
        try:
            task = fetch_task(task_id)
            task.update(prev)
            fresh = api_request("POST", f"/tasks/{task_id}", body=task) or {}
            # Check only what this entry restored: a move's snapshot holds just the project.
            if (
                ("done" in prev and bool(fresh.get("done")) != bool(prev["done"]))
                or ("due_date" in prev and not same_due(fresh.get("due_date"), prev["due_date"]))
                or ("project_id" in prev and fresh.get("project_id") != prev["project_id"])
            ):
                raise ApiError(f"Undo on task {task_id} did not persist. Check Vikunja directly.")
        except ApiError:
            if len(items) == 1:
                raise
            remaining.append(item)
    invalidate_task_caches()
    trigger_bg_refresh("tasks", configured_range())
    if remaining:
        # Keep the failed ones so a second undo can retry them.
        write_undo({**entry, "items": remaining, "title": plural_tasks(len(remaining))})
        return f"Undo failed for {plural_tasks(len(remaining))} of {len(items)}; try undo again or check Vikunja."
    clear_undo()
    if len(items) > 1:
        return f"Undone: {entry['verb']} {entry['title']}"
    return f"Undone: {entry['verb']} '{entry['title']}' (due: {relative_due_label(fresh.get('due_date'))})"


def load_pending():
    try:
        with open(pending_path(), "r", encoding="utf-8") as f:
            entries = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    return [e for e in entries if isinstance(e, dict) and e.get("id") and e.get("title")]


def save_pending(entries):
    path = pending_path()
    if not entries:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entries, f)
    os.replace(tmp, path)


def queue_pending(title, due_date=None, repeat_mode=None, end_date=None):
    """Save a task that couldn't be sent. Resolves any trailing due date now, so a
    relative date ('tomorrow') keeps its original meaning when retried later."""
    title = normalize_query_text((title or "").strip())
    due_iso = ""
    end_iso = end_date.isoformat() if isinstance(end_date, datetime) else (end_date or "")
    if isinstance(due_date, datetime):
        due_iso = due_date.isoformat()
        if getattr(due_date, "end", None) is not None:
            end_iso = due_date.end.isoformat()
    elif isinstance(due_date, str) and due_date != "CLEAR":
        due_iso = due_date
    else:
        main, notes = split_notes(title)
        bare, tag = extract_project_tag(main)
        bare, parsed_due = extract_due_from_title(bare)
        if parsed_due is not None:
            main = f"{bare} @{tag}" if tag else bare
            title = f"{main} -- {notes}" if notes else main
            due_iso = parsed_due.isoformat()
            if getattr(parsed_due, "end", None) is not None:
                end_iso = parsed_due.end.isoformat()
    entries = load_pending()
    if any(e["title"] == title and e.get("due", "") == due_iso and e.get("repeat_mode", "") == (repeat_mode or "") for e in entries):
        return
    entries.append({"id": f"{int(time.time() * 1000):x}", "title": title, "due": due_iso, "end": end_iso, "repeat_mode": repeat_mode or "", "saved_at": time.time()})
    save_pending(entries)


def create_task_or_queue(title, due_date=None, repeat_mode=None, end_date=None):
    """create_task, but keep the title for a later retry if the server is unreachable."""
    try:
        return create_task(title, due_date, repeat_mode, end_date)
    except NetworkError as e:
        queue_pending(title, due_date, repeat_mode, end_date)
        raise NetworkError(f"{e}. Saved the task; open the task list to retry it.") from None


PENDING_ICON = "/System/Library/CoreServices/CoreTypes.bundle/Contents/Resources/AlertCautionBadgeIcon.icns"


def pending_items():
    items = []
    now = time.time()
    for e in load_pending():
        mins = max(0, int((now - e.get("saved_at", now)) // 60))
        ago = "just now" if mins < 1 else f"{mins} min ago" if mins < 60 else f"{mins // 60} h ago" if mins < 1440 else f"{mins // 1440} d ago"
        due = f" · due {e['due'][:10]}" if e.get("due") else ""
        items.append(
            {
                "uid": f"pending-{e['id']}",
                "title": f"Retry unsent task: {e['title']}",
                "subtitle": f"Saved {ago}{due} · ↩ to retry · ⌥ to discard",
                "arg": "retry",
                "variables": {"action": "retry-pending", "pending_id": e["id"]},
                "mods": {
                    "alt": {
                        "subtitle": f"Discard saved task: '{e['title']}'",
                        "variables": {"action": "discard-pending", "pending_id": e["id"]},
                    }
                },
                "icon": {"path": PENDING_ICON},
                "valid": True,
            }
        )
    return items


def _api_time(value):
    """A datetime or ISO string as Vikunja's UTC timestamp, or None."""
    if isinstance(value, str):
        if not value or value == "CLEAR":
            return None
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def create_task(title, due_date=None, repeat_mode=None, end_date=None):
    """Create a task. With `end_date` (or a parsed time window like 'tomorrow 10-12'), the
    due date is also the start date and `end_date` the end date, so the task has a duration."""
    title = normalize_query_text((title or "").strip())
    title, notes = split_notes(title)
    if not title:
        raise ConfigError("Task title cannot be empty.")

    title, project_tag = extract_project_tag(title)
    if not title:
        raise ConfigError("Task title cannot be empty.")

    title, repeat, _ = extract_repeat_from_title(title, after_done=repeat_mode == "after_done")
    if not due_date:
        parsed_title, parsed_due = _extract_due_from_title(title)
        if parsed_due is not None:
            title, due_date = parsed_title, parsed_due
            end_date = getattr(parsed_due, "end", None) or end_date
        elif repeat is not None:
            due_date = repeat["first_due"]

    auto = None if project_tag else autofile_project(f"{title}\n{notes or ''}")
    if project_tag:
        match = match_project(project_tag, fetch_projects())
        if match is None:
            raise ConfigError(
                f"No project found matching '{project_tag}'. Try 'vproject' to list project titles."
            )
        project_id = match["id"]
    elif auto is not None:
        project_id = auto["id"]
    else:
        override = env("VIKUNJA_DEFAULT_PROJECT").strip()
        if override:
            if override.lstrip("-").isdigit():
                project_id = int(override)
            else:
                match = next(
                    (p for p in fetch_projects() if p["title"].lower() == override.lower()),
                    None,
                )
                if match is None:
                    raise ConfigError(
                        f"VIKUNJA_DEFAULT_PROJECT is set to '{override}', but no project with that "
                        f"exact title exists. Use a project ID instead, or fix the name."
                    )
                project_id = match["id"]
        else:
            user = fetch_user()
            project_id = user.get("settings", {}).get("default_project_id") or 0
            if not project_id:
                projects = fetch_projects()
                if not projects:
                    raise ConfigError("No default project set and no projects exist. Use 'vproject' first.")
                project_id = min(projects, key=lambda p: p["id"])["id"]

    body = {"title": title}
    if notes:
        body["description"] = "".join(f"<p>{html.escape(line)}</p>" for line in notes.splitlines() if line.strip())
    if repeat is not None:
        body["repeat_after"] = repeat["seconds"]
        body["repeat_mode"] = repeat["mode"]
    if due_date:
        if isinstance(due_date, datetime):
            dt = due_date.astimezone(timezone.utc)
            body["due_date"] = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        elif isinstance(due_date, str) and due_date != "CLEAR":
            try:
                dt = datetime.fromisoformat(due_date).astimezone(timezone.utc)
                body["due_date"] = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                pass

    start_utc, end_utc = body.get("due_date"), _api_time(end_date)
    if start_utc and end_utc and end_utc > start_utc:
        body["start_date"], body["end_date"] = start_utc, end_utc

    task = api_request("PUT", f"/projects/{project_id}/tasks", body=body)
    if not isinstance(task, dict) or "id" not in task:
        raise ApiError("Vikunja did not return a valid task after creation.")
    checks = {"title": title}
    if "due_date" in body:
        checks["due_date"] = body["due_date"]
    try:
        task = verify_task_write(task["id"], checks)
    except NetworkError:
        pass  # the PUT succeeded; don't let a failed re-read make callers retry (duplicate)
    optimistic_add_task(task)
    trigger_bg_refresh("tasks", configured_range())
    return task, project_id


def cmd_add_task(query):
    title = (query or "").strip()
    if not title:
        print("Type a task title after the keyword.")
        return
    task, project_id = create_task_or_queue(title)
    print(f"Created: {task.get('title')} (project {project_id})")


# ---------------------------------------------------------------------------

def main():
    if len(sys.argv) < 2:
        print("Usage: vikunja.py <subcommand> [query]", file=sys.stderr)
        sys.exit(1)

    sub = sys.argv[1]
    query = sys.argv[2] if len(sys.argv) > 2 else ""

    dispatch = {
        "list": lambda: cmd_list(query),
        "dispatch": cmd_dispatch,
        "batch-files": lambda: cmd_batch_files(sys.argv[2:]),
        "due-tasks": lambda: cmd_due_tasks(query),
        "due-options": lambda: cmd_due_options(query),
        "apply-due": cmd_apply_due,
        "move-options": lambda: cmd_move_options(query),
        "apply-move": cmd_apply_move,
        "projects": lambda: cmd_projects(query),
        "set-default-project": cmd_set_default_project,
        "add-task": lambda: cmd_add_task(query),
        "scopes": lambda: cmd_scopes(query),
        "scope-tasks": lambda: cmd_scope_tasks(query),
        "bg-refresh": lambda: cmd_bg_refresh(*sys.argv[2:]),
    }

    fn = dispatch.get(sub)
    if fn is None:
        print(f"Unknown subcommand: {sub}", file=sys.stderr)
        sys.exit(1)

    if sub in ("list", "due-tasks", "due-options", "move-options", "projects", "scopes", "scope-tasks"):
        run_guarded(fn)
    elif sub == "bg-refresh":
        fn()
    else:
        try:
            fn()
        except (ConfigError, ApiError) as e:
            print(f"Error: {redact(e)}")
        except Exception as e:  # noqa: BLE001
            print(f"Unexpected error: {redact(e)}")


if __name__ == "__main__":
    main()
