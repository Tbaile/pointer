"""One local NethVoice signaling path. All commands are passive fixed reads."""
from collections import Counter
import ipaddress
import json
import re

PORTS = {
    'tcp': ('Asterisk SIP TCP', 'tcp', 'ASTERISK_SIP_PORT'),
    'udp': ('Asterisk SIP UDP', 'udp', 'ASTERISK_SIP_UDP_PORT'),
    'tls': ('Asterisk SIPS (TLS)', 'tcp', 'ASTERISK_SIPS_PORT'),
    'wss': ('Asterisk WSS (WebRTC)', 'tcp', 'ASTERISK_WSS_PORT'),
}


def validated_port(value):
    if re.fullmatch(r'[0-9]{1,5}', str(value)) and 0 < int(value) <= 65535:
        return int(value)
    return None


def allocations(rows, env, version):
    result = {}
    for kind, (label, proto, key) in PORTS.items():
        values = []
        sources = []
        if rows is not None:
            for row in rows:
                if row.get('name') == label:
                    values.append(row.get('port') if row.get('protocol') == proto else None)
                    sources.append('get-ports-list')
                elif kind in ('tcp', 'udp') and row.get('name') == 'Asterisk SIP':
                    if kind == 'udp' and env is not None and key in env:
                        continue
                    values.append(row.get('port') if row.get('protocol') == 'udp/tcp' else None)
                    sources.append('get-ports-list/shared')
        if env is not None and key in env:
            values.append(env[key])
            sources.append(key)
        # 1.7.7's shipped get-ports-list explicitly allocates ASTERISK_SIP_PORT
        # for udp/tcp. A separately configured UDP value always takes priority.
        if kind == 'udp' and rows is None and not values and version == '1.7.7' and 'ASTERISK_SIP_PORT' in (env or {}):
            values.append(env['ASTERISK_SIP_PORT'])
            sources.append('ASTERISK_SIP_PORT/1.7.7-shared')
        ports = {validated_port(v) for v in values}
        if not values:
            status = 'missing' if env is not None and rows is not None else 'unavailable'
        elif None in ports:
            status = 'invalid'
        elif len(ports) != 1:
            status = 'mismatched'
        elif kind == 'udp' and env is None and sources == ['get-ports-list/shared']:
            # The action can hide a dedicated, invalid configured UDP allocation.
            status = 'unavailable'
        else:
            status = 'observed'
        result[kind] = {'status': status, 'source': sources or ['get-ports-list', key]}
        if status == 'observed':
            result[kind]['port'] = ports.pop()
    return result


def route_endpoint(uri):
    # The proxy stores SIP destinations, without a user part. Do not ignore
    # unrecognized URI parameters: routing parameters such as maddr matter.
    match = re.fullmatch(r'sip:(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::([0-9]{1,5}))?(?:;transport=([a-z]+))?',
                         uri, re.I)
    if not match:
        return None
    host = match[1].lower()
    if host.startswith('['):
        try:
            host = str(ipaddress.IPv6Address(host[1:-1]))
        except ValueError:
            return None
    port = validated_port(match[2]) if match[2] is not None else 5060
    return (host, port, (match[3] or 'udp').lower()) if port else None


def socket_covers(bind, address, line):
    destination = ipaddress.ip_address(address)
    v6only = re.search(r'\bv6only:([01])\b', line)
    if bind == '*':
        # ss prints '*' for some wildcard sockets. v6only identifies AF_INET6.
        if not v6only:
            return None
        bind = '::'
    try:
        local = ipaddress.ip_address(bind.strip('[]'))
    except ValueError:
        return None
    if local.version == destination.version:
        return local.is_unspecified or local == destination
    if local.version == 6 and local.is_unspecified:
        return v6only[1] == '0' if v6only else None
    return getattr(local, 'ipv4_mapped', None) == destination


def listener_check(raw, pids, protocol, port, address=None):
    if raw is None or port is None:
        return {'status': 'unavailable'}
    states = []
    other_binds = 0
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[0] not in ('tcp', 'udp') or ':' not in fields[4]:
            return {'status': 'unavailable', 'reason': 'invalid_socket_output'}
        bind, _, local_port = fields[4].rpartition(':')
        if fields[0] != protocol or local_port != str(port):
            continue
        covers = socket_covers(bind, address, line) if address else True
        if covers is False:
            other_binds += 1
            continue
        owners = re.findall(r'\("([^"]+)",pid=([0-9]+)', line)
        if covers is None or pids is None or not owners:
            states.append('unavailable')
        elif not all(proc == 'asterisk' and pid in pids for proc, pid in owners):
            states.append('mismatched')
        else:
            states.append('owned')
    status = next((s for s in ('mismatched', 'unavailable', 'owned') if s in states),
                  'mismatched' if other_binds else 'missing')
    return {'status': status, 'socket_count': len(states) + other_binds, 'owner': 'asterisk' if status == 'owned' else None}


