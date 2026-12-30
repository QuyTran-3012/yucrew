from datetime import UTC, datetime

from aegisflow.delivery.git import commit_tree, run_git
from aegisflow.delivery.github_api import GitHubFailed
from aegisflow.delivery.github_merge import State
from aegisflow.delivery.protection import Protection
from tests.delivery.test_draft_pr import GitHub


class WorkflowGitHub(GitHub):
    def __init__(self, lab):
        super().__init__(lab.github.intent, lab.github.head)
        self.lab = lab
        self.states: dict[str, State] = {"ci": "success", "security": "success"}
        self.merges = []
        self.lost = False
        self.unreadable = False

    def find_pulls(self, remote, head_branch):
        return tuple(p for p in self.pulls if p.head_ref == head_branch)

    def create_draft(self, remote, **kwargs):
        pull = self.pull().model_copy(update={"number": len(self.pulls) + 1})
        self.pulls.append(pull)
        self.creates += 1
        return pull

    def get_pull(self, remote, number):
        if self.unreadable:
            self.unreadable = False
            raise GitHubFailed("unknown_outcome")
        pull = next(p for p in self.pulls if p.number == number)
        head = self.lab.git(self.lab.remote, "rev-parse", "refs/heads/" + pull.head_ref)
        base = self.lab.git(self.lab.remote, "rev-parse", "refs/heads/main")
        return pull.model_copy(update={"head_sha": head, "base_sha": base})

    def protection(self, remote, branch):
        return Protection(
            required=("ci", "security"), strict=True, bypassable=False, merge_queue=False, readable=True
        )

    def check_states(self, remote, sha):
        return self.states

    def mark_ready(self, remote, pull):
        self.pulls[pull.number - 1] = pull.model_copy(update={"draft": False})

    def squash(self, remote, number, *, head_sha, title, body):
        pull = self.get_pull(remote, number)
        assert pull.head_sha == head_sha
        self.merges.append(number)
        tree = run_git(self.lab.remote, "rev-parse", head_sha + "^{tree}").decode().strip()
        sha = commit_tree(self.lab.remote, tree, pull.base_sha, message="merge", at=datetime.now(UTC))
        run_git(self.lab.remote, "update-ref", "refs/heads/main", sha, pull.base_sha)
        self.pulls[number - 1] = pull.model_copy(
            update={"state": "closed", "merged": True, "merge_commit_sha": sha}
        )
        if self.lost:
            self.unreadable = True
            raise GitHubFailed("unknown_outcome")
        return sha
