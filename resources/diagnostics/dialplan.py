"""Project Asterisk's loaded dialplan without exporting application arguments."""
import re

# FreePBX may generate contexts containing extensions or customer-defined names.
# Only these product contexts can be emitted literally.
PUBLIC_CONTEXTS = set('from-internal from-internal-xfer from-internal-additional from-internal-custom '
                      'from-trunk from-pstn from-pstn-toheader ext-local ext-did ext-queues ext-group '
                      'app-miscapps ext-paging default'.split())
APPLICATIONS = set('Answer Background Busy ChanSpy ConfBridge Congestion Dial Exec ExecIf Goto GotoIf '
                   'GotoIfTime Gosub GosubIf Hangup Log Macro MacroExit MixMonitor NoOp Playback Progress '
                   'Queue Read Return Ringing Set StackPop StopMixMonitor Stasis System TryExec '
                   'VoiceMail VoiceMailMain Wait WaitExten AGI'.split())


def project_dialplan(output, lookup):
    if re.search(r"^There is no existence of '[^'\n]+' context$", output, re.M):
        return {'status': 'context_absent'}
    if re.search(r'^There is no existence of [^\n]+ extension$', output, re.M):
        return {'status': 'extension_unmatched'}
    summary = re.search(r'^-= (\d+) extensions? \((\d+) priorit(?:y|ies)\) in (\d+) contexts?\. =-\s*$', output, re.M)
    if not summary:
        raise ReadError('unsupported_dialplan')
    counts = dict(zip(('extensions', 'priorities', 'contexts'), map(int, summary.groups())))
    labels = {}

    def context_label(name):
        if name in PUBLIC_CONTEXTS:
            return name
        return labels.setdefault(name, 'context-' + str(len(labels) + 1))

    includes, steps = [], []
    context = None
    parsed = 0
    definition = 0
    truncated = False
    for line in output.splitlines():
        header = re.match(r"^\[ (?:Included context|Context) '([^']+)' created by ", line)
        if header:
            context = context_label(header[1])
            continue
        inc = re.match(r"^\s*Include =>\s+'([^']+)'", line)
        if inc:
            if len(includes) < 32:
                includes.append(context_label(inc[1]))
            else:
                truncated = True
        if not lookup or not context:
            continue
        entry = re.fullmatch(r"\s*(?:'[^']+'(?: \(CID match '[^']+'\))?\s*=>|\[[^\]]+\])?\s*"
                             r"(?:(\d+)\. (\w+)\((.*)\)|hint: .+?)\s+\[[^\n]*\]\s*", line)
        if not entry:
            continue
        if line.lstrip().startswith("'"):
            definition += 1
        if not definition:
            raise ReadError('unsupported_dialplan')
        parsed += 1
        if len(steps) >= 64:
            truncated = True
            continue
        if entry[1] is None:
            steps.append({'context': context, 'definition': definition, 'priority': 'hint'})
            continue
        app = entry[2]
        step = {'context': context, 'definition': definition, 'priority': int(entry[1]), 'application': app if app in APPLICATIONS else 'other'}
        if app == 'Goto':
            jump = re.fullmatch(r'([a-z-]+),(s|h|i|t),(\d{1,4})', entry[3])
            if jump and jump[1] in PUBLIC_CONTEXTS:
                step['target'] = {'context': jump[1], 'extension': jump[2], 'priority': int(jump[3])}
        steps.append(step)
    if not context or (lookup and parsed != counts['priorities']):
        raise ReadError('unsupported_dialplan')
    result = {'status': 'loaded', 'counts': counts, 'truncated': truncated}
    if lookup:
        result['matching_definitions'] = definition
    result['steps' if lookup else 'includes'] = steps if lookup else includes
    return result


def collect(params, ctx):
    ext = params.get('extension')
    target = (ext + '@' if ext else '') + params['context']
    missing = r"There is no existence of '" + re.escape(params['context']) + r"' context"
    if ext:
        missing += r'|There is no existence of ' + re.escape(target) + r' extension'
    try:
        output = read(ctx['prefix'] + ['podman', 'exec', 'freepbx', 'asterisk', '-rx', 'dialplan show ' + target],
                      limit=262144, expected_failure=re.compile(missing))
        return project_dialplan(output, bool(ext))
    except ReadError as exc:
        if exc.code == 'output_limit':
            return {'status': 'capped', 'truncated': True}
        raise
