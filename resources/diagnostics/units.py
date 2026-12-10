"""Restrict unit reads to the selected module's installed units."""
import re

UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9@_.-]{0,119}\.(?:service|timer)\Z")


def manager(ctx):
    return ctx["prefix"] + ["systemctl"] + (["--user"] if ctx["rootless"] else [])


def listed_units(ctx, command, patterns):
    # An empty pattern match exits nonzero. The manager's basic.target lets
    # an empty discovery succeed while preserving genuine manager errors.
    output = read(manager(ctx) + [command, "--all", "--plain", "--no-legend", "--no-pager",
                                  "--", "basic.target", *patterns])
    return {line.split()[0] for line in output.splitlines() if line.strip()}


def module_units(ctx):
    if ctx["rootless"]:
        # AGENT_INSTALL_DIR follows the installed home, including custom home bases.
        script = """import os
path = os.path.join(os.environ['AGENT_INSTALL_DIR'], 'systemd/user')
try:
    names = os.listdir(path)
except FileNotFoundError:
    names = []
for name in names:
    if name.endswith(('.service', '.timer')):
        print(name)
"""
        names = read(ctx["prefix"] + ["python3", "-I", "-c", script]).splitlines()
    else:
        module = ctx["module"]
        patterns = [f"{module}.service", f"{module}-*.service", f"{module}.timer", f"{module}-*.timer",
                    f"agent@{module}.service"]
        names = listed_units(ctx, "list-unit-files", patterns)
        # A running agent instance can come from the shared agent@.service template.
        agent = f"agent@{module}.service"
        if agent in listed_units(ctx, "list-units", [agent]):
            names.add(agent)
        names = [n for n in names if n.startswith(module + "-") or n in patterns]
    if any(not UNIT_RE.fullmatch(n) for n in names):
        raise ReadError("unsupported_unit_name")
    templates = {n for n in names if n.endswith(("@.service", "@.timer"))}
    concrete = set(names) - templates
    patterns = [n.replace("@.", "@?*.") for n in sorted(templates)]
    installed = ["agent.service"] if ctx["rootless"] else []
    if patterns or installed:
        candidates = listed_units(ctx, "list-unit-files", patterns + installed)
        if patterns:
            candidates.update(listed_units(ctx, "list-units", patterns))
        for name in candidates:
            if not UNIT_RE.fullmatch(name):
                continue
            stem, suffix = name.rsplit(".", 1)
            base, _, instance = stem.partition("@")
            if name in installed or (instance and f"{base}@.{suffix}" in templates):
                concrete.add(name)
    return sorted(concrete)
