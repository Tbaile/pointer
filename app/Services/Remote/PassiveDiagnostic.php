<?php

namespace App\Services\Remote;

use App\Contracts\RemoteExecutor;
use Laravel\Mcp\Response;
use Laravel\Mcp\ResponseFactory;
use Throwable;

final readonly class PassiveDiagnostic
{
    /** @param array<string, mixed> $params */
    public static function run(RemoteExecutor $executor, string $source, array $params): Response|ResponseFactory
    {
        $sos = $params['sos_id'];
        unset($params['sos_id']);

        try {
            $files = ['common'];
            if (in_array($source, ['runtime', 'logs'], true)) {
                $files[] = 'units';
            }
            $files[] = $source;
            $script = '';
            foreach ($files as $file) {
                $script .= file_get_contents(resource_path("diagnostics/{$file}.py"))."\n";
            }
            $input = base64_encode(json_encode($params, JSON_THROW_ON_ERROR));
            $script .= "import base64\nrun_diagnostic('{$source}', json.loads(base64.b64decode('{$input}')))";
            $result = $executor->run($sos, "timeout 45 python3 -I - <<'POINTER_DIAGNOSTIC'\n{$script}\nPOINTER_DIAGNOSTIC");
            if (! $result->successful()) {
                return Response::error('Diagnostic transport unavailable.');
            }
            $data = json_decode($result->output, true, flags: JSON_THROW_ON_ERROR);
            if (isset($data['failure'])) {
                $code = $data['failure'];

                return Response::error(is_string($code) && preg_match('/^[a-z_]{1,60}$/D', $code) ? $code : 'read_failed');
            }
            if (! is_array($data) || ! isset($data['observed_at'], $data['source']) || ($data['module'] ?? null) !== $params['module']) {
                return Response::error('Invalid diagnostic result.');
            }

            return Response::structured($data);
        } catch (Throwable) {
            return Response::error('Diagnostic unavailable.');
        }
    }
}