EMPTY_DISPATCHER = 'error: 500 - No Destination Sets'


def dispatcher_check(raw, set_id, destinations):
    if raw is None or set_id is None:
        return {'status': 'unavailable'}
    if raw.strip() == EMPTY_DISPATCHER:
        return {'status': 'missing'}
    seen_sets, live, current, pending = set(), [], None, None
    count = re.search(r'^\s*NRSETS:\s*(\d+)\s*$', raw, re.M)
    if not count:
        return {'status': 'unavailable', 'reason': 'invalid_dispatcher_output'}
    for line in raw.splitlines():
        key, _, value = line.strip().partition(':')
        value = value.strip()
        if key == 'ID':
            if not value.isdigit() or value in seen_sets or pending is not None:
                return {'status': 'unavailable'}
            current = value
            seen_sets.add(current)
        elif key == 'URI':
            if current is None or pending is not None:
                return {'status': 'unavailable'}
            pending = value
        elif key == 'FLAGS':
            if not pending or not re.fullmatch(r'[AIDTP][XP]?', value):
                return {'status': 'unavailable'}
            if current == str(set_id):
                live.append((pending, value[0]))
            pending = None
    if pending or len(seen_sets) != int(count[1]):
        return {'status': 'unavailable'}
    if not live:
        return {'status': 'missing'}
    flags = {'A': 'active', 'I': 'inactive', 'D': 'disabled', 'T': 'trying', 'P': 'probing'}
    live_endpoints = Counter(route_endpoint(uri) for uri, flag in live)
    matches = None not in live_endpoints and live_endpoints == Counter(route_endpoint(uri) for uri in destinations)
    states = [flags[flag] for uri, flag in live]
    return {'status': 'consistent' if matches and all(s == 'active' for s in states) else 'mismatched',
            'set_id': set_id, 'destination_count': len(live), 'states': sorted(set(states))}


def json_read(args, expected):
    value = json.loads(read(args))
    if not isinstance(value, expected):
        raise ValueError('invalid_shape')
    return value


def optional(operation):
    try:
        return operation()
    except (ReadError, ValueError, TypeError, KeyError):
        return None


def action(module, name, data):
    return json_read(['api-cli', 'run', 'module/' + module + '/' + name, '--data', json.dumps(data)], list)


def selected_environment(prefix):
    keys = ['NETHVOICE_HOST', 'PROXY_IP'] + [fields[2] for fields in PORTS.values()]
    code = "import json,os,sys; print(json.dumps({k:os.environ[k] for k in sys.argv[1:] if k in os.environ}))"
    return json_read(prefix + ['python3', '-c', code] + keys, dict)


# list-routes omits the dispatcher set ID. Read the selected domain and its
# destinations in one statement, preserving duplicate rows and empty sets.
ROUTE_SQL = """SELECT json_build_array(r.setid, d.destination)
FROM nethvoice_proxy_routes r LEFT JOIN dispatcher d ON d.setid=r.setid
WHERE r.route_type='domain' AND lower(r.target)=lower(:'domain') LIMIT 33;"""


def route_rows(proxy, domain):
    if not isinstance(domain, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}', domain):
        return None
    command = 'exec psql -XqAt -v ON_ERROR_STOP=1 -v "domain=$1" -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    output = read(['runagent', '-m', proxy, 'podman', 'exec', '-i', 'postgres', 'sh', '-c',
                   command, 'psql-read', domain], stdin=ROUTE_SQL)
    result = [json.loads(line) for line in output.splitlines()]
    if any(not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int
           or (row[1] is not None and not isinstance(row[1], str)) for row in result):
        return None
    return result


def local_proxy(node):
    placements = replica('HGETALL', 'cluster/module_node', limit=524288)
    if not isinstance(placements, dict):
        raise ReadError('invalid_inventory')
    ids = [mid for mid, location in placements.items()
           if location == node and re.fullmatch(r'nethvoice-proxy[0-9]+', mid)]
    if len(ids) != 1:
        return None, 'ambiguous' if ids else 'missing'
    ctx = module_context(ids[0])
    if ctx['product'] != 'nethvoice-proxy' or not ctx['rootless']:
        return None, 'mismatched'
    return ids[0], 'observed'


