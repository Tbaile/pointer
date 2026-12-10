<?php

namespace App\Mcp\Tools\NethServer;

use App\Contracts\RemoteExecutor;
use App\Services\Remote\PassiveDiagnostic;
use DateTimeImmutable;
use Illuminate\Contracts\JsonSchema\JsonSchema;
use Illuminate\JsonSchema\Types\Type;
use Laravel\Mcp\Request;
use Laravel\Mcp\Response;
use Laravel\Mcp\ResponseFactory;
use Laravel\Mcp\Server\Tool;

abstract class PassiveNs8Tool extends Tool
{
    protected const string COLLECTOR = '';

    protected const int WINDOW_SECONDS = 0;

    public function __construct(private readonly RemoteExecutor $executor) {}

    /** @return array<string, mixed> */
    protected function extraRules(): array
    {
        return [];
    }

    /** @return array<string, Type> */
    protected function extraSchema(JsonSchema $schema): array
    {
        return [];
    }

    public function handle(Request $request): Response|ResponseFactory
    {
        $rules = [
            'sos_id' => ['required', 'uuid'],
            'module' => ['required', 'string', 'regex:/^[a-z][a-z0-9-]{0,62}[0-9]$/D'],
            ...$this->extraRules(),
        ];
        if (array_diff_key($request->all(), $rules)) {
            return Response::error('Unsupported diagnostic argument.');
        }

        $params = $request->validate($rules);
        if (isset($params['from']) || isset($params['to'])) {
            $end = new DateTimeImmutable($params['to'] ?? 'now');
            $start = isset($params['from']) ? new DateTimeImmutable($params['from']) : $end->sub(new \DateInterval('PT1H'));
            $seconds = (float) $end->format('U.u') - (float) $start->format('U.u');
            if ($seconds <= 0 || $seconds > static::WINDOW_SECONDS) {
                return Response::error('Invalid diagnostic time window.');
            }
        }

        return PassiveDiagnostic::run($this->executor, static::COLLECTOR, $params);
    }

    /** @return array<string, Type> */
    public function schema(JsonSchema $schema): array
    {
        return [
            'sos_id' => $schema->string()->description('SOS id of the selected machine.')->required(),
            'module' => $schema->string()->description('Installed module instance on this node.')->required(),
            ...$this->extraSchema($schema),
        ];
    }
}
