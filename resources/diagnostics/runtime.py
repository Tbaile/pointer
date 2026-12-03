"""Passive runtime evidence from the selected module's manager and Podman store."""
import json
import os
import re

SHOW = "Id,LoadState,Type,ActiveState,SubState,Result,NRestarts,TriggeredBy,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime,ExecMainExitTimestampMonotonic"
INSPECT = "{{.Name}}|{{.State.Status}}|{{.RestartCount}}|{{.State.OOMKilled}}|{{if .State.Healthcheck}}{{.State.Healthcheck.Status}}{{end}}"
SATELLITE_BEHAVIOR = {
    "1.7.7": "legacy",
    "1.7.8": "legacy",
    "1.7.14": "legacy",
    "1.8.8-testing.25": "reconcile",
}


def nv_features(ctx):
    behavior = SATELLITE_BEHAVIOR.get(ctx["version"])
    keys = ["NETHVOICE_HOTEL", "SATELLITE_CALL_TRANSCRIPTION_ENABLED", "SATELLITE_VOICEMAIL_TRANSCRIPTION_ENABLED",
            "SATELLITE_CALL_SUMMARY_ENABLED", "VOICE_AGENT_ENABLED"]
    # Read only the feature flags and the persisted reconciliation bit. A
    # summary-only installation can have a volume without transcription history.
    script = """import json, os, sys
values = {k: {'true': True, 'false': False}.get(os.environ[k].lower()) for k in sys.argv[1:] if k in os.environ}
try:
    fd = os.open(os.path.join(os.environ['AGENT_STATE_DIR'], 'satellite-applied.json'),
                 os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as f:
        raw = f.read(16385)
    state = json.loads(raw) if len(raw) <= 16384 else {}
    if isinstance(state, dict) and not state.get('applying') and type(state.get('historical_postgresql')) is bool:
        values['historical_postgresql'] = state['historical_postgresql']
except (KeyError, OSError, ValueError):
    pass
print(json.dumps(values))
"""
    try:
        flags = json.loads(read(ctx["prefix"] + ["python3", "-I", "-c", script, *keys]))
        if not isinstance(flags, dict):
            flags = {}
        elif behavior == "legacy":
            # The tagged read actions default these fields to False when absent.
            for key in keys[:4]:
                flags.setdefault(key, False)
    except (ReadError, ValueError):
        flags = {}
    flags["satellite_behavior"] = behavior
    try:
        wizard = read(ctx["prefix"] + ["podman", "exec", "mariadb", "sh", "-c",
                      'MYSQL_PWD="$AMPDBPASS" exec mariadb --protocol=TCP --connect-timeout=2 '
                      '-h 127.0.0.1 -P "$NETHVOICE_MARIADB_PORT" -u "$AMPDBUSER" '
                      '-BN asterisk -e "SELECT step FROM rest_wizard LIMIT 2"'])
        flags["wizard_complete"] = int(wizard.strip()) >= 10 if wizard.strip().isdigit() else None
    except ReadError:
        pass
    return flags


def any_enabled(values):
    return True if True in values else (False if all(v is False for v in values) else None)


def expected(name, flags, enabled=None):
    trans = [flags.get("SATELLITE_CALL_TRANSCRIPTION_ENABLED"), flags.get("SATELLITE_VOICEMAIL_TRANSCRIPTION_ENABLED")]
    behavior = flags.get("satellite_behavior")
    satellite = database = transcription = None
    if behavior == "legacy":
        # Legacy set-integrations keeps the previously enabled database
        # running when transcription is switched off. Summary has no service gate.
        satellite = transcription = any_enabled(trans)
        database = any_enabled(trans + [{"enabled": True, "disabled": False}.get(enabled)])
    elif behavior == "reconcile":
        transcription = any_enabled(trans)
        satellite = any_enabled(trans + [flags.get("VOICE_AGENT_ENABLED")])
        database = any_enabled(trans + [flags.get("historical_postgresql"), flags.get("SATELLITE_CALL_SUMMARY_ENABLED")])
    conditional = {
        "satellite.service": satellite,
        "satellite-mqtt.service": transcription, "satellite-recordings-cleanup.timer": transcription,
        "satellite-pgsql.service": database,
        "nethvoice-hotel-alarms.timer": flags.get("NETHVOICE_HOTEL"),
    }
    if name in ("nethcti-server.service", "nethcti-middleware.service"):
        return {True: "active", False: "optional", None: "unknown"}[flags.get("wizard_complete")]
    if name not in conditional:
        return None
    return {True: "active", False: "inactive", None: "unknown"}[conditional[name]]