def collect(params, ctx):
    module = ctx['module']
    proxy, identity = optional(lambda: local_proxy(ctx['node'])) or (None, 'unavailable')
    prefix = ctx['prefix']
    env = optional(lambda: selected_environment(prefix))
    actions = optional(lambda: action(module, 'list-actions', {})) or []
    rows = optional(lambda: action(module, 'get-ports-list', {})) if 'get-ports-list' in actions else None
    if rows is not None and not all(isinstance(row, dict) for row in rows):
        rows = None
    ports = allocations(rows, env, ctx['version'])
    host = None
    providers = None
    provider_source = 'list-service-providers'
    if proxy and 'list-service-providers' in actions:
        providers = optional(lambda: action(module, 'list-service-providers',
                             {'service': 'sip', 'transport': 'tcp', 'filter': {'module_id': proxy}}))
        if providers and len(providers) == 1 and isinstance(providers[0], dict) and providers[0].get('module_id', proxy) == proxy:
            host = optional(lambda: str(ipaddress.ip_address(providers[0]['host'])))
    if proxy and providers is None:
        # The module action needs API credentials on a worker. Read only the
        # host of the same SIP advertisement from the local read-only replica.
        provider_source = 'redis/srv/tcp/sip'
        host = optional(lambda: str(ipaddress.ip_address(replica('HGET', 'module/' + proxy + '/srv/tcp/sip', 'host'))))
    configured_ip = optional(lambda: str(ipaddress.ip_address((env or {}).get('PROXY_IP'))))
    topology = 'observed' if host and host == configured_ip else 'mismatched' if host and configured_ip else 'unavailable'
    if identity != 'observed':
        topology = identity
    pids = optional(lambda: read(prefix + ['podman', 'top', 'freepbx', 'hpid', 'comm']))
    pid_set = None
    if pids and pids.splitlines()[0].split()[:1] == ['HPID']:
        pid_set = set(re.findall(r'^\s*(\d+)\s+asterisk\s*$', pids, re.M))
    selected = sorted({entry['port'] for entry in ports.values() if 'port' in entry})
    sockets = optional(lambda: read(['ss', '-Hlnpute', ' or '.join('sport = :' + str(p) for p in selected)])) if selected else None
    listeners = {k: listener_check(sockets, pid_set, PORTS[k][1], v.get('port'), host if k == 'udp' else None)
                 for k, v in ports.items()}
    route = optional(lambda: route_rows(proxy, (env or {}).get('NETHVOICE_HOST'))) if proxy else None
    persisted = {'status': 'unavailable', 'source': 'postgres/nethvoice_proxy_routes+dispatcher'}
    set_id, destinations = None, []
    if route is not None:
        sets = {row[0] for row in route}
        set_id = next(iter(sets)) if len(sets) == 1 else None
        destinations = [row[1] for row in route if row[1] is not None]
        udp = ports['udp'].get('port')
        endpoints = [route_endpoint(uri) for uri in destinations]
        expected = (host, udp, 'udp') if host and udp else None
        persisted.update(destination_count=len(destinations), set_id=set_id, truncated=len(route) == 33)
        if not destinations:
            persisted['status'] = 'missing'
        elif len(route) != 1 or len(destinations) != 1:
            persisted['status'] = 'mismatched'
        elif expected:
            persisted['status'] = 'consistent' if endpoints == [expected] else 'mismatched'
        # Expose only numeric destination ports, never arbitrary URI fields.
        persisted['ports'] = sorted({endpoint[1] for endpoint in endpoints if endpoint is not None})
    raw = None
    if set_id is not None:
        raw = optional(lambda: read(
            ['runagent', '-m', proxy, 'podman', 'exec', 'kamailio', 'kamcmd', 'dispatcher.list', 'short'],
            expected_failure=re.compile(re.escape(EMPTY_DISPATCHER))))
    dispatcher = dispatcher_check(raw, set_id, destinations)
    statuses = [topology, persisted['status'], dispatcher['status']] + [v['status'] for v in [*ports.values(), *listeners.values()]]
    if all(s == 'unavailable' for s in statuses):
        raise ReadError('signaling_unavailable')
    if 'invalid' in statuses:
        verdict = 'invalid'
    elif any(s in ('mismatched', 'missing') for s in statuses):
        verdict = 'inconsistent'
    elif all(s in ('observed', 'consistent', 'owned') for s in statuses):
        verdict = 'consistent'
    else:
        verdict = 'unknown'
    return {'status': verdict, 'proxy': {'source': 'redis/module_node+' + provider_source + '+PROXY_IP', 'module': proxy, 'status': topology},
            'allocations': ports, 'listeners': {'source': 'ss/podman top freepbx', 'ports': listeners},
            'persisted_route': persisted, 'dispatcher': dict(dispatcher, source='kamcmd dispatcher.list')}
