"""Fixed read primitives shared by the inline Pointer NS8 diagnostics."""
import datetime
import json
import os
import re
import selectors
import signal
import subprocess
import time


# Leave time for serialization and the support-bot transport after partial reads.
READ_DEADLINE = None


class ReadError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def read(argv, limit=65536, timeout=5, stdin=None, expected_failure=None):
    """Bound time and bytes while reading. Never propagate remote stderr."""
    deadline = time.monotonic() + timeout
    if READ_DEADLINE is not None:
        deadline = min(deadline, READ_DEADLINE)
        if time.monotonic() >= deadline:
            raise ReadError('timeout')
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                                env=dict(os.environ, LC_ALL='C', SYSTEMD_COLORS='0'))
    except OSError:
        raise ReadError('unavailable')
    completed = False
    chunks = [bytearray(), bytearray()]
    try:
        with selectors.DefaultSelector() as streams:
            streams.register(proc.stdout, selectors.EVENT_READ, 0)
            streams.register(proc.stderr, selectors.EVENT_READ, 1)
            if stdin is not None:
                pending = memoryview(stdin.encode())
                streams.register(proc.stdin, selectors.EVENT_WRITE, 2)
            while streams.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReadError('timeout')
                for key, _ in streams.select(remaining):
                    if key.data == 2:
                        try:
                            pending = pending[os.write(key.fd, pending[:4096]):]
                        except BrokenPipeError:
                            pending = b''
                        if not pending:
                            streams.unregister(key.fileobj)
                            key.fileobj.close()
                        continue
                    buf = chunks[key.data]
                    piece = os.read(key.fd, min(8192, limit + 1 - len(buf)))
                    if piece:
                        buf.extend(piece)
                        if len(buf) > limit:
                            raise ReadError('output_limit')
                    else:
                        streams.unregister(key.fileobj)
            code = proc.wait(timeout=max(0.01, deadline - time.monotonic()))
        completed = True
        if code:
            if expected_failure is not None:
                output = chunks[0].decode('utf-8', 'replace').strip()
                if expected_failure.fullmatch(output):
                    return output
            err = chunks[1].decode('utf-8', 'replace').lower()
            if 'configure storage: mkdir ' in err and '/overlay/l: file exists' in err:
                raise ReadError('storage_overlay_l_exists')
            if 'permission denied' in err or 'access denied' in err:
                raise ReadError('denied')
            raise ReadError('read_failed')
        return chunks[0].decode('utf-8')
    except subprocess.TimeoutExpired:
        raise ReadError('timeout')
    finally:
        if not completed:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream:
                stream.close()


# Use Core's own Python environment. Read-only replica access must also work
# when the rootful Podman store cannot initialize to exec the redis container.
REPLICA_READ = """import agent, json, sys
rdb = agent.redis_connect(use_replica=True)
reads = {'HGET': rdb.hget, 'HGETALL': rdb.hgetall, 'SMEMBERS': rdb.smembers}
value = reads[sys.argv[1]](*sys.argv[2:])
print(json.dumps(sorted(value) if isinstance(value, set) else value))
"""


def replica(*args, limit=4096):
    raw = read(['/usr/local/agent/pyenv/bin/python3', '-I', '-c', REPLICA_READ, *args], limit=limit)
    try:
        return json.loads(raw)
    except ValueError:
        raise ReadError('invalid_inventory')


def module_context(module):
    with open('/var/lib/nethserver/node/state/agent.env', encoding='utf-8') as env:
        node = re.search(r'^AGENT_ID=node/(\d+)$', env.read(65536), re.M)
    location = replica('HGET', 'cluster/module_node', module)
    if location is None:
        raise ReadError('unknown_module')
    if not node or node[1] != location:
        raise ReadError('module_not_local')
    key = 'module/' + module
    flags = replica('SMEMBERS', key + '/flags')
    if not isinstance(flags, list) or len({'rootless', 'rootfull'}.intersection(flags)) != 1:
        raise ReadError('unknown_context')
    rootless = 'rootless' in flags
    image = replica('HGET', key + '/environment', 'IMAGE_URL')
    # cluster.modules.list_installed takes the product and version from IMAGE_URL.
    tag = re.fullmatch(r'.+/([a-z0-9._-]+):([a-zA-Z0-9_.-]+)', image or '')
    if not tag:
        raise ReadError('unknown_module_image')
    return dict(module=module, node=location, version=tag[2], product=tag[1], rootless=rootless,
                prefix=['runagent', '-m', module] if rootless else [])


def run_diagnostic(source, params):
    global READ_DEADLINE
    READ_DEADLINE = time.monotonic() + 21
    def terminate(signum, frame):
        raise ReadError('timeout')
    signal.signal(signal.SIGTERM, terminate)
    try:
        ctx = module_context(params['module'])
        if source in ('call_attempt', 'dialplan', 'signaling') and (ctx['product'] != 'nethvoice' or not ctx['rootless']):
            raise ReadError('wrong_module_type')
        result = collect(params, ctx)
        result.update(source=result.get('source', source), module=ctx['module'],
                      observed_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        print(json.dumps(result, separators=(',', ':'), allow_nan=False))
    except ReadError as exc:
        print(json.dumps({'failure': exc.code}))
    except Exception:
        print('{"failure":"unsupported_evidence"}')