def unit_evidence(ctx):
    names = module_units(ctx)
    selected = names[:64]
    data = read(manager(ctx) + ["show", "--all", "--no-pager", "--property=" + SHOW, "--", *selected],
                limit=131072) if selected else ""
    units = {}
    for block in data.strip().split("\n\n"):
        p = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if p.get("Id") in selected:
            units[p["Id"]] = p
    if selected and not units:
        raise ReadError("invalid_systemd_response")
    flags = nv_features(ctx) if ctx["product"] == "nethvoice" and ctx["rootless"] else None
    rows = []
    for name in selected:
        p = units.get(name, {})
        if p.get("LoadState") != "loaded":
            rows.append({"name": name, "assessment": "missing" if p.get("LoadState") == "not-found" else "unavailable"})
            continue
        row = {"name": name, "type": p.get("Type") or name.rsplit(".", 1)[1],
               "state": p.get("ActiveState"), "substate": p.get("SubState"), "last_result": p.get("Result"),
               "enabled": p.get("UnitFileState"), "restarts": int(p["NRestarts"]) if p.get("NRestarts", "").isdigit() else None}
        timers = [t for t in p.get("TriggeredBy", "").split() if t in names and t.endswith(".timer")]
        if timers:
            row["timers"] = {t: units.get(t, {}).get("ActiveState") for t in timers}
        if name.endswith(".timer"):
            row.update(last_trigger=p.get("LastTriggerUSec") or None, next_trigger=p.get("NextElapseUSecRealtime") or None)
        expectation = expected(name, flags, row["enabled"]) if flags is not None else None
        if expectation:
            row["expected"] = expectation
        if row["substate"] == "auto-restart":
            assessment = "restart_loop" if (row["restarts"] or 0) > 1 else "restarting"
        elif row["state"] == "failed" or row["last_result"] not in (None, "", "success"):
            assessment = "failed"
        elif row["type"] == "oneshot" and row["state"] == "inactive" and "active" in row.get("timers", {}).values():
            assessment = ("scheduled_idle" if row["last_result"] == "success" and p.get("ExecMainExitTimestampMonotonic", "0") != "0"
                          else "awaiting_run")
        elif expectation in ("active", "inactive"):
            assessment = "expected" if row["state"] == expectation else "unexpected_state"
        else:
            assessment = "observed"
        row["assessment"] = assessment
        rows.append(row)
    return {"units": rows, "truncated": len(names) > len(selected)}


def container_evidence(ctx):
    podman = ctx["prefix"] + ["podman"]
    scope = [] if ctx["rootless"] else ["--filter", "name=^" + re.escape(ctx["module"]) + "(-|$)"]
    ids = read(podman + ["ps", "-a", *scope, "--format", "{{.ID}}"]).splitlines()
    if any(not re.fullmatch("[0-9a-f]{12,64}", i) for i in ids):
        raise ReadError("invalid_podman_inventory")
    output = read(podman + ["container", "inspect", "--format", INSPECT, "--", *ids[:64]]) if ids else ""
    rows = []
    for line in output.splitlines():
        m = re.fullmatch(r"/?([\w.-]{1,128})\|([a-z]+)\|(\d{1,10})\|(true|false)\|(healthy|unhealthy|starting|)", line)
        if not m:
            raise ReadError("invalid_podman_inspect")
        name, state, restarts, oom, health = m.groups()
        if not ctx["rootless"] and name != ctx["module"] and not name.startswith(ctx["module"] + "-"):
            raise ReadError("unscoped_container")
        rows.append({"name": name, "state": state, "health": health or None, "restarts": int(restarts), "oom_killed": oom == "true"})
    if len(rows) != len(ids[:64]):
        raise ReadError("incomplete_podman_inspect")
    return {"containers": rows, "truncated": len(ids) > 64}


def storage_evidence(ctx):
    root = read(ctx["prefix"] + ["podman", "info", "--format", "{{.Store.GraphRoot}}"]).strip()
    if not os.path.isabs(root) or not os.path.isdir(root):
        raise ReadError("graphroot_unavailable")
    mounts = json.loads(read(["findmnt", "--json", "-T", root, "-o", "TARGET,SOURCE,FSTYPE"]))["filesystems"]
    fs = os.statvfs(root)
    def usage(total, free, avail):
        used = total - free
        return {"total": total, "available": avail, "used": used,
                "percent": round(100 * used / (used + avail), 2) if used + avail else None}
    return {"graph_root": root, "mount": mounts[0]["target"], "device": mounts[0]["source"], "filesystem": mounts[0]["fstype"],
            "block_size": fs.f_frsize, "blocks": usage(fs.f_blocks, fs.f_bfree, fs.f_bavail),
            "inodes": usage(fs.f_files, fs.f_ffree, fs.f_favail)}


def collect(params, ctx):
    report = {}
    for source, fetch in (("systemd", unit_evidence), ("podman", container_evidence), ("filesystem", storage_evidence)):
        try:
            report[source] = {"status": "read", **fetch(ctx)}
        except ReadError as e:
            report[source] = {"status": "unavailable", "reason": e.code}
        except (ValueError, KeyError, IndexError, OSError):
            report[source] = {"status": "unavailable", "reason": "invalid_source_data"}
    if all(layer["status"] == "unavailable" for layer in report.values()):
        raise ReadError(next((v["reason"] for v in report.values() if v["reason"] == "storage_overlay_l_exists"), "runtime_unavailable"))
    return {"context": "rootless" if ctx["rootless"] else "rootful", **report}
