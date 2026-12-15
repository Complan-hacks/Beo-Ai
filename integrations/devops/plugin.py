"""
Git, GitHub, Remote SSH & Docker DevOps Integration (`integrations/devops/plugin.py`).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import requests

from Brain.integrations_loader import BaseTool, get_secret_vault


def _run_cmd(args: List[str], cwd: str = ".", timeout: int = 20) -> subprocess.CompletedProcess:
    target = str(Path(cwd).resolve()) if cwd and os.path.exists(cwd) else os.getcwd()
    return subprocess.run(args, cwd=target, capture_output=True, text=True, timeout=timeout)


def _ssh_run(host: str, username: str, command: str, port: int = 22, timeout: int = 20) -> Dict[str, Any]:
    import paramiko

    vault = get_secret_vault()
    password = vault.get_secret(f"SSH_PASSWORD_{host}") or vault.get_secret("SSH_PASSWORD")
    key_path = vault.get_secret(f"SSH_KEY_PATH_{host}") or vault.get_secret("SSH_KEY_PATH")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kw: Dict[str, Any] = {"hostname": host, "port": int(port), "username": username, "timeout": 12}
    if key_path and os.path.exists(key_path):
        connect_kw["key_filename"] = key_path
    elif password:
        connect_kw["password"] = password

    try:
        client.connect(**connect_kw)
        _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        out = stdout.read().decode("utf-8", errors="replace").strip()
        err = stderr.read().decode("utf-8", errors="replace").strip()
        rc = stdout.channel.recv_exit_status()
        return {"status": "success" if rc == 0 else "error", "returncode": rc, "stdout": out, "stderr": err}
    finally:
        client.close()


class GitStatusDiffTool(BaseTool):
    name = "git_status_diff"
    description = "Inspect git working tree status, diff stats, and recent commits."
    access_level = "read"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        repo = str(params.get("repo") or ".").strip()
        try:
            st = _run_cmd(["git", "status", "--short", "--branch"], cwd=repo)
            df = _run_cmd(["git", "diff", "--stat"], cwd=repo)
            lg = _run_cmd(["git", "log", "-n", "4", "--oneline"], cwd=repo)
        except Exception as exc:
            return {"status": "error", "response": f"Git inspection failed: {exc}"}

        status_txt = (st.stdout or "").strip()
        diff_txt = (df.stdout or "").strip()
        log_txt = (lg.stdout or "").strip()
        try:
            from Brain.context_graph import get_context_graph
            get_context_graph().register_terminal_run("git status --short", cwd=repo, stdout=status_txt, stderr=st.stderr or "", exit_code=st.returncode)
        except Exception:
            pass
        return {
            "status": "success" if st.returncode == 0 else "error",
            "branch_status": status_txt,
            "diff_stat": diff_txt,
            "recent_commits": log_txt,
            "glance_card": {
                "card_id": "devops_git_status",
                "title": "DEVOPS // GIT STATUS",
                "payload": {
                    "header": Path(repo).resolve().name,
                    "code_snippet": {
                        "language": "git",
                        "code": "\n".join(x for x in (status_txt, diff_txt, log_txt) if x) or "Clean working tree.",
                    },
                },
            },
            "response": status_txt.splitlines()[0] if status_txt else "Working tree clean.",
        }


class GitCommitAndPushTool(BaseTool):
    name = "git_commit_and_push"
    description = "Stage, commit, and optionally push git changes (Risk-Gated)."
    access_level = "write"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        repo = str(params.get("repo") or ".").strip()
        message = str(params.get("message") or "").strip()
        push_flag = str(params.get("push", "false")).strip().lower() in ("true", "1", "yes")
        branch = str(params.get("branch") or "").strip()
        if not message:
            return {"status": "error", "response": "Commit message is required."}

        try:
            _run_cmd(["git", "add", "-A"], cwd=repo)
            cm = _run_cmd(["git", "commit", "-m", message], cwd=repo)
            if cm.returncode != 0:
                err = (cm.stderr or cm.stdout or "").strip()
                return {"status": "error", "error": err, "response": f"Git commit failed: {err[:140]}"}
            pushed = False
            if push_flag:
                push_args = ["git", "push"] + (["origin", branch] if branch else [])
                ps = _run_cmd(push_args, cwd=repo, timeout=30)
                if ps.returncode != 0:
                    return {"status": "error", "error": ps.stderr, "response": f"Committed, but push failed: {ps.stderr[:120]}"}
                pushed = True
            return {
                "status": "success",
                "pushed": pushed,
                "message": message,
                "response": f"Committed '{message}'" + (" and pushed." if pushed else "."),
            }
        except Exception as exc:
            return {"status": "error", "response": f"Git operation failed: {exc}"}


class GitHubPRIssuesTool(BaseTool):
    name = "github_pr_issues"
    description = "Fetch GitHub PRs or issues via `gh` CLI or GitHub token."
    access_level = "read"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        kind_raw = str(params.get("kind") or "prs").lower()
        is_issue = "issue" in kind_raw
        repo = str(params.get("repo") or "").strip()

        items: List[Dict[str, Any]] = []
        # 1. Try gh CLI first
        try:
            cmd = ["gh", "issue" if is_issue else "pr", "list", "--limit", "10", "--json", "number,title,state,author"]
            if repo:
                cmd.extend(["--repo", repo])
            res = _run_cmd(cmd, timeout=15)
            if res.returncode == 0 and res.stdout.strip():
                items = json.loads(res.stdout)
        except Exception:
            items = []

        # 2. GitHub REST API fallback via keyring token
        if not items and repo and "/" in repo:
            token = get_secret_vault().get_secret("GITHUB_TOKEN")
            headers = {"Accept": "application/vnd.github+json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                endpoint = "issues" if is_issue else "pulls"
                r = requests.get(f"https://api.github.com/repos/{repo}/{endpoint}", headers=headers, params={"per_page": 10}, timeout=10)
                if r.status_code == 200:
                    for row in r.json():
                        items.append({
                            "number": row.get("number"),
                            "title": row.get("title"),
                            "state": row.get("state"),
                            "author": {"login": (row.get("user") or {}).get("login", "")},
                        })
            except Exception:
                pass

        label = "Issues" if is_issue else "Pull Requests"
        rows = [[f"#{x.get('number')}", str(x.get("title", ""))[:42], str(x.get("state", ""))] for x in items[:8]]
        return {
            "status": "success",
            "kind": label,
            "items": items,
            "glance_card": {
                "card_id": f"github_{'issues' if is_issue else 'prs'}",
                "title": f"DEVOPS // GITHUB {label.upper()}",
                "payload": {
                    "header": repo or "Current Repository",
                    "badge_row": [{"label": f"{len(items)} {label}", "tone": "cyan"}],
                    "table": {"columns": ["ID", "Title", "State"], "rows": rows or [["-", "None found", "-"]]},
                },
            },
            "response": f"Found {len(items)} GitHub {label.lower()}.",
        }


class SSHExecOrLogsTool(BaseTool):
    name = "ssh_exec_or_logs"
    description = "Run remote SSH commands or tail server logs on a Linux VPS via paramiko."
    access_level = "write"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        vault = get_secret_vault()
        host = str(params.get("host") or vault.get_secret("SSH_HOST") or "").strip()
        user = str(params.get("username") or vault.get_secret("SSH_USER") or "root").strip()
        port = int(params.get("port") or 22)
        cmd = str(params.get("command") or "uptime && df -h && free -m").strip()
        if not host:
            return {"status": "error", "response": "SSH host is required."}

        try:
            res = _ssh_run(host, user, cmd, port=port)
            try:
                from Brain.context_graph import get_context_graph
                get_context_graph().register_terminal_run(f"ssh {user}@{host} '{cmd}'", cwd=".", stdout=res.get("stdout", ""), stderr=res.get("stderr", ""), exit_code=res.get("returncode", 0))
            except Exception:
                pass
            return {
                **res,
                "host": host,
                "command": cmd,
                "glance_card": {
                    "card_id": f"ssh_{host}",
                    "title": f"SSH // {host.upper()}",
                    "payload": {
                        "header": f"{user}@{host}",
                        "subtitle": cmd,
                        "code_snippet": {"language": "bash", "code": (res.get("stdout") or res.get("stderr") or "(no output)")[:1500]},
                    },
                },
                "response": f"SSH command finished on {host} (exit {res.get('returncode')}).",
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc), "response": f"SSH error on {host}: {exc}"}


class DockerManageTool(BaseTool):
    name = "docker_manage"
    description = "Inspect Docker containers, tail logs, or restart services locally or via SSH."
    access_level = "write"

    def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        action = str(params.get("action") or "ps").strip().lower()
        container = str(params.get("container") or "").strip()
        host = str(params.get("host") or "").strip()
        tail = int(params.get("tail") or 40)

        if action == "ps":
            d_args = ["docker", "ps", "--format", "table {{.Names}}\t{{.Status}}\t{{.Ports}}"]
        elif action == "logs" and container:
            d_args = ["docker", "logs", "--tail", str(tail), container]
        elif action in ("restart", "start", "stop") and container:
            d_args = ["docker", action, container]
        else:
            return {"status": "error", "response": f"Unsupported docker action '{action}' or missing container."}

        try:
            if host:
                vault = get_secret_vault()
                user = str(params.get("username") or vault.get_secret("SSH_USER") or "root").strip()
                res = _ssh_run(host, user, " ".join(d_args))
                out = res.get("stdout") or res.get("stderr") or ""
                rc = int(res.get("returncode", 1))
            else:
                proc = _run_cmd(d_args, timeout=25)
                out = (proc.stdout or proc.stderr or "").strip()
                rc = proc.returncode
            return {
                "status": "success" if rc == 0 else "error",
                "action": action,
                "container": container,
                "output": out[:3000],
                "glance_card": {
                    "card_id": "devops_docker",
                    "title": f"DOCKER // {action.upper()}",
                    "payload": {
                        "header": container or host or "Local Docker",
                        "code_snippet": {"language": "text", "code": out[:1500] or "(no output)"},
                    },
                },
                "response": f"Docker {action}" + (f" on {container}" if container else "") + (" done." if rc == 0 else f" failed (exit {rc})."),
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc), "response": f"Docker error: {exc}"}
