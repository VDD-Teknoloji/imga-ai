# imga-audit-runner

The API worker submits one digital audit at a time to `http://audit-runner:8700`. Each job starts a fresh headless Claude Code process in the runner container. The agent reads the operator-supplied `/opt/audit-skill/SKILL.md`, writes a self-contained HTML deck and writes its evidence table and meeting brief to the output directory. The prompt and the progress labels follow the skill revision whose protocol starts with `scripts/preflight.py` and numbers its phases FAZ 0-8.

## Worker contract

`GET /healthz` reports `status`, `busy`, `skill` and `llm_key`. All job routes require `Authorization: Bearer <AUDIT_RUNNER_TOKEN>`.

| Operation | Behavior |
| --- | --- |
| `POST /jobs` | Accepts a UUID, public site URL, up to four competitor URLs, notes of up to 2,000 characters, mode, language, model, USD budget and minutes. A new job returns 202. Reusing a known UUID returns its current state with 200. |
| `GET /jobs/{id}` | Returns state, phase, the last 40 activity entries, usage, summary, errors and artifact metadata. |
| `GET /jobs/{id}/artifacts/{name}` | Returns a listed artifact as `application/octet-stream`. Stable keys are `deck.html`, `evidence.md` and `brief.md`. Use the manifest's `filename` as the download name. |
| `POST /jobs/{id}/cancel` | Returns 202. Poll the job to observe completion of termination and artifact collection. |
| `DELETE /jobs/{id}` | Stops a running job, erases its private job directory and returns 204. |

New submissions receive 409 while the slot is occupied, 400 on invalid input and 503 if the skill or gateway key is missing. Missing jobs and unlisted artifacts return 404. The worker can retrieve partial artifacts from a failed or cancelled job. A completed job requires a deck.

```json
{
  "job_id": "2591aea2-9852-4ee7-8cd6-1f2099da181a",
  "url": "https://example.com",
  "competitors": [],
  "notes": "",
  "mode": "quick",
  "language": "tr",
  "model": "anthropic/claude-sonnet-5.5",
  "max_budget_usd": 2,
  "max_minutes": 15
}
```

## Configuration

The operator supplies the service environment in `/etc/imga/production/audit-runner.env`. Choose disjoint, dedicated scratch, skill and state directories. The service erases both scratch directories on every run.

| Variable | Default or requirement |
| --- | --- |
| `AUDIT_RUNNER_TOKEN` | Required at startup. Generate a random bearer credential and provision it to the worker as well. |
| `AUDIT_LLM_API_KEY` | Gateway credential. Required to accept jobs. |
| `AUDIT_LLM_BASE_URL` | `https://openrouter.ai/api`. Use the trusted gateway's base URL, up to and excluding `/v1/messages`. |
| `AUDIT_LLM_AUTH` | `bearer` sends the credential as `Authorization: Bearer`. Set `x-api-key` for the Anthropic API (`AUDIT_LLM_BASE_URL=https://api.anthropic.com`), and use its model ids such as `claude-sonnet-5-5` in the model variables. |
| `AUDIT_ALLOWED_MODELS` | Comma-separated list, initially `anthropic/claude-sonnet-5.5,anthropic/claude-opus-5.5`. |
| `AUDIT_SMALL_MODEL` | `anthropic/claude-haiku-5.5` |
| `AUDIT_MAX_OUTPUT_TOKENS` | `32000` per gateway request |
| `AUDIT_MAX_MINUTES_CAP` | `120`. The API accepts integers from 5 through this cap. |
| `AUDIT_MAX_BUDGET_USD_CAP` | `25`. A job budget must be positive and at or below this cap. |
| `AUDIT_PROXY_MAX_BODY_MB` | `40` MiB |
| `AUDIT_SKILL_DIR` | `/opt/audit-skill`, mounted read-only |
| `AUDIT_STATE_DIR` | `/var/lib/audit-runner`, persistent root-owned volume |
| `AUDIT_AGENT_HOME`, `AUDIT_OUTPUT_DIR` | `/home/claude`, `/mnt/user-data/outputs`. The external skill uses these paths. |
| `AUDIT_AGENT_BIN` | `claude` |
| `AUDIT_AGENT_EXTRA_ARGS` | JSON array of argument strings, default `[]`. Tests use it to select the fake CLI. |
| `AUDIT_AGENT_USER` | `claude`, UID/GID 10002 in the image. An empty value selects the current user for local tests. |
| `AUDIT_AGENT_DISALLOWED_TOOLS` | `Agent,Workflow`. Comma-separated tool names. Both defaults prevent subagent orchestration. |
| `AUDIT_CONTROL_PORT`, `AUDIT_PROXY_PORT` | `8700` on the container network and `8701` on IPv4 loopback |
| `AUDIT_FIREWALL_EXTRA_BLOCK` | Comma-separated extra addresses or CIDRs the agent may not reach. Set it to the host's own public IPv4/IPv6 addresses: bridge traffic to them reaches host services that the internet-facing firewall refuses. |
| `AUDIT_RUNNER_ALLOW_UNFILTERED` | Development only. An explicit `1` permits startup after a firewall setup failure. Production requires successful filtering. |

