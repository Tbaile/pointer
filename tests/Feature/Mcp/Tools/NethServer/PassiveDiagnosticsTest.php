<?php

use App\Mcp\Tools\NethServer\AsteriskCli;
use App\Mcp\Tools\NethServer\NethvoiceCallAttempt;
use App\Mcp\Tools\NethServer\NethvoiceSignalingPath;
use App\Mcp\Tools\NethServer\Ns8LogSummary;
use App\Mcp\Tools\NethServer\Ns8ModuleRuntime;
use Illuminate\Validation\ValidationException;
use Laravel\Mcp\Request;
use Laravel\Mcp\ResponseFactory;
use Tests\Fakes\FakeRemoteExecutor;

test('passive reads dispatch the fixed collector for the selected module', function (string $class, array $params, string $source) {
    $id = 'a1b2c3d4-0000-4000-8000-000000000000';
    $executor = new FakeRemoteExecutor(json_encode(['observed_at' => '2026-01-01T10:00:00Z', 'source' => $source, 'module' => 'nethvoice1']));
    $result = (new $class($executor))->handle(new Request(['sos_id' => $id, 'module' => 'nethvoice1', ...$params]));
    expect($result)->toBeInstanceOf(ResponseFactory::class);
    expect($result->getStructuredContent()['source'])->toBe($source);
    expect($executor->calledWithMachineUuid)->toBe($id);
    expect($executor->calledWithCommand)->toContain("run_diagnostic('{$source}'");
})->with([
    [Ns8ModuleRuntime::class, [], 'runtime'],
    [Ns8LogSummary::class, ['unit' => 'freepbx.service'], 'logs'],
    [NethvoiceSignalingPath::class, [], 'signaling'],
    [NethvoiceCallAttempt::class, ['linkedid' => '1700000000.1'], 'call_attempt'],
    [AsteriskCli::class, ['command' => 'dialplan show', 'context' => 'from-internal'], 'dialplan'],
]);

test('passive tools reject extra selectors before dispatch', function () {
    $executor = new FakeRemoteExecutor('');
    $tool = new Ns8ModuleRuntime($executor);
    $response = $tool->handle(new Request(['module' => 'nethvoice1', 'query' => 'untrusted']));
    expect($response->isError())->toBeTrue();
    expect($executor->calledWithMachineUuid)->toBeNull();
});

test('call lookup rejects mixed selectors', function () {
    $executor = new FakeRemoteExecutor('');
    expect(fn () => (new NethvoiceCallAttempt($executor))->handle(new Request([
        'sos_id' => 'a1b2c3d4-0000-4000-8000-000000000000',
        'module' => 'nethvoice1',
        'linkedid' => '1700000000.1',
        'caller' => '123',
    ])))->toThrow(ValidationException::class);
    expect($executor->calledWithMachineUuid)->toBeNull();
});
