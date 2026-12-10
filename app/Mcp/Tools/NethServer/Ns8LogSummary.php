<?php

namespace App\Mcp\Tools\NethServer;

use Illuminate\Contracts\JsonSchema\JsonSchema;
use Illuminate\JsonSchema\Types\Type;
use Laravel\Mcp\Server\Attributes\Description;
use Laravel\Mcp\Server\Attributes\Title;
use Laravel\Mcp\Server\Tools\Annotations\IsOpenWorld;
use Laravel\Mcp\Server\Tools\Annotations\IsReadOnly;

#[Title('NS8 module log summary')]
#[IsReadOnly]
#[IsOpenWorld(false)]
#[Description('Count known errors for one installed module unit from Loki, with a local journal fallback. For NethVoice freepbx.service, select asterisk_full to summarize the fixed full log. Returns category counts and first/last timestamps. Counts in truncated results are lower bounds.')]
class Ns8LogSummary extends PassiveNs8Tool
{
    protected const string COLLECTOR = 'logs';

    protected const int WINDOW_SECONDS = 86400;

    /** @return array<string, mixed> */
    protected function extraRules(): array
    {
        $timestamp = ['string', 'max:32', 'date', 'regex:/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/D'];

        return [
            'unit' => ['required', 'string', 'regex:/^[A-Za-z0-9][A-Za-z0-9@_.-]{0,119}\.(?:service|timer)$/D'],
            'source' => ['string', 'in:auto,asterisk_full'],
            'from' => $timestamp,
            'to' => $timestamp,
        ];
    }

    /** @return array<string, Type> */
    protected function extraSchema(JsonSchema $schema): array
    {
        return [
            'unit' => $schema->string()->description('Exact installed service or timer, e.g. freepbx.service.')->required(),
            'source' => $schema->string()->enum(['auto', 'asterisk_full'])->description('Default auto, or the NethVoice FreePBX full log.'),
            'from' => $schema->string()->description('RFC3339 timestamp with offset. Defaults to one hour before to. Maximum window 24 hours.'),
            'to' => $schema->string()->description('RFC3339 timestamp with offset. Defaults to now.'),
        ];
    }
}
