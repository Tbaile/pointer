<?php

use App\Contracts\RemoteExecutor;
use App\Mcp\Tools\NethServer\PrometheusQuery;
use App\Services\Remote\CommandResult;
use Illuminate\Support\Facades\File;
use Illuminate\Support\Facades\Process;
use Illuminate\Validation\ValidationException;
use Laravel\Mcp\Request;
use Laravel\Mcp\Response;
use Laravel\Mcp\ResponseFactory;
use Tests\Fakes\FakeRemoteExecutor;

/**
 * @param  array<string, string>  $arguments
 */
function prometheusQuery(RemoteExecutor $executor, array $arguments): Response|ResponseFactory
{
    return (new PrometheusQuery($executor))
        ->handle(new Request(['sos_id' => 'a1b2c3d4-0000-0000-0000-000000000000', 'module' => 'metrics1', ...$arguments]));
}

/**
 * @param  array<string, string>  $arguments
 */
function runPrometheusFixture(
    string $directory,
    array $arguments,
    ?string $prefix = null,
    string $body = '{"status":"success","data":[]}',
    int $status = 200,
    int $curlExit = 0,
): Response|ResponseFactory {
    $executor = Mockery::mock(RemoteExecutor::class);
    $executor->shouldReceive('run')->once()
        ->with('a1b2c3d4-0000-0000-0000-000000000000', Mockery::type('string'))
        ->andReturnUsing(function (string $uuid, string $command) use ($directory, $prefix, $body, $status, $curlExit) {
            $process = Process::path($directory)->env([
                'PATH' => base_path('tests/Fixtures/prometheus').PATH_SEPARATOR.getenv('PATH'),
                'AGENT_STATE_DIR' => $directory.'/state',
                'PROMETHEUS_PATH' => $prefix ?? false,
                'CURL_RECORD' => $directory.'/request.jsonl',
                'CURL_BODY' => $body,
                'CURL_STATUS' => (string) $status,
                'CURL_EXIT' => (string) $curlExit,
            ])->run($command);

            return new CommandResult($process->output(), $process->errorOutput(), $process->exitCode());
        });

    return prometheusQuery($executor, $arguments);
}

/**
 * A second request would append another JSON object and fail decoding.
 *
 * @return array{args: list<string>, stdin: string}
 */
function recordedPrometheusRequest(string $directory): array
{
    return json_decode(File::get($directory.'/request.jsonl'), true, flags: JSON_THROW_ON_ERROR);
}

beforeEach(function () {
    $this->directory = sys_get_temp_dir().'/pointer-prometheus-'.bin2hex(random_bytes(8));
    File::makeDirectory($this->directory.'/state', 0700, true);
});

afterEach(function () {
    File::deleteDirectory($this->directory);
});

test('it authenticates an instant query on the root path with credentials only on stdin', function () {
    $password = 'synthetic "quoted" password\\with spaces';
    $token = base64_encode('metrics-reader:'.$password);
    File::put($this->directory.'/state/basic_auth.json', json_encode(['username' => 'metrics-reader', 'password' => $password], JSON_THROW_ON_ERROR));
    $body = '{"status":"success","data":{"resultType":"vector","result":[{"metric":{"node":"1"},"value":[1793702746.536,"0.21"]}]}}';

    $result = runPrometheusFixture($this->directory, ['endpoint' => 'query', 'query' => 'node_load1'], 'stale-path', $body);

    expect($result)->toBeInstanceOf(ResponseFactory::class);
    expect($result->getStructuredContent())->toBe(json_decode($body, true, flags: JSON_THROW_ON_ERROR));
    $request = recordedPrometheusRequest($this->directory);
    $args = $request['args'];
    expect($args[0])->toBeIn(['-q', '--disable']);
    expect($args)->toContain('http://127.0.0.1:9091/api/v1/query', 'query=node_load1', '--config');
    expect($args[array_search('--config', $args, true) + 1])->toBe('-');
    expect(implode(' ', $args))->not->toContain('metrics-reader', $password, $token);
    expect(trim($request['stdin']))->toMatch('/^header\s*=\s*"Authorization: Basic '.preg_quote($token, '/').'"$/');
});

test('it passes range parameters and preserves an empty result on a legacy install', function (?string $prefix, string $expectedPath) {
    $body = '{"status":"success","data":{"resultType":"matrix","result":[]}}';
    $result = runPrometheusFixture($this->directory, [
        'endpoint' => 'query_range', 'query' => 'node_procs_blocked', 'start' => '2026-10-07T08:00:00Z', 'end' => '2026-10-07T09:00:00Z', 'step' => '60',
    ], $prefix, $body);

    expect($result)->toBeInstanceOf(ResponseFactory::class);
    expect($result->getStructuredContent())->toBe(['status' => 'success', 'data' => ['resultType' => 'matrix', 'result' => []]]);
    $request = recordedPrometheusRequest($this->directory);
    expect($request['stdin'])->toBe('');
    $args = $request['args'];
    expect($args)->toContain('http://127.0.0.1:9091/'.$expectedPath.'api/v1/query_range', '--max-time');
    expect($args[array_search('--max-time', $args, true) + 1])->toBe('20');
    foreach (['query=node_procs_blocked', 'start=2026-10-07T08:00:00Z', 'end=2026-10-07T09:00:00Z', 'step=60'] as $parameter) {
        expect($args[array_search($parameter, $args, true) - 1])->toBe('--data-urlencode');
    }
})->with([[null, ''], ['legacy', 'legacy/']]);

