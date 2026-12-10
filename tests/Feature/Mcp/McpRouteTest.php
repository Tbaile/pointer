<?php

use App\Enums\Role;
use App\Models\User;
use Laravel\Passport\ClientRepository;
use Laravel\Passport\Passport;

use function Pest\Laravel\postJson;

/**
 * @return list<string>
 */
function listedMcpTools(): array
{
    $names = [];
    $cursor = null;

    do {
        $result = postJson('/mcp/pointer', ['jsonrpc' => '2.0', 'id' => 1, 'method' => 'tools/list', 'params' => array_filter(['cursor' => $cursor])])
            ->assertOk()
            ->json('result');

        $names = [...$names, ...array_column($result['tools'], 'name')];
        $cursor = $result['nextCursor'] ?? null;
    } while ($cursor !== null);

    return $names;
}

test('a user without a role is refused', function () {
    Passport::actingAs(User::factory()->create(), guard: 'passport');

    postJson('/mcp/pointer', ['jsonrpc' => '2.0', 'id' => 1, 'method' => 'tools/list'])->assertForbidden();
});

test('a technician gets the machine tools but not the playbook writes', function () {
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');

    expect(listedMcpTools())
        ->toContain('what-is-it', 'upvote-playbook')
        ->not->toContain('record-playbook', 'propose-playbook-change');
});

test('a contributor gets the playbook writes', function () {
    Passport::actingAs(User::factory()->role(Role::Contributor)->create(), guard: 'passport');

    expect(listedMcpTools())->toContain('what-is-it', 'record-playbook', 'propose-playbook-change');
});

test('a technician cannot call record-playbook', function () {
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');

    postJson('/mcp/pointer', [
        'jsonrpc' => '2.0',
        'id' => 1,
        'method' => 'tools/call',
        'params' => ['name' => 'record-playbook', 'arguments' => []],
    ])->assertJsonPath('error.message', 'Tool [record-playbook] not found.');
});

test('a personal access token hides run-command, the tool requests and the tools that wait for a person', function () {
    $client = app(ClientRepository::class)->createPersonalAccessGrantClient('Agents', 'users');
    Passport::actingAs(User::factory()->role(Role::Contributor)->create(), guard: 'passport', client: $client);

    expect(listedMcpTools())
        ->toContain('what-is-it', 'upvote-playbook', 'nethvoice-signaling-path', 'ns8-module-runtime', 'ns8-log-summary', 'nethvoice-call-attempt', 'asterisk-cli')
        ->not->toContain('run-command', 'run-command-approved', 'search-tool-requests', 'request-tool', 'upvote-tool-request', 'record-playbook', 'propose-playbook-change');
});

test('an oauth token keeps run-command and the tool requests', function () {
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');

    expect(listedMcpTools())->toContain('run-command', 'run-command-approved', 'search-tool-requests', 'request-tool', 'upvote-tool-request');
});

test('a personal access token gets the unattended instructions', function () {
    $client = app(ClientRepository::class)->createPersonalAccessGrantClient('Agents', 'users');
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport', client: $client);

    expect(postJson('/mcp/pointer', ['jsonrpc' => '2.0', 'id' => 1, 'method' => 'initialize', 'params' => ['protocolVersion' => '2025-06-18', 'capabilities' => (object) [], 'clientInfo' => ['name' => 'test', 'version' => '1']]])->assertOk()->json('result.instructions'))
        ->toContain('This session is unattended')
        ->not->toContain('run-command', 'request-tool');
});

test('the instructions list the tools the user gets', function () {
    Passport::actingAs(User::factory()->role(Role::Technician)->create(), guard: 'passport');

    expect(postJson('/mcp/pointer', ['jsonrpc' => '2.0', 'id' => 1, 'method' => 'initialize', 'params' => ['protocolVersion' => '2025-06-18', 'capabilities' => (object) [], 'clientInfo' => ['name' => 'test', 'version' => '1']]])->assertOk()->json('result.instructions'))
        ->toContain("- `what-is-it`: Identify which product the target machine runs. Use it instead of `cat /etc/os-release`.\n")
        ->toContain('- `nft-list`: List the nftables ruleset of a NethSecurity firewall or a NethServer 8 node (`nft list`), with the rule and named counters.')
        ->not->toContain('`record-playbook`:');
});

test('an admin is refused on the admin server', function () {
    Passport::actingAs(User::factory()->role(Role::Admin)->create(), guard: 'passport');

    postJson('/mcp/pointer-admin', ['jsonrpc' => '2.0', 'id' => 1, 'method' => 'tools/list'])->assertForbidden();
});

test('the super-admin gets the admin tools', function () {
    Passport::actingAs(User::factory()->role(Role::SuperAdmin)->create(), guard: 'passport');

    expect(postJson('/mcp/pointer-admin', ['jsonrpc' => '2.0', 'id' => 1, 'method' => 'tools/list'])->assertOk()->json('result.tools.*.name'))
        ->toContain('dump-playbooks', 'update-playbook', 'close-tool-requests');
});
