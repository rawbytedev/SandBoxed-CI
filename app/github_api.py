from __future__ import annotations

import asyncio
import os
import re
from typing import Any

import httpx

GITHUB_API = "https://api.github.com"
GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "SandBoxed-CI",
}


class GitHubError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub API error {status}: {message}")
        self.status = status


def parse_github_repo(repo_url: str) -> tuple[str, str] | None:
    """Return (owner, repo) for github.com URLs, otherwise None."""
    url = (repo_url or "").strip()
    patterns = (
        r"^https?://(?:www\.)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$",
        r"^ssh://git@github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$",
        r"^git@github\.com:([^/\s]+)/([^/\s]+?)(?:\.git)?$",
    )
    for pattern in patterns:
        match = re.match(pattern, url)
        if match:
            return match.group(1), match.group(2)
    return None


def _headers(token: str | None) -> dict[str, str]:
    headers = dict(GITHUB_HEADERS)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


async def _request(
    method: str,
    path: str,
    token: str | None,
    *,
    json_body: dict[str, Any] | None = None,
) -> Any:
    url = f"{GITHUB_API}{path}"
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.request(method, url, headers=_headers(token), json=json_body)
    if resp.status_code >= 400:
        message = resp.text[:800]
        try:
            body = resp.json()
            message = body.get("message") or message
            errors = body.get("errors")
            if errors:
                message = f"{message} ({errors})"
        except ValueError:
            pass
        raise GitHubError(resp.status_code, message)
    try:
        return resp.json()
    except ValueError as exc:
        raise GitHubError(resp.status_code, f"invalid JSON: {exc}") from exc


async def fetch_repo_info(repo_url: str, token: str | None = None) -> dict[str, Any]:
    """Branches, default branch, and open issues for a repository.

    GitHub repositories use the REST API. Other remotes fall back to
    `git ls-remote` for branch discovery.
    """
    parsed = parse_github_repo(repo_url)
    if parsed is None:
        return await _fetch_generic_repo_info(repo_url)

    owner, repo = parsed
    result: dict[str, Any] = {
        "provider": "github",
        "owner": owner,
        "repo": repo,
        "default_branch": None,
        "branches": [],
        "issues": [],
        "warnings": [],
    }

    try:
        data = await _request("GET", f"/repos/{owner}/{repo}", token)
        result["default_branch"] = data.get("default_branch")
    except GitHubError as exc:
        result["warnings"].append(str(exc))

    try:
        branches = await _request("GET", f"/repos/{owner}/{repo}/branches?per_page=100", token)
        result["branches"] = [
            {"name": b.get("name"), "sha": (b.get("commit") or {}).get("sha")}
            for b in branches
            if isinstance(b, dict) and b.get("name")
        ]
    except GitHubError as exc:
        result["warnings"].append(str(exc))

    try:
        issues = await _request(
            "GET",
            f"/repos/{owner}/{repo}/issues?state=open&per_page=50&sort=created&direction=desc",
            token,
        )
        result["issues"] = [
            {
                "number": issue.get("number"),
                "title": issue.get("title") or "",
                "body": issue.get("body") or "",
                "url": issue.get("html_url") or "",
                "labels": [lbl.get("name") for lbl in (issue.get("labels") or []) if isinstance(lbl, dict)],
            }
            for issue in issues
            if isinstance(issue, dict) and "pull_request" not in issue
        ]
    except GitHubError as exc:
        result["warnings"].append(str(exc))

    return result


async def _fetch_generic_repo_info(repo_url: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "provider": "generic",
        "owner": None,
        "repo": None,
        "default_branch": None,
        "branches": [],
        "issues": [],
        "warnings": [],
    }
    try:
        stdout = await _git_ls_remote(repo_url)
    except Exception as exc:
        result["warnings"].append(f"Could not inspect branches: {exc}")
        return result

    for line in stdout.splitlines():
        if line.startswith("ref: ") and line.endswith("\tHEAD"):
            ref = line[5:].split("\t", 1)[0]
            if ref.startswith("refs/heads/"):
                result["default_branch"] = ref[len("refs/heads/"):]
            continue
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            name = parts[1][len("refs/heads/"):]
            if name:
                result["branches"].append({"name": name, "sha": parts[0]})
    return result


async def _git_ls_remote(repo_url: str) -> str:
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"})
    proc = await asyncio.create_subprocess_exec(
        "git",
        "ls-remote",
        "--symref",
        "--heads",
        repo_url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=25.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("git ls-remote timed out")
    if proc.returncode != 0:
        raise RuntimeError(stderr.decode(errors="replace").strip()[:400] or "git ls-remote failed")
    return stdout.decode(errors="replace")


async def get_default_branch(repo_url: str, token: str | None = None) -> str | None:
    parsed = parse_github_repo(repo_url)
    if parsed is not None:
        owner, repo = parsed
        data = await _request("GET", f"/repos/{owner}/{repo}", token)
        return data.get("default_branch")
    info = await _fetch_generic_repo_info(repo_url)
    return info.get("default_branch")


async def open_pull_request(
    repo_url: str,
    token: str,
    *,
    head: str,
    base: str,
    title: str,
    body: str,
) -> dict[str, Any]:
    parsed = parse_github_repo(repo_url)
    if parsed is None:
        raise GitHubError(400, "pull requests require a github.com repository URL")
    owner, repo = parsed
    return await _request(
        "POST",
        f"/repos/{owner}/{repo}/pulls",
        token,
        json_body={"head": head, "base": base, "title": title, "body": body},
    )


async def comment_on_issue(repo_url: str, token: str, issue_number: int, body: str) -> dict[str, Any]:
    parsed = parse_github_repo(repo_url)
    if parsed is None:
        raise GitHubError(400, "issue comments require a github.com repository URL")
    owner, repo = parsed
    return await _request(
        "POST",
        f"/repos/{owner}/{repo}/issues/{issue_number}/comments",
        token,
        json_body={"body": body},
    )


def extract_issue_number(issue_text: str, repo_url: str) -> int | None:
    """Pull an issue number out of a pasted GitHub issue URL or '#123'."""
    text = issue_text or ""
    parsed = parse_github_repo(repo_url)
    if parsed is None:
        return None
    owner, repo = parsed
    url_pattern = re.compile(
        rf"https?://(?:www\.)?github\.com/{re.escape(owner)}/{re.escape(repo)}/issues/(\d+)",
        re.IGNORECASE,
    )
    match = url_pattern.search(text)
    if match:
        return int(match.group(1))
    match = re.search(r"(?:^|\s)#(\d+)\b", text)
    return int(match.group(1)) if match else None


def build_fix_branch(base_branch: str, run_id: str) -> str:
    """Clear, branch-specific name, e.g. sandboxed-fix/main-run_abc123."""
    safe_base = re.sub(r"[^A-Za-z0-9._-]+", "-", base_branch or "base").strip(".-")
    safe_base = safe_base[:60] or "base"
    safe_run = re.sub(r"[^A-Za-z0-9._-]+", "-", run_id).strip(".-") or "run"
    return f"sandboxed-fix/{safe_base}-{safe_run}"
