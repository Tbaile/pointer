"""Read one attempt through the installed FreePBX CDR connection, with native binds."""
import base64

# Only this template runs inside FreePBX. Parameters travel on stdin.
CDR_READER = r"""<?php
ini_set('display_errors', '0');
$port = filter_var(getenv('NETHVOICE_MARIADB_PORT'), FILTER_VALIDATE_INT, ['options' => ['min_range' => 1, 'max_range' => 65535]]);
if (!$port || !getenv('CDRDBUSER') || !getenv('CDRDBPASS')) {
    exit(1);
}
$cdrdb = new PDO("mysql:host=127.0.0.1;port=$port;dbname=asteriskcdrdb;charset=utf8mb4",
    getenv('CDRDBUSER'), getenv('CDRDBPASS'), [PDO::ATTR_TIMEOUT => 3]);
$cdrdb->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
$cdrdb->setAttribute(PDO::ATTR_EMULATE_PREPARES, false);
function rows($sql, $values) {
    global $cdrdb;
    $q = $cdrdb->prepare('SET STATEMENT max_statement_time=3 FOR '.$sql);
    $q->execute($values);
    return $q->fetchAll(PDO::FETCH_ASSOC);
}
$p = json_decode(base64_decode('__INPUT__'), true);
$id = $p['linkedid'] ?? null;
$result = [];
if ($id === null) {
    // Pin discovery to a single MariaDB snapshot, including the primary-key bounds.
    $cdrdb->exec('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY');
    $ids = [];
    // Channel starts identify call attempts before a CDR leg has been finalized.
    foreach ([
        'cdr' => "SELECT DISTINCT BINARY linkedid AS call_id FROM cdr WHERE calldate >= ? AND calldate < ?
            AND (BINARY cnum = ? OR ((cnum = '' OR cnum IS NULL) AND BINARY src = ?))
            AND dst = ? AND BINARY dst = ? AND LENGTH(linkedid) > 0 LIMIT 2",
        'cel' => "SELECT DISTINCT BINARY linkedid AS call_id FROM cel FORCE INDEX (PRIMARY) WHERE id BETWEEN ? AND ? AND eventtime >= ? AND eventtime < ?
            AND eventtype = 'CHAN_START' AND BINARY cid_num = ? AND BINARY exten = ? AND LENGTH(linkedid) > 0 LIMIT 2",
    ] as $source => $sql) {
        $args = [$p['from'], $p['to'], $p['caller'], $p['callee']];
        if ($source === 'cdr') {
            $args = [$p['from'], $p['to'], $p['caller'], $p['caller'], $p['callee'], $p['callee']];
        }
        try {
            $coverage = 'read';
            if ($source === 'cel') {
                // The shipped CEL schema has no eventtime index. Probe at most 4096 primary keys.
                $bounds = rows('SELECT MIN(id) AS oldest, MAX(id) AS newest FROM cel FORCE INDEX (PRIMARY)', [])[0];
                $high = (int) $bounds['newest'];
                $low = $high - 4095;
                if ($bounds['oldest'] !== null && (int) $bounds['oldest'] < $low) {
                    $coverage = 'limited';
                }
                array_unshift($args, $low, $high);
            }
            $found = rows($sql, $args);
            $result['discovery'][$source] = $coverage;
            foreach ($found as $row) {
                if (!in_array($row['call_id'], $ids, true)) {
                    $ids[] = $row['call_id'];
                }
            }
        } catch (PDOException $e) {
            $result['discovery'][$source] = 'unavailable';
        }
    }
    if ($result['discovery']['cdr'] === 'unavailable' && $result['discovery']['cel'] === 'unavailable') {
        exit(1);
    }
    $partial = $result['discovery']['cdr'] !== 'read' || $result['discovery']['cel'] !== 'read';
    if (count($ids) !== 1) {
        $result['status'] = $ids ? 'ambiguous' : ($partial ? 'partial_no_match' : 'no_match');
        echo json_encode($result);
        exit;
    }
    $id = $ids[0];
    if ($partial) {
        $result['status'] = 'partial_match';
    }
}
foreach ([
    'cdr' => 'SELECT uniqueid, calldate, disposition, duration, billsec FROM cdr
        WHERE linkedid = ? AND BINARY linkedid = ? ORDER BY calldate, sequence LIMIT 33',
    'cel' => 'SELECT uniqueid, eventtime, eventtype FROM cel WHERE linkedid = ? AND BINARY linkedid = ? ORDER BY eventtime, id LIMIT 129',
] as $source => $sql) {
    try {
        $result[$source] = rows($sql, [$id, $id]);
    } catch (PDOException $e) {
        $result[$source] = null;
    }
}
echo json_encode($result, JSON_THROW_ON_ERROR);
"""

