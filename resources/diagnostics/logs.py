"""Fixed error categories. Unstructured messages never leave the target."""
import datetime
import json
import pwd
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = datetime.timezone.utc
EPOCH = datetime.datetime(1970, 1, 1, tzinfo=UTC)
LINE_LIMIT = 500
BYTE_LIMIT = 1024 * 1024
PATTERNS = {
    "out_of_memory": r"out of memory|oom[- ]kill(?:ed|er)?|killed process .*oom",
    "storage_overlay_l_exists": r"configure storage: mkdir [^\n]*/overlay/l: file exists",
    "storage_full": r"no space left on device|disk quota exceeded",
    "storage_io": r"\bi/o error\b|buffer i/o error|remounting filesystem read-only",
    "file_descriptor_limit": r"too many open files",
    "service_failure": r"failed with result ['\"]?(?:exit-code|oom-kill|signal|core-dump|timeout)|start request repeated too quickly",
    "channel_allocation": r"channel allocation failed|unable to create channel of type",
    "rtp_allocation": r"(?:couldn't allocate a port for|failed to setup|no remote address on instance|unable to (?:allocate|create)|failed to create a new socket for).*\brtp\b|no rtp engine was found|rtp no remote address",
    "media_negotiation": r"couldn't negotiate stream|no translator path exists|failed to create srtp session|srtp (?:un)?protect",
    "socket_failure": r"cannot create socket",
    "missing_audio_file": r"file .* does not exist in any format|unable to open .*format",
}
CATEGORIES = {name: re.compile(pattern, re.I) for name, pattern in PATTERNS.items()}


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)", value):
        raise ValueError("invalid timestamp")
    # logcli can emit nanoseconds; Python before 3.11 accepts only 3 or 6 digits.
    value = re.sub(r"\.(\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), value)
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def time_window(params):
    try:
        end = timestamp(params["to"]) if "to" in params else datetime.datetime.now(UTC)
        start = timestamp(params["from"]) if "from" in params else end - datetime.timedelta(hours=1)
    except ValueError:
        raise ReadError("invalid_time_window")
    if not datetime.timedelta(0) < end - start <= datetime.timedelta(hours=24):
        raise ReadError("invalid_time_window")
    return start, end


def summarize(rows, truncated):
    categories = {}
    for when, message in rows[:LINE_LIMIT]:
        if not isinstance(message, str):
            raise ReadError("unsupported_log_format")
        if len(message) > 4096:
            message = message[:4096]
            truncated = True
        for name, pattern in CATEGORIES.items():
            if pattern.search(message):
                entry = categories.setdefault(name, {"count": 0, "first": when, "last": when})
                entry["count"] += 1
                entry["first"] = min(entry["first"], when)
                entry["last"] = max(entry["last"], when)
    for entry in categories.values():
        for key in ("first", "last"):
            entry[key] = entry[key].astimezone(UTC).isoformat()
    capped = truncated or len(rows) > LINE_LIMIT
    return {"status": "capped" if capped else ("read" if rows else "empty"),
            "records_scanned": min(len(rows), LINE_LIMIT), "truncated": capped, "categories": categories}


def scoped_records(source, ctx, unit, uid, start, end):
    field = "_SYSTEMD_USER_UNIT" if ctx["rootless"] else "_SYSTEMD_UNIT"
    if source == "loki":
        # api-server-logs formats away the trusted journal fields. Use its logcli
        # transport and module selector, preserving exact scope before formatting.
        query = ('{module_id=' + json.dumps(ctx["module"]) + ',node_id=' + json.dumps(str(ctx["node"])) + '}'
                 + ' | json uid="_UID",unit="' + field + '",msg="MESSAGE" | __error__=""'
                 + ' | uid=' + json.dumps(str(uid)) + ' | unit=' + json.dumps(unit) + ' | line_format "{{.msg}}"')
        cmd = ["/usr/local/bin/logcli", "query", "-q", "--no-labels", "--output=jsonl",
               "--from=" + start.isoformat(), "--to=" + end.isoformat(), query]
        limit_option = "--limit="
    else:
        # journalctl includes --until, so stop at the last microsecond in the window.
        until = end - datetime.timedelta(microseconds=1)
        cmd = ["journalctl", "--quiet", "--no-pager", "--output=json", "--output-fields=MESSAGE,_UID," + field,
               "--since=" + start.strftime("%Y-%m-%d %H:%M:%S.%f UTC"),
               "--until=" + until.strftime("%Y-%m-%d %H:%M:%S.%f UTC"),
               "_UID=" + str(uid), field + "=" + unit]
        limit_option = "--lines="
    limit = LINE_LIMIT + 1
    while limit:
        try:
            raw = read(cmd[:2] + [limit_option + str(limit)] + cmd[2:], limit=BYTE_LIMIT)
            break
        except ReadError as exc:
            if exc.code != "output_limit":
                raise
            limit //= 2
    if not limit:
        return summarize([], True)
    rows = []
    truncated = limit < LINE_LIMIT + 1
    for line in raw.splitlines():
        try:
            data = json.loads(line)
            if source == "loki":
                when, msg = timestamp(data["timestamp"]), data["line"]
            else:
                if data["_UID"] != str(uid) or data[field] != unit:
                    raise ReadError("journal_scope_mismatch")
                when = EPOCH + datetime.timedelta(microseconds=int(data["__REALTIME_TIMESTAMP"]))
                msg = data["MESSAGE"]
            if when == end:
                continue
            if not start <= when < end:
                raise ReadError("invalid_log_record")
            # journalctl's JSON format omits fields over 4 KiB as null.
            if source == "journal" and msg is None:
                msg = ""
                truncated = True
            if not isinstance(msg, str):
                raise ReadError("invalid_log_record")
            rows.append((when, msg))
        except (ValueError, KeyError, TypeError, OverflowError):
            raise ReadError("unsupported_log_format")
    # On a byte-limited retry, the smaller prefix is a lower bound even when
    # every returned row fits. An exact 500 rows in an unrestricted read is complete.
    return summarize(rows, truncated)


FULL_TAIL = """import os, stat, sys
fd = os.open('/var/log/asterisk/full', os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
with os.fdopen(fd, 'rb') as f:
    s = os.fstat(fd)
    if not stat.S_ISREG(s.st_mode): raise ValueError('not regular')
    start = max(0, s.st_size - 1048576)
    f.seek(start)
    data = f.read(min(s.st_size, 1048576))
    if len(data) != min(s.st_size, 1048576): raise ValueError('file changed')
    if start: data = data.partition(b'\\n')[2]
    sys.stdout.buffer.write((b'capped\\n' if start else b'complete\\n') + data)
"""


def full_log(ctx, start, end):
    if ctx["product"] != "nethvoice" or not ctx["rootless"]:
        raise ReadError("wrong_module_type")
    try:
        zone = ZoneInfo(read(ctx["prefix"] + ["printenv", "TIMEZONE"]).strip())
    except (ZoneInfoNotFoundError, ValueError):
        raise ReadError("unknown_full_log_timezone")
    raw = read(ctx["prefix"] + ["podman", "exec", "freepbx", "python3", "-I", "-c", FULL_TAIL], limit=BYTE_LIMIT + 20)
    marker, sep, body = raw.partition("\n")
    if not sep or marker not in ("capped", "complete"):
        raise ReadError("unsupported_log_format")
    rows = []
    undated = 0
    dated = 0
    for line in reversed(body.splitlines()):
        if not line.strip():
            continue
        m = re.match(r"^\[(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d{1,6})?)\]", line)
        if not m:
            # Headers, continuations and custom timestamps cannot be placed
            # in the requested window. Expose that gap without quoting them.
            undated += 1
            continue
        try:
            local = datetime.datetime.fromisoformat(m[1]).replace(tzinfo=zone)
            when = local.astimezone(UTC)
            other = local.replace(fold=1).astimezone(UTC)
        except ValueError:
            raise ReadError("unsupported_full_log_timestamp")
        dated += 1
        if when != other and (start <= when < end or start <= other < end):
            raise ReadError("ambiguous_full_log_timestamp")
        if start <= when < end:
            rows.append((when, line[m.end():]))
            if len(rows) > LINE_LIMIT:
                break
    if undated and not dated:
        raise ReadError("unsupported_full_log_timestamp")
    result = summarize(rows, marker == "capped" or undated > 0)
    if undated:
        result["undated_lines"] = undated
    return result


def collect(params, ctx):
    unit = params["unit"]
    start, end = time_window(params)
    if unit not in module_units(ctx):
        raise ReadError("unscoped_unit")
    fallback = None
    if params.get("source", "auto") == "asterisk_full":
        if unit != "freepbx.service":
            raise ReadError("wrong_asterisk_unit")
        source, result = "asterisk_full", full_log(ctx, start, end)
    else:
        try:
            uid = pwd.getpwnam(ctx["module"]).pw_uid if ctx["rootless"] else 0
        except KeyError:
            raise ReadError("module_uid_unavailable")
        if ctx["rootless"] and uid == 0:
            raise ReadError("module_uid_unavailable")
        source = "loki"
        try:
            result = scoped_records(source, ctx, unit, uid, start, end)
        except ReadError as exc:
            # A parser failure or a denied source cannot authorize a broader fallback.
            if exc.code not in ("read_failed", "unavailable", "timeout"):
                raise
            fallback = exc.code
            source = "journal"
            result = scoped_records(source, ctx, unit, uid, start, end)
        result["coverage"] = {
            "uid_field": "_UID", "uid": uid,
            "unit_field": "_SYSTEMD_USER_UNIT" if ctx["rootless"] else "_SYSTEMD_UNIT",
            "match": "exact_emitting_uid_and_unit",
            "includes_subuids": False, "includes_manager_attributed_events": False,
        }
    return {"source": source, "unit": unit, "from": start.isoformat(), "to": end.isoformat(),
            **({"loki_failure": fallback} if fallback else {}), **result}
