"""Git hooks of a research repository (run by `git receive-pack`; no database access).

pre-receive: only refs/heads/<TEAM_SYNC_BRANCH> may be pushed, and every new commit must
satisfy the repository rules. A rejected push is discarded together with its objects.
post-receive: the accepted branch is promoted to main automatically; the result is printed
to the pusher. The application then re-reads main to update its index.
"""

import os
import sys

from team_sync import repo_rules as rules
from team_sync.repo import ZERO, GitRepo, RepoError


def say(text):
    print(f"team-sync: {text}", file=sys.stderr)


def updates():
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) == 3:
            yield parts


def pre_receive(repo, branch):
    for _, new, ref in updates():
        if not branch or ref != f"refs/heads/{branch}":
            who = os.environ.get("TEAM_SYNC_ACTOR_NAME", "?")
            say(
                f"you are authenticated as {who}; that identity may push only to "
                f"{branch or '(no branch)'}, not {ref}."
            )
            say(
                "If that is not you, git is using another identity's token (a URL with a "
                "token, a stored credential or the owner's file): run the `git.setup` "
                "line from repo_info in this clone and push again."
            )
            return 1
        if new == ZERO:
            say("deleting branches is not allowed")
            return 1
        try:
            repo.validate_range(repo.head(), new)
            name, email = (
                os.environ.get("TEAM_SYNC_GIT_NAME"),
                os.environ.get("TEAM_SYNC_GIT_EMAIL"),
            )
            if name and email:
                repo.check_authors(repo.head(), new, name, email)
        except rules.RuleError as error:
            say(f"rejected: {error.message} ({error.path or error.code})")
            say("nothing was stored; fix the commit (amend or rebase) and push again")
            return 1
        except RepoError as error:
            say(f"rejected: {error.message}")
            return 1
    return 0


def post_receive(repo, branch):
    for _, _, ref in updates():
        if ref != f"refs/heads/{branch}":
            continue
        try:
            result = repo.promote(branch, os.environ.get("TEAM_SYNC_ACTOR_NAME", "agent"))
        except rules.RuleError as error:
            say(f"not promoted to main: {error.message} ({error.path})")
        except RepoError as error:
            say(f"not promoted to main: {error.message}")
            for name in error.extra.get("files", []):
                say(f"  conflict: {name}")
        else:
            say(f"main is now {result['main'][:10]} ({result['status']})")
    return 0


def main(stage):
    repo = GitRepo(os.environ["GIT_DIR"])
    branch = os.environ.get("TEAM_SYNC_BRANCH", "")
    return {"pre-receive": pre_receive, "post-receive": post_receive}[stage](repo, branch)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