DISPOSITIONS = {'ANSWERED', 'ANSWERED_ELSEWHERE', 'NO ANSWER', 'BUSY', 'FAILED', 'CONGESTION', 'CANCEL'}
EVENTS = set('CHAN_START CHAN_END ANSWER HANGUP APP_START APP_END BRIDGE_ENTER BRIDGE_EXIT '
             'BRIDGE_START BRIDGE_END CONF_ENTER CONF_EXIT PARK_START PARK_END BLINDTRANSFER '
             'ATTENDEDTRANSFER PICKUP FORWARD LINKEDID_END LOCAL_OPTIMIZE USER_DEFINED'.split())


def project_call(data):
    coverage = {k: v for k, v in data.get('discovery', {}).items() if k in ('cdr', 'cel') and v in ('read', 'limited', 'unavailable')}
    result = {'source': 'cdr_cel'}
    if coverage:
        result['discovery'] = coverage
    if data.get('status') in ('no_match', 'partial_no_match', 'ambiguous'):
        return dict(result, status=data['status'])
    if data.get('status') == 'partial_match':
        result['status'] = 'partial_match'
    if all(data.get(s) is None for s in ('cdr', 'cel')):
        raise ReadError('call_records_unavailable')
    result['timestamp_basis'] = 'pbx_local'
    labels = {}
    for source, cap in [('cdr', 32), ('cel', 128)]:
        rows = data[source]
        if rows is None:
            result[source] = {'status': 'unavailable'}
            continue
        entries = []
        for row in rows[:cap]:
            uid = row['uniqueid']
            if source == 'cdr' and uid:
                labels.setdefault(uid, 'leg-' + str(len(labels) + 1))
            stamp = row['calldate' if source == 'cdr' else 'eventtime']
            if not re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d{1,6})?', stamp):
                raise ReadError('unsupported_timestamp')
            item = {'leg': labels.get(uid), 'at': stamp}
            if source == 'cdr':
                item.update(disposition=row['disposition'] if row['disposition'] in DISPOSITIONS else 'unknown',
                            duration_seconds=int(row['duration']), billed_seconds=int(row['billsec']))
            else:
                item['event'] = row['eventtype'] if row['eventtype'] in EVENTS else 'other'
            entries.append(item)
        result[source] = {'status': 'capped' if len(rows) > cap else ('read' if entries else 'empty'),
                          'truncated': len(rows) > cap, 'entries': entries}
    return result


def collect(params, ctx):
    p = {k: v for k, v in params.items() if k != 'module'}
    if 'linkedid' not in p:
        from zoneinfo import ZoneInfo
        start, end = [datetime.datetime.fromisoformat(p[k].replace('Z', '+00:00')) for k in ('from', 'to')]
        if start.tzinfo is None or end.tzinfo is None or not 0 < (end - start).total_seconds() <= 900:
            raise ReadError('invalid_window')
        # NethVoice configures FreePBX's local clock and CDR timezone from TIMEZONE.
        zone = ZoneInfo(read(ctx['prefix'] + ['printenv', 'TIMEZONE'], limit=128).strip())
        for key, stamp in [('from', start), ('to', end)]:
            local = stamp.astimezone(zone)
            if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
                raise ReadError('ambiguous_local_time')
            p[key] = local.strftime('%Y-%m-%d %H:%M:%S')
    encoded = base64.b64encode(json.dumps(p).encode()).decode()
    data = read(ctx['prefix'] + ['podman', 'exec', '-i', 'freepbx', 'php', '-d', 'log_errors=0'],
                stdin=CDR_READER.replace('__INPUT__', encoded), timeout=16)
    return project_call(json.loads(data))
