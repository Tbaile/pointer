"""Use synthetic command results at the same collector boundary as Pointer."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[2] / "resources/diagnostics"
USER = dict(module="demo1", rootless=True, prefix=["runagent", "-m", "demo1"], product="demo", node="2")
ROOT = dict(USER, rootless=False, prefix=[])
PERIOD = {"from": "2026-03-04T10:00:00Z", "to": "2026-03-04T11:00:00Z"}


def load(name):
    env = {}
    for src in ("common", "units", name):
        exec(compile((SCRIPTS / (src + ".py")).read_text(), src, "exec"), env)
    return env


def rootless_units(argv, **kwargs):
    if argv[:3] != USER["prefix"]:
        raise AssertionError(argv)
    if argv[3] == "python3":
        return "ordinary.service\nhermes@.service\nunused@.timer"
    if argv[3:5] != ["systemctl", "--user"] or "hermes@?*.service" not in argv:
        raise AssertionError(argv)
    if "list-unit-files" in argv and "agent.service" in argv:
        return "agent.service enabled\nhermes@stopped.service enabled\nhermes@.service disabled"
    if "list-units" in argv:
        return ("hermes@east.service loaded active running\n"
                "other@east.service loaded active running\nhermes@east.timer loaded active waiting")
    raise AssertionError(argv)


def rootful_units(argv, **kwargs):
    if "list-unit-files" in argv:
        return "basic.target static\ndemo1-worker.service enabled\ndemo10-worker.service enabled"
    if "list-units" in argv:
        assert argv[argv.index("--") + 1:] == ["basic.target", "agent@demo1.service"]
        return "basic.target loaded active active\nagent@demo1.service loaded active running"
    raise AssertionError(argv)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.api = load("runtime")

    def test_idle_oneshot_and_loop(self):
        data = """Id=job.service
LoadState=loaded
Type=oneshot
ActiveState=inactive
SubState=dead
Result=success
ExecMainExitTimestampMonotonic=100000
TriggeredBy=job.timer

Id=job.timer
LoadState=loaded
ActiveState=active
SubState=waiting

