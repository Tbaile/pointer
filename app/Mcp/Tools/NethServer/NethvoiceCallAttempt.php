<?php

namespace App\Mcp\Tools\NethServer;

use Illuminate\Contracts\JsonSchema\JsonSchema;
use Laravel\Mcp\Server\Attributes\Description;
use Laravel\Mcp\Server\Attributes\Title;
use Laravel\Mcp\Server\Tools\Annotations\IsOpenWorld;
use Laravel\Mcp\Server\Tools\Annotations\IsReadOnly;

#[Title('NethVoice Call Attempt')]
#[Description('Look up one recorded call on a local NethVoice PBX. Supply either linkedid or exact caller, callee and a timezone-qualified window of at most 15 minutes. Returns sanitized CDR legs and CEL events with independent coverage.')]
#[IsReadOnly]
#[IsOpenWorld(false)]
class NethvoiceCallAttempt extends PassiveNs8Tool
{
    protected const string COLLECTOR = 'call_attempt';

    protected const int WINDOW_SECONDS = 900;

    protected function extraRules(): array
    {
        $number = ['required_without:linkedid', 'missing_with:linkedid', 'string', 'regex:/^\+?[0-9*#]{1,32}$/D'];
        $stamp = ['required_without:linkedid', 'missing_with:linkedid', 'date', 'regex:/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)$/D'];

        return [
            'linkedid' => ['required_without_all:caller,callee,from,to', 'string', 'regex:/^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$/D'],
            'caller' => $number,
            'callee' => $number,
            'from' => $stamp,
            'to' => [...$stamp, 'after:from'],
        ];
    }

    protected function extraSchema(JsonSchema $schema): array
    {
        return [
            'linkedid' => $schema->string()->description('Exact Asterisk linked ID.'),
            'caller' => $schema->string()->description('Exact calling number.'),
            'callee' => $schema->string()->description('Exact dialed number.'),
            'from' => $schema->string()->description('Inclusive RFC3339 start with timezone, seconds precision.'),
            'to' => $schema->string()->description('Exclusive RFC3339 end, up to 15 minutes after start.'),
        ];
    }
}
