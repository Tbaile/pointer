"""Restrict unit reads to the selected module's installed units."""
import re

UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9@_.-]{0,119}\.(?:service|timer)\Z")


def manager(ctx):
    return ctx["prefix"] + ["systemctl"] + (["--user"] if ctx["rootless"] else [])


def module_units(ctx):
    if ctx["rootless"]:
        # AGENT_INSTALL_DIR follows the installed home, including custom home bases.
        script = ("import os; path=os.path.join(os.environ['AGENT_INSTALL_DIR'],'systemd/user'); "
                  "print('\\n'.join(n for n in os.listdir(path) if n.endswith(('.service','.timer'))))")
        names = read(ctx["prefix"] + ["python3", "-I", "-c", script]).splitlines()
    else:
        module = ctx["module"]
        patterns = [f"{module}.service", f"{module}-*.service", f"{module}.timer", f"{module}-*.timer",
                    f"agent@{module}.service"]
        listing = read(manager(ctx) + ["list-unit-files", "--plain", "--no-legend", "--no-pager", *patterns])
        names = [line.split()[0] for line in listing.splitlines() if line.strip()]
        names = [n for n in names if n.startswith(module + "-") or n in patterns]
    if any(not UNIT_RE.fullmatch(n) for n in names):
        raise ReadError("unsupported_unit_name")
    return sorted(set(names))
