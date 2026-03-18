#!/usr/bin/env python3
"""
fork-sync — keep a private fork in sync with its upstream.

Usage:  python3 fork-sync.py [--dry-run]

Config: .fork-sync  (place at the repo root alongside this script)
"""

import os
import sys
import subprocess
import shutil
from pathlib import Path

# ── ANSI palette ──────────────────────────────────────────────────────────────

RESET  = "\033[0m"
BOLD   = "\033[1m"
DIM    = "\033[2m"
RED    = "\033[91m"
GREEN  = "\033[92m"
YELLOW = "\033[93m"
CYAN   = "\033[96m"
WHITE  = "\033[97m"

def c(color: str, text: str) -> str:
    return f"{color}{text}{RESET}"

def banner(msg: str) -> None:
    width = min(shutil.get_terminal_size((80, 20)).columns, 80)
    print(f"\n{BOLD}{CYAN}{'─' * width}{RESET}")
    print(f"{BOLD}{WHITE}  {msg}{RESET}")
    print(f"{BOLD}{CYAN}{'─' * width}{RESET}\n")

def ok(msg: str)   -> None: print(f"  {GREEN}✔{RESET}  {msg}")
def info(msg: str) -> None: print(f"  {CYAN}→{RESET}  {msg}")
def warn(msg: str) -> None: print(f"  {YELLOW}⚠{RESET}  {msg}")
def err(msg: str)  -> None: print(f"  {RED}✖{RESET}  {msg}")

def die(msg: str) -> None:
    err(msg)
    sys.exit(1)

# ── Helpers ───────────────────────────────────────────────────────────────────

