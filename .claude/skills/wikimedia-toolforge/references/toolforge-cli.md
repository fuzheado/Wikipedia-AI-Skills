# Toolforge CLI Command Reference

Quick reference for the `toolforge` CLI and related commands.

---

## Account & Tools

> ⚠️ **Removed in CLI 0.3.x:** the `toolforge tools ...` command family no longer
> exists. Tool creation and maintainer management are **web-UI only** at
> <https://toolsadmin.wikimedia.org/tools> (create: <https://toolsadmin.wikimedia.org/tools/create>).
>
> | Removed command (CLI ≤ 0.2.x) | Replacement |
> |---|---|
> | `toolforge tools list` | web UI — tool list |
> | `toolforge tools create <name>` | web UI — no CLI equivalent |
> | `toolforge tools delete <name>` | web UI — no CLI equivalent |
> | `toolforge tools maintainers add/remove` | web UI — no CLI equivalent |

## Web Services

| Command | Description |
|---|---|
| `webservice --backend=kubernetes <type> start` | Start a web service |
| `webservice --backend=kubernetes <type> stop` | Stop a web service |
| `webservice --backend=kubernetes <type> restart` | Restart a web service |
| `webservice --backend=kubernetes <type> status` | Check service status |
| `webservice --backend=kubernetes <type> logs` | View service logs |
| `webservice --backend=kubernetes <type> logs --last 50` | Last 50 log lines |

### Web Service Types

| Type | Language/Runtime |
|---|---|
| `python3.11` | Python 3.11 (Flask, Django, FastAPI) |
| `node` | Node.js (Express) |
| `php8.2` | PHP 8.2 |
| `static` | Static file serving (HTML/JS/CSS) |

## Kubernetes Jobs

| Command | Description |
|---|---|
| `toolforge jobs run <name> --command "<cmd>" --image <image>` | Run a job |
| `toolforge jobs list` | List all jobs |
| `toolforge jobs logs <name>` | Show job logs |
| `toolforge jobs delete <name>` | Delete a job |

### Job Options

| Option | Description |
|---|---|
| `--image python3.11` | Container image |
| `--wait` | Wait for completion and show logs |
| `--mem 2Gi` | Memory limit (default 1Gi, max 4Gi) |
| `--cpu 1` | CPU cores (default 1, max 2) |
| `--filelog` | Stream logs to NFS file |
| `--timestamps` | Add timestamps to output |

## Environment Variables

| Command | Description |
|---|---|
| `toolforge envvars create <key> [<value>]` | Create/update an envvar |
| `toolforge envvars list` | List envvars (values hidden; `--show-values` to display) |
| `toolforge envvars delete <key>` | Delete an envvar |
| `toolforge envvars show <key>` | Show a specific envvar |
| `toolforge envvars quota` | Show envvars quota info |

## Cron Jobs

| Command | Description |
|---|---|
| `crontab -l` | List cron jobs |
| `crontab -e` | Edit cron jobs |
| `crontab -r` | Remove all cron jobs |

## File Operations

| Command | Description |
|---|---|
| `ssh <user>@login.toolforge.org` | SSH into bastion |
| `become <tool-name>` | Switch to tool's service account |
| `scp <local> <user>@login.toolforge.org:<remote>` | Copy single file |
| `rsync -avz <local>/ <user>@login.toolforge.org:<remote>/` | Sync directory |

## Database

| Command | Description |
|---|---|
| `sql <database>` | Connect to wiki replicas or ToolsDB (e.g., `sql enwiki_p`). Use `sql --help` for options |

## Useful Paths

| Path | Purpose |
|---|---|
| `/data/project/<tool-name>/` | Tool home directory |
| `/data/project/<tool-name>/www/static/` | Static file serving root |
| `/tmp/` | Local temp (fast, not shared) |

## Useful Aliases to Add to `~/.ssh/config`

```
Host toolforge
    HostName login.toolforge.org
    User your-username
    ForwardAgent yes
    ServerAliveInterval 30
    ServerAliveCountMax 3
```

Then just `ssh toolforge` instead of `ssh user@login.toolforge.org`.
