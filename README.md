# Baadal Harness CLI v1.0

A full command-line harness for **authorized** offensive-security work, driven by an
LLM over an OpenAI-compatible gateway. Pure Python 3, standard library only — no GUI,
no Windows/Tk dependencies. Runs on Linux / Kali.

Baadal plans and acts through tools (`run_shell`, `record_finding`, `toolkit_install`,
`learn`, `finish`), files findings in a fixed house style (PoC + numbered repro steps +
verbatim evidence + impact + fix-and-verify), and can orchestrate a squad of named
specialist agents.

## Install

```bash
git clone https://github.com/Aakashsaini-0/baadal_harness_cli_v1.0.git >> baadal-harness-cli
cd baadal-harness-cli
# put it on PATH:
ln -s "$PWD/bin/baadal" ~/.local/bin/baadal
```

Set the gateway (never committed — read from env or local files):

```bash
export BAADAL_BASE_URL="https://<your-openai-compatible-gateway>/v1"
export BAADAL_API_KEY="<your-key>"
# or write them to ~/.baadal/gateway_url and ~/.baadal/gateway_key (chmod 600)
```

Check everything:

```bash
baadal doctor
```

## Commands

| Command | What it does |
|---|---|
| `baadal "task"` / `baadal ask "task"` | one-shot multi-tool agent |
| `baadal chat` | interactive REPL (`/model`, `/provider`, `/new`, `/findings`, `/tools`) |
| `baadal pentest -t <target>` | autonomous pentest → `report.md` + `repro.sh` + `evidence/` |
| `baadal mission "<task>"` | Hermes orchestrator: plan → specialists → best-of → debrief |
| `baadal agents` | list the named specialists |
| `baadal findings list\|show\|export\|clear` | manage filed findings |
| `baadal tools status\|install <names\|all\|core>` | manage the native security toolkit |
| `baadal discover scan\|list\|approve\|reject` | discover + review new tools (owner-gated) |
| `baadal learn stats\|list` · `baadal skills list` | self-learning store |
| `baadal models` · `baadal providers` · `baadal mcp` | LLM / MCP info |
| `baadal config show\|get\|set\|path` | CLI config (`~/.baadal/cli.json`) |
| `baadal doctor` · `baadal version` | environment check / version |

Global flags (after the subcommand): `-p/--provider`, `-m/--model`, `--confirm`
(gate each shell command), `--max-steps N`, `--no-color`.

## Named specialists

`recon` · `hexbrain` · `web` · `strix` · `pentagi` · `deception` · `artex` — dispatched
by the **Hermes** orchestrator in `mission` mode, each with a distilled role brain.

## Layout

```
baadal_cli.py       entrypoint + all subcommands
llm.py              OpenAI-compatible engine (gateway + Claude OAuth bridge)
orchestrator.py     Hermes planning, specialist worker loops, best-of arbitration
agents.py           named specialist roster + brains
findings.py         finding store + house-style report/repro export
toolkit.py          cross-platform native security-tool fetcher
pentest_prompt.py   autonomous pentest system brain
autolearn.py        self-learning store
harness.py          payloads / CVE / wordlist context
discovery.py        tool-discovery quarantine queue
mcp_client.py       MCP server definitions
```

## Scope & ethics

For **authorized** security testing only. The operator is responsible for having
permission to test every target. Prefer non-destructive actions; never run DoS.

## License

Proprietary — all rights reserved. Not open source.