Id=worker.service
LoadState=loaded
Type=simple
ActiveState=activating
SubState=auto-restart
NRestarts=4
"""
        def read(argv, **kwargs):
            self.assertEqual(argv[:3], USER["prefix"])
            return data if "show" in argv else "job.service\njob.timer\nworker.service\n"
        self.api["read"] = read
        rows = self.api["unit_evidence"](USER)["units"]
        self.assertEqual([u["assessment"] for u in rows], ["scheduled_idle", "observed", "restart_loop"])
        self.assertEqual(rows[0]["timers"], {"job.timer": "active"})

    def test_rootless_show_receives_concrete_units_and_core_agent(self):
        names = ["agent.service", "hermes@east.service", "hermes@stopped.service", "ordinary.service"]
        def read(argv, **kwargs):
            if "show" not in argv:
                return rootless_units(argv)
            self.assertEqual(argv[:5], USER["prefix"] + ["systemctl", "--user"])
            self.assertEqual(argv[argv.index("--") + 1:], names)
            return "\n\n".join(f"Id={name}\nLoadState=loaded\nActiveState=" +
                               ("failed" if name == "agent.service" else "active") for name in names)
        self.api["read"] = read
        rows = self.api["unit_evidence"](USER)["units"]
        self.assertEqual([r["name"] for r in rows], names)
        self.assertEqual(rows[0]["assessment"], "failed")

    def test_agent_only_module_without_packaged_unit_directory(self):
        with tempfile.TemporaryDirectory() as install_dir:
            def read(argv, **kwargs):
                if "python3" in argv:
                    return subprocess.check_output(argv[3:], env=dict(os.environ, AGENT_INSTALL_DIR=install_dir), text=True)
                self.assertIn("list-unit-files", argv)
                self.assertIn("agent.service", argv)
                return "basic.target static\nagent.service enabled"
            self.api["read"] = read
            self.assertEqual(self.api["module_units"](USER), ["agent.service"])

    def test_rootful_isolation_and_oom(self):
        def read(argv, **kwargs):
            if argv[0] == "systemctl":
                if "show" in argv:
                    self.assertEqual(argv[argv.index("--") + 1:], ["agent@demo1.service", "demo1-worker.service"])
                    return "Id=agent@demo1.service\nLoadState=loaded\nActiveState=active"
                return rootful_units(argv)
            self.assertEqual(argv[0], "podman")
            if "ps" in argv:
                self.assertIn("name=^demo1(-|$)", argv)
                return "abcdefabcdef\n"
            return "demo1-worker|exited|42|true|"
        self.api["read"] = read
        agent = self.api["unit_evidence"](ROOT)["units"][0]
        self.assertEqual((agent["name"], agent["state"]), ("agent@demo1.service", "active"))
        row = self.api["container_evidence"](ROOT)["containers"][0]
        self.assertTrue(row["oom_killed"])
        self.assertEqual(row["restarts"], 42)

    def test_overlay_initialization_preserves_units(self):
        with self.assertRaisesRegex(self.api["ReadError"], "^storage_overlay_l_exists$"):
            self.api["read"](["sh", "-c", "echo 'configure storage: mkdir /sensitive/overlay/l: file exists' >&2; exit 1"])
        def fail(ctx):
            raise self.api["ReadError"]("storage_overlay_l_exists")
        self.api.update(unit_evidence=lambda ctx: {"units": []}, container_evidence=fail, storage_evidence=fail)
        out = self.api["collect"]({}, USER)
        self.assertEqual(out["podman"]["reason"], "storage_overlay_l_exists")
        self.assertEqual(out["filesystem"]["status"], "unavailable")
        self.assertEqual(out["systemd"]["status"], "read")

    def test_conditional_and_retained_services(self):
        flags = {"SATELLITE_CALL_TRANSCRIPTION_ENABLED": False, "SATELLITE_VOICEMAIL_TRANSCRIPTION_ENABLED": False,
                 "VOICE_AGENT_ENABLED": False, "NETHVOICE_HOTEL": False, "historical_postgresql": True,
                 "satellite_behavior": "reconcile"}
        exp = self.api["expected"]
        self.assertEqual(exp("satellite.service", flags), "inactive")
        self.assertEqual(exp("satellite-pgsql.service", flags), "active")
        self.assertEqual(exp("nethvoice-hotel-alarms.timer", flags), "inactive")
        self.assertEqual(exp("nethcti-server.service", flags), "unknown")
        self.assertEqual(exp("nethcti-server.service", dict(flags, wizard_complete=True)), "active")
        self.assertEqual(exp("nethcti-server.service", dict(flags, wizard_complete=False)), "optional")
        self.assertEqual(exp("satellite-pgsql.service", dict(flags, historical_postgresql=False,
                             SATELLITE_CALL_SUMMARY_ENABLED=False)), "inactive")
        self.assertEqual(exp("satellite-pgsql.service", dict(flags, historical_postgresql=False,
                             SATELLITE_CALL_SUMMARY_ENABLED=True)), "active")
        legacy = dict(flags, satellite_behavior="legacy", SATELLITE_CALL_SUMMARY_ENABLED=True)
        self.assertEqual(exp("satellite-pgsql.service", legacy, "disabled"), "inactive")
        self.assertEqual(exp("satellite-pgsql.service", legacy, "enabled"), "active")

    def test_feature_defaults_depend_on_release_and_successful_read(self):
        self.api["read"] = lambda argv, **kwargs: "{}" if "python3" in argv else ""
        for version, expectation in (("future", "unknown"), ("1.7.7", "inactive"),
                                     ("1.7.8", "inactive"), ("1.7.14", "inactive")):
            flags = self.api["nv_features"](dict(USER, version=version))
            self.assertEqual(self.api["expected"]("satellite.service", flags), expectation)
        def denied(argv, **kwargs):
            raise self.api["ReadError"]("denied")
        self.api["read"] = denied
        flags = self.api["nv_features"](dict(USER, version="1.7.7"))
        self.assertEqual(self.api["expected"]("satellite.service", flags), "unknown")

    def test_summary_only_postgresql_expectation_requires_verified_behavior(self):
        features = json.dumps({
            "SATELLITE_CALL_TRANSCRIPTION_ENABLED": False,
            "SATELLITE_VOICEMAIL_TRANSCRIPTION_ENABLED": False,
            "SATELLITE_CALL_SUMMARY_ENABLED": True,
            "historical_postgresql": False,
        })
        def read(argv, **kwargs):
            if "show" in argv:
                return "Id=satellite-pgsql.service\nLoadState=loaded\nActiveState=inactive\nUnitFileState=disabled"
            return features if "python3" in argv else ""
        self.api.update(read=read, module_units=lambda ctx: ["satellite-pgsql.service"])
        for version, expected, assessment in (
            ("1.7.7", "inactive", "expected"), ("1.7.8", "inactive", "expected"),
            ("1.7.14", "inactive", "expected"), ("1.8.8-testing.25", "active", "unexpected_state"),
            ("unverified", "unknown", "observed"),
        ):
            with self.subTest(version=version):
                row = self.api["unit_evidence"](dict(USER, product="nethvoice", version=version))["units"][0]
                self.assertEqual((row["expected"], row["assessment"]), (expected, assessment))

    def test_wizard_reads_configured_mariadb_tcp_endpoint(self):
        def read(argv, **kwargs):
            if "python3" in argv:
                return "{}"
            self.assertEqual(argv[:-1], USER["prefix"] + ["podman", "exec", "mariadb", "sh", "-c"])
            self.assertIn("--protocol=TCP", argv[-1])
            self.assertIn('-h 127.0.0.1 -P "$NETHVOICE_MARIADB_PORT" -u "$AMPDBUSER"', argv[-1])
            return "10\n"
        self.api["read"] = read
        flags = self.api["nv_features"](dict(USER, version="1.7.7"))
        for unit in ("nethcti-server.service", "nethcti-middleware.service"):
            self.assertEqual(self.api["expected"](unit, flags), "active")

    def test_graphroot_filesystem_utilization(self):
        with tempfile.TemporaryDirectory() as root:
            def read(argv, **kwargs):
                if argv[0] == "findmnt":
                    self.assertIn(root, argv)
                    return '{"filesystems":[{"target":"/mnt/custom","source":"/dev/test","fstype":"xfs"}]}'
                self.assertEqual(argv[:3], USER["prefix"])
                self.assertIn("{{.Store.GraphRoot}}", argv)
                return root
            self.api["read"] = read
            fs = self.api["storage_evidence"](USER)
            self.assertEqual(fs["mount"], "/mnt/custom")
            self.assertGreater(fs["blocks"]["total"], 0)
            self.assertIn("percent", fs["inodes"])


class LogTests(unittest.TestCase):
    def setUp(self):
        self.api = load("logs")
        self.args = dict(PERIOD, unit="freepbx.service")
        self.api["module_units"] = lambda ctx: ["freepbx.service"]
        self.ctx = dict(USER, product="nethvoice")
        mock = patch("pwd.getpwnam")
        mock.start().return_value.pw_uid = 1234
        self.addCleanup(mock.stop)

    def test_scoped_agent_and_instantiated_unit_logs(self):
        api = load("logs")
        for unit in ("agent.service", "hermes@east.service", "hermes@stopped.service"):
            def read(argv, **kwargs):
                if argv[0] == "/usr/local/bin/logcli":
                    raise api["ReadError"]("unavailable")
                if argv[0] == "journalctl":
                    self.assertIn("_SYSTEMD_USER_UNIT=" + unit, argv)
                    self.assertIn("_UID=1234", argv)
                    return ""
                return rootless_units(argv)
            api["read"] = read
            result = api["collect"](dict(self.args, unit=unit), self.ctx)
            self.assertEqual((result["source"], result["status"]), ("journal", "empty"))
        for unit in ("hermes@.service", "hermes@unknown.service", "other@east.service", "hermes@east.timer"):
            with self.assertRaisesRegex(api["ReadError"], "unscoped_unit"):
                api["collect"](dict(self.args, unit=unit), self.ctx)

    def test_empty_loki_no_journal(self):
        def read(argv, **kwargs):
            self.assertEqual(argv[0], "/usr/local/bin/logcli")
            self.assertIn('uid="1234"', argv[-1])
            self.assertIn('unit="freepbx.service"', argv[-1])
            return ""
        self.api["read"] = read
        out = self.api["collect"](self.args, self.ctx)
        self.assertEqual((out["status"], out["source"]), ("empty", "loki"))
        self.assertEqual(out["coverage"]["uid"], 1234)
        self.assertEqual(out["coverage"]["unit_field"], "_SYSTEMD_USER_UNIT")
        self.assertFalse(out["coverage"]["includes_subuids"])
        self.assertFalse(out["coverage"]["includes_manager_attributed_events"])

    def test_scoped_journal_counts_first_and_last(self):
        start, _ = self.api["time_window"](PERIOD)
        def read(argv, **kwargs):
            if argv[0] != "journalctl":
                raise self.api["ReadError"]("timeout")
            self.assertIn("_UID=1234", argv)
            self.assertIn("_SYSTEMD_USER_UNIT=freepbx.service", argv)
            return "\n".join(json.dumps({"_UID": "1234", "_SYSTEMD_USER_UNIT": "freepbx.service",
                "__REALTIME_TIMESTAMP": str(int(start.timestamp() + n) * 1000000), "MESSAGE": "Too many open files private"})
                for n in (40, 100))
        self.api["read"] = read
        out = self.api["collect"](self.args, self.ctx)
        self.assertEqual(out["source"], "journal")
        self.assertEqual(out["loki_failure"], "timeout")
        self.assertEqual(out["categories"]["file_descriptor_limit"],
                         {"count": 2, "first": "2026-03-04T10:00:40+00:00", "last": "2026-03-04T10:01:40+00:00"})
        self.assertNotIn("private", str(out))

    def test_oversized_journal_message_preserves_other_records(self):
        def read(argv, **kwargs):
            if argv[0] != "journalctl":
                raise self.api["ReadError"]("read_failed")
            return "\n".join(json.dumps({
                "_UID": "1234", "_SYSTEMD_USER_UNIT": "freepbx.service",
                "__REALTIME_TIMESTAMP": "1772618400000000", "MESSAGE": message,
            }) for message in ("Out of memory", None, "Out of memory"))
        self.api["read"] = read
        out = self.api["collect"](self.args, self.ctx)
        self.assertEqual((out["status"], out["records_scanned"]), ("capped", 3))
        self.assertEqual(out["categories"]["out_of_memory"]["count"], 2)

    def test_rootful_agent_log_is_scoped(self):
        api = load("logs")
        def read(argv, **kwargs):
            if argv[0] == "systemctl":
                return rootful_units(argv)
            self.assertIn('uid="0"', argv[-1])
            self.assertIn('unit="_SYSTEMD_UNIT"', argv[-1])
            self.assertIn('unit="agent@demo1.service"', argv[-1])
            return ""
        api["read"] = read
        result = api["collect"](dict(self.args, unit="agent@demo1.service"), ROOT)
        self.assertEqual((result["source"], result["status"]), ("loki", "empty"))

    def test_all_sources_use_half_open_windows(self):
        start, end = self.api["time_window"](PERIOD)
        for source in ("loki", "journal", "asterisk_full"):
            with self.subTest(source=source):
                def read(argv, **kwargs):
                    if "printenv" in argv:
                        return "UTC"
                    if source == "asterisk_full":
                        return "complete\n[2026-03-04 10:00:00] Out of memory\n[2026-03-04 11:00:00] Out of memory"
                    if argv[0] == "journalctl":
                        self.assertIn("--until=2026-03-04 10:59:59.999999 UTC", argv)
                        return "\n".join(json.dumps({
                            "_UID": "1234", "_SYSTEMD_USER_UNIT": "freepbx.service",
                            "__REALTIME_TIMESTAMP": str(int(t.timestamp()) * 1000000), "MESSAGE": "Out of memory",
                        }) for t in (start, end))
                    if source == "journal":
                        raise self.api["ReadError"]("read_failed")
                    self.assertIn("--to=" + end.isoformat(), argv)
                    return "\n".join(json.dumps({"timestamp": t.isoformat(), "line": "Out of memory"}) for t in (start, end))
                self.api["read"] = read
                args = dict(self.args, source="asterisk_full") if source == "asterisk_full" else self.args
                result = self.api["collect"](args, self.ctx)
                self.assertEqual(result["source"], source)
                self.assertEqual(result["categories"]["out_of_memory"],
                                 {"count": 1, "first": start.isoformat(), "last": start.isoformat()})

    def test_mismatched_unit_or_uid(self):
        for uid, unit in (("1000", "freepbx.service"), ("1234", "other.service")):
            def read(argv, **kwargs):
                if argv[0] != "journalctl":
                    raise self.api["ReadError"]("read_failed")
                return json.dumps({"_UID": uid, "_SYSTEMD_USER_UNIT": unit})
            self.api["read"] = read
            with self.assertRaisesRegex(self.api["ReadError"], "journal_scope_mismatch"):
                self.api["collect"](self.args, self.ctx)

    def test_line_and_byte_caps(self):
        line = json.dumps({"timestamp": PERIOD["from"], "line": "Out of memory"})
        for count in (500, 501):
            self.api["read"] = lambda *a, **k: "\n".join([line] * count)
            out = self.api["collect"](self.args, self.ctx)
            self.assertEqual(out["truncated"], count > 500)
            self.assertEqual(out["categories"]["out_of_memory"]["count"], 500)
        def read(argv, **kwargs):
            if "--limit=501" in argv:
                raise self.api["ReadError"]("output_limit")
            return line
        self.api["read"] = read
        self.assertEqual(self.api["collect"](self.args, self.ctx)["status"], "capped")

    def test_failed_fallback(self):
        def read(argv, **kwargs):
            raise self.api["ReadError"]("denied" if argv[0] == "journalctl" else "read_failed")
        self.api["read"] = read
        with self.assertRaisesRegex(self.api["ReadError"], "denied"):
            self.api["collect"](self.args, self.ctx)

    def test_asterisk_fixed_scoped_source(self):
        def read(argv, **kwargs):
            self.assertEqual(argv[:3], self.ctx["prefix"])
            if "printenv" in argv:
                return "Europe/Rome"
            self.assertIn("freepbx", argv)
            return "capped\n[2026-03-04 11:15:00] No translator path exists\n[2026-03-04 11:50:00] ordinary"
        self.api["read"] = read
        out = self.api["collect"](dict(self.args, source="asterisk_full"), self.ctx)
        self.assertEqual(out["categories"]["media_negotiation"]["first"], "2026-03-04T10:15:00+00:00")
        self.assertEqual(out["status"], "capped")

    def test_dst_fold_affects_only_matching_full_log_windows(self):
        args = dict(self.args, source="asterisk_full")
        def read(argv, **kwargs):
            if "printenv" in argv:
                return "Europe/Rome"
            return ("complete\n[2026-10-25 02:30:00] Out of memory\n"
                    "[2026-10-26 10:30:00] No translator path exists")
        self.api["read"] = read
        result = self.api["collect"](dict(args, **{"from": "2026-10-26T09:00:00Z", "to": "2026-10-26T10:00:00Z"}), self.ctx)
        self.assertEqual(result["status"], "read")
        self.assertEqual(set(result["categories"]), {"media_negotiation"})
        for hour in ("00", "01"):
            window = {"from": f"2026-10-25T{hour}:25:00Z", "to": f"2026-10-25T{hour}:30:00Z"}
            self.assertEqual(self.api["collect"](dict(args, **window), self.ctx)["status"], "empty")
            window = {"from": f"2026-10-25T{hour}:30:00Z", "to": f"2026-10-25T{hour}:35:00Z"}
            with self.assertRaisesRegex(self.api["ReadError"], "ambiguous_full_log_timestamp"):
                self.api["collect"](dict(args, **window), self.ctx)

    def test_unscoped_unit_and_invalid_window(self):
        for args in (dict(self.args, unit="unrelated.service"), dict(self.args, to="2026-03-06T11:00:00Z")):
            with self.assertRaises(self.api["ReadError"]):
                self.api["collect"](args, self.ctx)


if __name__ == "__main__":
    unittest.main()
