<?php

use App\Contracts\RemoteExecutor;
use App\Enums\Role;
use App\Models\McpToolCall;
use App\Models\User;
use Laravel\Passport\Client;
use Laravel\Passport\Passport;
use Tests\Fakes\FakeRemoteExecutor;

use function Pest\Laravel\postJson;

test('a tool call is recorded with the user, client, session and arguments', function () {
    $user = User::factory()->role(Role::Technician)->create();
    $client = Client::factory()->create(['name' => 'Claude Code']);
    Passport::actingAs($user, guard: 'passport', client: $client);

    postJson('/mcp/pointer', [
        'jsonrpc' => '2.0',
        'id' => 1,
        'method' => 'tools/call',
        'params' => ['name' => 'list-playbook-tags', 'arguments' => ['system_type' => 'nethsecurity']],
    ], ['Mcp-Session-Id' => 'session-1'])->assertOk();

    $call = McpToolCall::sole();

    expect($call)
        ->user_id->toBe($user->id)
        ->client->toBe('Claude Code')
        ->session_id->toBe('session-1')
        ->tool->toBe('list-playbook-tags')
        ->sos_id->toBeNull()
        ->arguments->toBe(['system_type' => 'nethsecurity'])
        ->success->toBeTrue()
        ->duration_ms->toBeInt();
});

test('the sos id is taken from the arguments', function () {
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');

    postJson('/mcp/pointer', [
        'jsonrpc' => '2.0',
        'id' => 1,
        'method' => 'tools/call',
        'params' => ['name' => 'list-playbook-tags', 'arguments' => ['system_type' => 'nethsecurity', 'sos_id' => 'sos-1']],
    ])->assertOk();

    expect(McpToolCall::sole()->sos_id)->toBe('sos-1');
});

test('a failing tool call is recorded as unsuccessful', function () {
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');

    postJson('/mcp/pointer', [
        'jsonrpc' => '2.0',
        'id' => 1,
        'method' => 'tools/call',
        'params' => ['name' => 'list-playbook-tags', 'arguments' => ['system_type' => 'not-a-system']],
    ])->assertOk();

    expect(McpToolCall::sole())
        ->success->toBeFalse()
        ->client->toBeNull();
});

test('requests other than tool calls are not recorded', function () {
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');

    postJson('/mcp/pointer', [
        'jsonrpc' => '2.0',
        'id' => 1,
        'method' => 'tools/list',
    ])->assertOk();

    expect(McpToolCall::count())->toBe(0);
});

test('sensitive selectors are excluded from failed diagnostic audits', function (string $tool, array $selectors) {
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');
    $target = 'aa000000-0000-4000-8000-000000000001';
    postJson('/mcp/pointer', [
        'jsonrpc' => '2.0',
        'id' => 1,
        'method' => 'tools/call',
        'params' => ['name' => $tool, 'arguments' => ['sos_id' => $target, ...$selectors]],
    ])->assertOk();
    expect(McpToolCall::sole())->success->toBeFalse()->arguments->toBe(['sos_id' => $target]);
})->with([
    ['ns8-log-summary', ['module' => 'nethvoice1', 'unit' => 'freepbx.service', 'search' => '+12025550123']],
    ['ns8-module-runtime', ['module' => 'nethvoice1', 'search' => '+12025550123']],
    ['nethvoice-signaling-path', ['module' => 'nethvoice1', 'search' => '+12025550123']],
    ['nethvoice-call-attempt', ['caller' => '5550000', 'linkedid' => '123.45']],
    ['asterisk-cli', ['command' => 'dialplan show', 'extension' => '5550000']],
    ['asterisk-cli', ['command' => 'dialplan show 12345@from-internal']],
    ['asterisk-cli', ['command' => 'unrecognized 12345']],
    ['asterisk-cli', ['command' => ['dialplan show 12345@from-internal']]],
]);

test('a successful diagnostic audit keeps only the SOS ID', function (string $tool, string $source, array $args) {
    app()->instance(RemoteExecutor::class, new FakeRemoteExecutor(json_encode([
        'observed_at' => '2026-03-04T11:00:00Z',
        'source' => $source,
        'module' => 'nethvoice1',
    ])));
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');
    $target = 'aa000000-0000-4000-8000-000000000001';

    postJson('/mcp/pointer', [
        'jsonrpc' => '2.0',
        'id' => 1,
        'method' => 'tools/call',
        'params' => [
            'name' => $tool,
            'arguments' => ['sos_id' => $target, 'module' => 'nethvoice1', ...$args],
        ],
    ])->assertOk();

    expect(McpToolCall::sole())->success->toBeTrue()->arguments->toBe(['sos_id' => $target]);
})->with([
    ['ns8-log-summary', 'logs', ['unit' => 'freepbx.service']],
    ['ns8-module-runtime', 'runtime', []],
    ['nethvoice-signaling-path', 'signaling', []],
]);

test('audit keeps only known fields for fixed Asterisk reads', function () {
    app()->instance(RemoteExecutor::class, new FakeRemoteExecutor('System uptime: 1 hour'));
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');
    $safe = ['sos_id' => 'aa000000-0000-4000-8000-000000000001', 'module' => 'nethvoice1', 'command' => 'core show uptime'];
    postJson('/mcp/pointer', [
        'jsonrpc' => '2.0',
        'id' => 1,
        'method' => 'tools/call',
        'params' => ['name' => 'asterisk-cli', 'arguments' => [...$safe, 'unexpected' => '5550000']],
    ])->assertOk();
    expect(McpToolCall::sole()->arguments)->toEqual($safe);
});