def git(*args: str, capture: bool = True, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["git"] + list(args)
    return subprocess.run(
        cmd,
        capture_output=capture,
        text=True,
        check=check,
    )

def git_out(*args: str) -> str:
    """Run a git command and return stdout, stripped."""
    return git(*args).stdout.strip()

def pager(text: str) -> None:
    """Display long text through $PAGER / less, falling back to plain print."""
    pager_cmd = os.environ.get("PAGER", "less")
    try:
        proc = subprocess.run(
            [pager_cmd, "-R"],   # -R: honour ANSI colours
            input=text,
            text=True,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        print(text)

def prompt_yn(question: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        raw = input(f"\n  {BOLD}{question}{RESET} {DIM}{hint}{RESET} ").strip().lower()
        if raw in ("", "y", "yes"):
            return True if (raw in ("y", "yes") or default) else False
        if raw in ("n", "no"):
            return False
        warn("Please answer y or n.")

# ── Config ────────────────────────────────────────────────────────────────────

CONFIG_FILE = ".fork-sync"

def load_config() -> dict:
    path = Path(CONFIG_FILE)
    if not path.exists():
        die(
            f"Config file '{CONFIG_FILE}' not found.\n\n"
            "  Create it at the repo root with:\n\n"
            "    upstream_url    = https://github.com/OWNER/REPO.git\n"
            "    upstream_branch = main\n"
        )

    config: dict = {}
    for lineno, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            die(f"{CONFIG_FILE}:{lineno}: expected 'key = value', got: {line!r}")
        key, _, value = line.partition("=")
        config[key.strip()] = value.strip()

    for required in ("upstream_url", "upstream_branch"):
        if not config.get(required):
            die(f"'{required}' is missing from {CONFIG_FILE}")

    return config

# ── Repo sanity check ─────────────────────────────────────────────────────────

def ensure_inside_git_repo() -> None:
    result = git("rev-parse", "--is-inside-work-tree", check=False)
    if result.returncode != 0:
        die("Not inside a git repository.")

def repo_root() -> Path:
    return Path(git_out("rev-parse", "--show-toplevel"))

def current_branch() -> str:
    return git_out("rev-parse", "--abbrev-ref", "HEAD")

# ── Step 1 – upstream remote ──────────────────────────────────────────────────

UPSTREAM_REMOTE = "upstream"

def _github_canonical(url: str) -> str:
    """Normalize GitHub HTTPS and SSH URLs to a common form for comparison."""
    # SSH: git@github.com:OWNER/REPO.git  →  github.com/OWNER/REPO
    if url.startswith("git@github.com:"):
        path = url[len("git@github.com:"):]
    # HTTPS: https://github.com/OWNER/REPO.git  →  github.com/OWNER/REPO
    elif url.startswith("https://github.com/"):
        path = url[len("https://github.com/"):]
    else:
        return url
    return "github.com/" + path.removesuffix(".git")

def ensure_upstream_remote(url: str) -> None:
    remotes = git_out("remote").splitlines()
    if UPSTREAM_REMOTE in remotes:
        existing_url = git_out("remote", "get-url", UPSTREAM_REMOTE)
        if existing_url != url and _github_canonical(existing_url) != _github_canonical(url):
            warn(
                f"Remote '{UPSTREAM_REMOTE}' already exists but points to a different URL:\n"
                f"    existing : {existing_url}\n"
                f"    config   : {url}"
            )
            if prompt_yn("Update the remote URL to match the config?"):
                git("remote", "set-url", UPSTREAM_REMOTE, url)
                ok(f"Remote '{UPSTREAM_REMOTE}' URL updated.")
            else:
                info("Keeping existing remote URL.")
        else:
            ok(f"Remote '{UPSTREAM_REMOTE}' already configured.")
    else:
        git("remote", "add", UPSTREAM_REMOTE, url)
        ok(f"Remote '{UPSTREAM_REMOTE}' added → {url}")

# ── Step 2 – fetch upstream ───────────────────────────────────────────────────

def fetch_upstream() -> None:
    info(f"Fetching {UPSTREAM_REMOTE}…")
    result = git("fetch", UPSTREAM_REMOTE, capture=False)
    ok("Fetch complete.")

# ── Step 3 – check working tree ───────────────────────────────────────────────

def ensure_clean_working_tree() -> None:
    status = git_out("status", "--porcelain")
    if status:
        print()
        err("Your working tree has uncommitted changes:")
        for line in status.splitlines():
            print(f"    {YELLOW}{line}{RESET}")
        print()
        die("Please commit or stash your changes before syncing.")
    ok("Working tree is clean.")

# ── Step 4 – show new commits + diff, then merge ──────────────────────────────

def upstream_ref(branch: str) -> str:
    return f"{UPSTREAM_REMOTE}/{branch}"

def get_new_commits(upstream_branch: str) -> list[dict]:
    ref = upstream_ref(upstream_branch)
    raw = git_out(
        "log",
        "HEAD.." + ref,
        "--pretty=format:%H\t%h\t%an\t%ar\t%s",
    )
    if not raw:
        return []
    commits = []
    for line in raw.splitlines():
        sha, short, author, when, subject = line.split("\t", 4)
        commits.append({"sha": sha, "short": short, "author": author, "when": when, "subject": subject})
    return commits

def display_commit_list(commits: list[dict]) -> None:
    col_w = min(shutil.get_terminal_size((80, 20)).columns, 120)
    subject_w = col_w - 52   # rough: hash(7) + author(18) + when(14) + padding

    header = (
        f"  {BOLD}{DIM}{'SHA':>7}  {'SUBJECT':<{max(subject_w,10)}}  {'AUTHOR':<18}  {'WHEN'}{RESET}"
    )
    print(header)
    print(f"  {DIM}{'─' * (col_w - 4)}{RESET}")

    for i, c_ in enumerate(commits):
        subj = c_["subject"]
        if len(subj) > subject_w:
            subj = subj[: subject_w - 1] + "…"
        author = c_["author"]
        if len(author) > 18:
            author = author[:17] + "…"
        row = f"  {YELLOW}{c_['short']:>7}{RESET}  {subj:<{max(subject_w,10)}}  {DIM}{author:<18}  {c_['when']}{RESET}"
        print(row)

DIFF_EXCLUDE = [".fork-sync", "fork-sync.py"]

def get_diff(upstream_branch: str) -> str:
    ref = upstream_ref(upstream_branch)
    exclude_args = [f":(exclude){f}" for f in DIFF_EXCLUDE]
    return git_out("diff", "HEAD", ref, "--", ".", *exclude_args)

def colorise_diff(diff: str) -> str:
    """Add ANSI colour to a plain diff string."""
    lines = []
    for line in diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            lines.append(f"{BOLD}{WHITE}{line}{RESET}")
        elif line.startswith("+"):
            lines.append(f"{GREEN}{line}{RESET}")
        elif line.startswith("-"):
            lines.append(f"{RED}{line}{RESET}")
        elif line.startswith("@@"):
            lines.append(f"{CYAN}{line}{RESET}")
        elif line.startswith("diff ") or line.startswith("index "):
            lines.append(f"{BOLD}{DIM}{line}{RESET}")
        else:
            lines.append(line)
    return "\n".join(lines)

def do_merge(upstream_branch: str, dry_run: bool) -> None:
    ref = upstream_ref(upstream_branch)
    if dry_run:
        warn(f"DRY RUN — would execute: git merge {ref} --ff")
        return
    info(f"Running: git merge {ref} --ff")
    print()
    result = git("merge", ref, "--ff", capture=False, check=False)
    if result.returncode == 0:
        print()
        ok("Merge complete! 🎉")
    else:
        print()
        err("Merge finished with conflicts. Resolve them, then commit.")
        sys.exit(result.returncode)

# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    dry_run = "--dry-run" in sys.argv

    banner("fork-sync  —  upstream merge helper" + (" [DRY RUN]" if dry_run else ""))

    # Change to repo root so relative paths always work
    ensure_inside_git_repo()
    os.chdir(repo_root())

    # Load config
    cfg = load_config()
    upstream_url    = cfg["upstream_url"]
    upstream_branch = cfg["upstream_branch"]
    branch          = current_branch()

    info(f"Current branch : {BOLD}{branch}{RESET}")
    info(f"Upstream remote: {BOLD}{upstream_url}{RESET}")
    info(f"Upstream branch: {BOLD}{upstream_branch}{RESET}")
    print()

    # 1) Ensure remote exists
    banner("Step 1 — upstream remote")
    ensure_upstream_remote(upstream_url)

    # 2) Fetch
    banner("Step 2 — fetch upstream")
    fetch_upstream()

    # 3) Clean working tree
    banner("Step 3 — working tree check")
    ensure_clean_working_tree()

    # 4) New commits
    banner("Step 4 — review & merge")
    commits = get_new_commits(upstream_branch)

    if not commits:
        ok("Already up to date. Nothing to merge.")
        print()
        return

    n = len(commits)
    info(f"{BOLD}{n}{RESET} new commit{'s' if n != 1 else ''} on "
         f"{UPSTREAM_REMOTE}/{upstream_branch} ahead of {BOLD}{branch}{RESET}:\n")
    display_commit_list(commits)

    # Optional: show full diff
    if prompt_yn("Show full diff?", default=False):
        diff = get_diff(upstream_branch)
        if diff:
            pager(colorise_diff(diff))
        else:
            info("(diff is empty)")

    # Confirm merge
    if not prompt_yn(f"Merge {UPSTREAM_REMOTE}/{upstream_branch} into {branch}?"):
        warn("Merge cancelled.")
        print()
        sys.exit(0)

    do_merge(upstream_branch, dry_run)
    print()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(f"\n\n  {DIM}Interrupted.{RESET}\n")
        sys.exit(130)