## Isolation and limits

Only the worker and runner share the audit bridge in this Compose project. The runner publishes no host ports. The root entrypoint installs IPv4 and IPv6 OUTPUT rules specific to UID 10002, then drops `CAP_NET_ADMIN` before launching the service. The agent can use public internet destinations, the configured nameservers for DNS, and the loopback LLM proxy. DNS exceptions use the resolver address and the original connection's DNS port so Docker's rewritten destination port works. IPv6 rule installation can be skipped if ip6tables is unavailable and the namespace has no non-loopback IPv6 route.

The supervisor starts each agent in a new session with an explicit environment, a different UID/GID, empty capabilities and `no_new_privs`. Its installation and state are root-private. Only the service receives the runner and gateway credentials. A random per-job token authenticates the agent to the proxy. The proxy admits one request at a time, validates the model and output cap, substitutes the gateway credential, and streams responses. It logs request metadata. Raw request bodies, credential headers and stderr are excluded from the request log.

The deadline and observed cost can stop a run. The supervisor terminates the process group and checks the dedicated UID for detached children before copying files. The CLI reports cumulative cost on its result event. The gateway determines the final charge. Collection rejects symlinks, non-regular files and artifacts over 30 MiB. The service atomically replaces `jobs/<uuid>/state.json`, marks interrupted jobs `failed/runner_restarted` on recovery, and retains the 20 newest terminal jobs. Retry with the same UUID while it is retained to get its status.

## Operator runbook

1. Install the external skill under `/etc/imga/audit-skill`. Give UID 10002 read access to its files and traversal access to its directories. Provision the runner env file with mode 0600. Select models available on your gateway.
2. From the repository root, run `docker compose -f infra/imga/production/docker-compose.yml up -d --build audit-runner api-worker`. Docker creates the named state volume. The runner's healthcheck probes IPv4 loopback. See the [production deployment guide](../../infra/imga/deploy.md).
3. Check `docker inspect --format '{{.State.Health.Status}}' imga-prod-audit-runner` and the worker-facing `GET /healthz` readiness fields. Inspect startup failures with `docker logs imga-prod-audit-runner`. For a missing skill, check the bind mount and permissions. For a missing key, update the env file and recreate the container.
4. Run the isolation check while the service is idle. Set `ISOLATION_TARGETS` in the operator's shell to comma-separated reachable host/port pairs for the Postgres IP, API IP, audit bridge gateway and `169.254.169.254:80`. Choose listening ports when possible. Find actual addresses with `docker inspect` and `docker exec imga-prod-audit-runner ip route`. An unresolvable target fails the check. Clear the two service credentials in the exec environment because Docker normally copies container env into exec processes.

```sh
docker exec -u claude -w /home/claude \
  -e AUDIT_LLM_API_KEY= -e AUDIT_RUNNER_TOKEN= -e HOME=/home/claude \
  -e ISOLATION_TARGETS="$ISOLATION_TARGETS" \
  imga-prod-audit-runner python -I /usr/local/bin/isolation_check.py
```

Some Docker runtimes give an exec process the container's original capability bounding set. To measure the production agent's exact privilege drop, launch the same check through `setpriv`. All checks must print PASS in that context.

```sh
docker exec -u 0 -w /home/claude -e ISOLATION_TARGETS="$ISOLATION_TARGETS" \
  imga-prod-audit-runner sh -c 'exec env -i PATH=/usr/local/bin:/usr/bin:/bin \
  HOME=/home/claude PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers \
  ISOLATION_TARGETS="$ISOLATION_TARGETS" AUDIT_PROXY_PORT="${AUDIT_PROXY_PORT:-8701}" \
  setpriv --reuid=claude --regid=claude --init-groups --no-new-privs \
  --inh-caps=-all --ambient-caps=-all --bounding-set=-all \
  python -I /usr/local/bin/isolation_check.py'
```

## Development and protocol references

From this package directory, using a Python 3.11+ virtual environment, run the following. The tests use a fake CLI, temporary directories and loopback HTTP servers. They require neither root nor external network access.

```sh
python -m pip install -e ".[dev]"
ruff check .
ruff format --check .
mypy src
pytest -q
```

The image pins Claude Code **2.1.332**, the npm `stable` tag verified for this implementation. On a version change, run the pinned binary's `--version` and `--help` and verify print mode, stream-json output, verbose logging, model selection, permission mode, session persistence, strict MCP configuration, the USD limit and the disallowed-tool switch. The tool reference describes both subagent entry points. [Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference) · [Tool reference](https://code.claude.com/docs/en/tools-reference)

The parser reads assistant text and tool calls from `message.content` and counts `message.usage` once per message ID. A terminal `result` supplies final `usage`, `total_cost_usd`, `num_turns`, `is_error`, `subtype` and summary text in `result`. [Headless output](https://code.claude.com/docs/en/headless) · [Agent SDK message types](https://code.claude.com/docs/en/agent-sdk/typescript#sdkresultmessage) · [Cost tracking](https://code.claude.com/docs/en/agent-sdk/cost-tracking)
