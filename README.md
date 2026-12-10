# Pointer

Pointer is a Laravel application that serves an MCP server, so an AI agent can inspect NethServer and NethSecurity
machines. It reaches a target only through a support server, which owns the trust relationship with every target and
brokers the second hop. Answers are grounded with the product documentation retrieved from kapa.ai and with playbooks,
which agents record and admins review in the web panel.

## Prerequisites

Docker with Compose v2. PHP, Node and Postgres all run in containers, nothing else is needed on the host.

The application also expects these external services. Without them it boots, but the tools that reach a target or the
documentation fail.

- **A support server** reachable over SSH, running the `sancho` session helper, plus a private key that authenticates
  Pointer against it.
- **kapa.ai credentials**: an API key and a project ID, from *Project > API Keys* in the kapa.ai dashboard.

## Setting up a dev machine

```bash
git clone git@github.com:Tbaile/pointer.git
cd pointer
cp .env.example .env
```

Edit `.env` and fill in:

```dotenv
# Support server that brokers access to target machines.
POINTER_SUPPORT_HOST=
POINTER_SUPPORT_USER=pointer
POINTER_SUPPORT_PORT=
# Private key, as a multi-line value in double quotes.
POINTER_SUPPORT_IDENTITY=

# kapa.ai retrieval API.
KAPA_API_KEY=
KAPA_PROJECT_ID=
KAPA_INTEGRATION_ID=
```

Leave `POINTER_SUPPORT_PORT` empty to use the default SSH port. The key is written into the container on every start, so
there is no key file to place anywhere.

Then start everything:

```bash
docker compose up
```

The first start builds the image, so it takes a while. The `app` container then installs the dependencies, generates the
application key and the OAuth keys, runs the migrations and creates the administrator from `ADMIN_EMAIL` and
`ADMIN_PASSWORD` in `.env` (`admin@example.com` / `password` by default). Next starts skip what is already there. Once
`app` is healthy it is ready.

| Service | What it does | Where |
| --- | --- | --- |
| `app` | The web panel and the MCP server | <http://localhost:8000> |
| `node` | Vite dev server with hot reload | <http://localhost:5173> |
| `postgres` | The database, kept in the `postgres-data` volume | not published |

## Running it

Log in at <http://localhost:8000> with the administrator account. The panel at `/admin` has the playbooks, the users, the
MCP activity log and an MCP setup page with the steps to connect an agent. The MCP server itself is served at
`/mcp/pointer`, behind OAuth.

Two commands help verify the external pieces before pointing a model at a machine:

```bash
# Check that the support server hop works.
docker compose exec app php artisan pointer:run <uuid> --command="uname -a"

# Check that documentation retrieval works.
docker compose exec app php artisan kapa:query:nsec "how do I configure a wan failover"
```

`docker compose down` stops everything and keeps the database. Beware, `docker compose down -v` deletes the
`postgres-data` volume too, and with it every playbook.

## Checks

```bash
docker compose exec app composer ci:check        # Pint + PHPStan + Pest
docker compose exec app composer test            # Pest only, in parallel
docker compose exec app composer lint            # fix code style
docker compose exec app composer types:check     # PHPStan only
docker compose exec node npm run format:check    # Prettier on Blade views
docker compose exec node npm run build           # production asset build
```

The tests run on their own `pointer_testing` database, so the development data is safe.

CI runs Pint, PHPStan, Prettier and Pest on every push and pull request against `main`.

## Laravel Boost for coding agents

The project is set up for [Laravel Boost](https://laravel.com/docs/boost). `boost.json` is committed, but the guidelines
(`AGENTS.md`, `CLAUDE.md`) and the skills it generates are not, so every checkout has to generate them. If you're an
agent working on this repo, do the following before anything else.

With the containers up, generate guidelines and skills for the agents listed in `boost.json` (Claude Code and Codex):

```bash
docker compose exec app php artisan boost:update
```

The `laravel-boost` MCP server runs in the `app` container too, through `docker compose exec app php artisan boost:mcp`.
Claude Code picks it up from `.mcp.json` and Codex from `.codex/config.toml`. For any other agent, follow
[Set Up Your Agents](https://laravel.com/docs/boost#set-up-your-agents) and swap `php artisan boost:mcp` for the
container command.

## License

AGPL-3.0-or-later.

## Passive NethVoice diagnostics

Start with `list-modules` to identify the PBX on the selected node. Use
`nethvoice-signaling-path` for SIP allocation, socket ownership, the persisted
proxy route and live dispatcher state. Use `ns8-module-runtime` for unit,
container and storage evidence. A failed layer can coexist with successful reads.

Use `ns8-log-summary` for error categories in one module unit and incident
window. The explicit `asterisk_full` source reads the local FreePBX full log.
For a particular call, `nethvoice-call-attempt` accepts its linked ID or an exact
number pair and a timezone-qualified window of at most 15 minutes. CDR and CEL
have independent coverage and truncation flags. Number-pair discovery checks
the latest 4,096 CEL primary keys. When older events exist, CEL discovery is
reported as `limited`. A `partial_match` identifies one candidate when another
call could fall outside discovery coverage. A linked ID can retrieve older events directly.
For the currently loaded route,
use `asterisk-cli` with `command="dialplan show"`, `context`, and an optional
`extension`. Its output describes the loaded priorities at observation time.

### Configuration status assessment

Three additional status fields are feasible on releases with the corresponding
FreePBX schema. These are candidates for a future `nethvoice-config-status` tool.

- **Pending Apply Config** can be projected from the single `need_reload` row in
  `asterisk.admin`. Map recognized true and false values explicitly and classify
  missing, conflicting or unreadable values as unknown. The NethVoice FreePBX
  entrypoint uses this flag to request a reload.
- **Legacy NAT settings present** can use an existence check on
  `asterisk.sipsettings` for `externip_val` and the `localnet_` and `netmask_`
  keys, matching NethVoice's `85_asterisk.clean_legacy_sip_nat.sql` migration.
  Modern PJSIP NAT overrides belong to a separate setting family. Key presence
  alone does not establish a routing fault.
- **Trunk mode** needs the selected PJSIP trunk's registration and authentication
  fields and positive evidence for an IP identification rule. NethVoice's
  `nethcti3/functions.inc.php` handles trunks with registration disabled and
  outbound authentication enabled. Classify that case separately from IP-based
  identification. Return unknown when the installed schema or match evidence
  cannot establish the mode. These checks require no credential or address output.