test('it encodes a selector as one curl argument', function (array $arguments, string $path) {
    $selector = "metric{value=~\"a&b|c'd\"}";
    $result = runPrometheusFixture($this->directory, [...$arguments, 'query' => $selector]);

    expect($result)->toBeInstanceOf(ResponseFactory::class);
    $args = recordedPrometheusRequest($this->directory)['args'];
    expect($args)->toContain('http://127.0.0.1:9091/api/v1/'.$path, 'match[]='.$selector);
    expect($args[array_search('match[]='.$selector, $args, true) - 1])->toBe('--data-urlencode');
})->with([
    [['endpoint' => 'series'], 'series'],
    [['endpoint' => 'label_values', 'label' => 'node'], 'label/node/values'],
]);

test('it stops before curl when a credential file is invalid', function (string $contents) {
    File::put($this->directory.'/state/basic_auth.json', $contents);

    $result = runPrometheusFixture($this->directory, ['endpoint' => 'query', 'query' => 'up']);

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect((string) $result->content())->toContain('basic_auth.json')->not->toContain('synthetic-secret');
    expect(file_exists($this->directory.'/request.jsonl'))->toBeFalse();
})->with([
    'malformed JSON' => ['{"password":"synthetic-secret"'],
    'missing username' => ['{"password":"synthetic-secret"}'],
    'empty username' => ['{"username":"","password":"synthetic-secret"}'],
    'empty password' => ['{"username":"fixture","password":""}'],
    'non-string password' => ['{"username":"fixture","password":42}'],
]);

test('it reports an unreadable credential file before invoking curl', function () {
    symlink('missing-file', $this->directory.'/state/basic_auth.json');

    $result = runPrometheusFixture($this->directory, ['endpoint' => 'query', 'query' => 'up']);

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect((string) $result->content())->toContain('basic_auth.json');
    expect(file_exists($this->directory.'/request.jsonl'))->toBeFalse();
});

test('it reports rejected credentials using the HTTP status even for a non-JSON response', function (int $status) {
    File::put($this->directory.'/state/basic_auth.json', '{"username":"reader","password":"synthetic-secret"}');

    $result = runPrometheusFixture($this->directory, ['endpoint' => 'query', 'query' => 'up'], body: 'rejected synthetic-secret', status: $status);

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect(strtolower((string) $result->content()))->toContain('authentication', (string) $status)->not->toContain('synthetic-secret', 'narrow');
    expect(recordedPrometheusRequest($this->directory)['stdin'])->toContain('Authorization: Basic');
})->with([401, 403]);

test('it reports a curl transport failure separately from an incomplete response', function () {
    $result = runPrometheusFixture($this->directory, ['endpoint' => 'query', 'query' => 'up'], curlExit: 7);

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect(strtolower((string) $result->content()))->toContain('transport', '7')->not->toContain('incomplete', 'narrow', 'authentication');
});

test('it rejects a module that is not a plain id', function () {
    $executor = new FakeRemoteExecutor('{"status":"success","data":[]}');

    expect(fn () => prometheusQuery($executor, ['module' => 'metrics1; reboot', 'endpoint' => 'query', 'query' => 'up']))
        ->toThrow(ValidationException::class);
    expect($executor->calledWithCommand)->toBeNull();
});

test('it rejects a label that is not a valid label name', function () {
    $executor = new FakeRemoteExecutor('{"status":"success","data":[]}');

    expect(fn () => prometheusQuery($executor, ['endpoint' => 'label_values', 'label' => '../admin/tsdb/delete_series']))
        ->toThrow(ValidationException::class);
    expect($executor->calledWithCommand)->toBeNull();
});

test('it rejects an endpoint outside the read-only ones', function () {
    $executor = new FakeRemoteExecutor('{"status":"success","data":[]}');

    expect(fn () => prometheusQuery($executor, ['endpoint' => 'admin/tsdb/delete_series', 'query' => 'up']))
        ->toThrow(ValidationException::class);
    expect($executor->calledWithCommand)->toBeNull();
});

test('it reports a Prometheus error as an error', function () {
    $result = runPrometheusFixture(
        $this->directory,
        ['endpoint' => 'query_range', 'query' => 'up', 'start' => '-1h', 'step' => '5m'],
        body: '{"status":"error","errorType":"bad_data","error":"invalid parameter \"start\": cannot parse \"-1h\" to a valid timestamp"}',
        status: 422,
    );

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect((string) $result->content())->toBe('invalid parameter "start": cannot parse "-1h" to a valid timestamp');
});

test('it reports the HTTP status when an error body lacks a text message', function () {
    $result = runPrometheusFixture($this->directory, ['endpoint' => 'query', 'query' => 'up'], body: '{"status":"error","error":{}}', status: 502);

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect((string) $result->content())->toContain('HTTP 502');
});

test('it reports a module that is not on this node as an error', function () {
    $result = prometheusQuery(
        new FakeRemoteExecutor(new CommandResult('', "runagent: [FATAL] Cannot find module metrics1 in the local node\n", 1)),
        ['endpoint' => 'query', 'query' => 'up'],
    );

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect((string) $result->content())->toBe('runagent: [FATAL] Cannot find module metrics1 in the local node');
});

test('it reports a failed call as an error', function () {
    $result = prometheusQuery(new FakeRemoteExecutor(new RuntimeException('Connection refused.')), ['endpoint' => 'query', 'query' => 'up']);

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect((string) $result->content())->toBe('Connection refused.');
});

test('it reports a truncated response as an error', function (string $output) {
    $result = prometheusQuery(new FakeRemoteExecutor($output), ['endpoint' => 'label_values', 'label' => '__name__']);

    expect($result)->toBeInstanceOf(Response::class);
    expect($result->isError())->toBeTrue();
    expect((string) $result->content())->toContain('incomplete');
})->with(['{"status":"success","data":["node_', "upstream response\n401"]);
