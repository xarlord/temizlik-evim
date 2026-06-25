import unittest
from unittest.mock import patch, MagicMock
import os
import json
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        os.environ["GITHUB_TOKEN"] = "fake_token"
        os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
        os.environ["OPENAI_API_KEY"] = "fake_openai_key"

    def tearDown(self):
        if "GITHUB_TOKEN" in os.environ:
            del os.environ["GITHUB_TOKEN"]
        if "GITHUB_REPOSITORY" in os.environ:
            del os.environ["GITHUB_REPOSITORY"]
        if "OPENAI_API_KEY" in os.environ:
            del os.environ["OPENAI_API_KEY"]

    @patch('pr_reviewer.Github')
    def test_get_repo(self, mock_github):
        mock_g = MagicMock()
        mock_github.return_value = mock_g
        pr_reviewer.get_repo()
        mock_github.assert_called_with("fake_token")
        mock_g.get_repo.assert_called_with("fake_owner/fake_repo")

    def create_mock_pr(self, number=1, title="Test PR", draft=False, labels=[], mergeable_state="clean", mergeable=True, files=1, infra_change=False):
        mock_pr = MagicMock()
        mock_pr.number = number
        mock_pr.title = title
        mock_pr.draft = draft
        mock_pr.get_labels.return_value = [MagicMock(name=l) for l in labels]
        for l, m in zip(labels, mock_pr.get_labels.return_value):
            m.name = l

        mock_pr.mergeable_state = mergeable_state
        mock_pr.mergeable = mergeable

        mock_files = []
        for i in range(files):
            f = MagicMock()
            f.filename = f"file_{i}.py"
            mock_files.append(f)
        if infra_change:
            f = MagicMock()
            f.filename = "Dockerfile"
            mock_files.append(f)

        mock_pr.get_files.return_value = mock_files
        mock_pr.get_issue_comments.return_value = []

        mock_pr.head.repo.full_name = "fake_owner/fake_repo"
        mock_pr.head.ref = "feature-branch"

        return mock_pr

    def create_mock_commit(self, state="success", check_runs=[]):
        mock_commit = MagicMock()

        mock_status = MagicMock()
        mock_status.state = state
        mock_commit.get_combined_status.return_value = mock_status

        mock_runs = []
        for run_name, run_status, run_conclusion in check_runs:
            run = MagicMock()
            run.name = run_name
            run.status = run_status
            run.conclusion = run_conclusion
            mock_runs.append(run)

        mock_commit.get_check_runs.return_value = mock_runs
        return mock_commit

    @patch('pr_reviewer.get_repo')
    def test_skip_draft_and_wip(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        pr1 = self.create_mock_pr(number=1, draft=True)
        pr2 = self.create_mock_pr(number=2, labels=["wip"])
        mock_repo.get_pulls.return_value = [pr1, pr2]

        pr_reviewer.main()

        # Should not process any PR further
        pr1.get_files.assert_not_called()
        pr2.get_files.assert_not_called()

    @patch('pr_reviewer.get_repo')
    def test_merge_conflict(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        pr1 = self.create_mock_pr(mergeable_state="dirty")
        mock_repo.get_pulls.return_value = [pr1]

        pr_reviewer.main()

        pr1.add_to_labels.assert_called_with("needs-human-review")
        pr1.create_issue_comment.assert_called_with("⚠️ Merge conflict detected. Please rebase with main.")
        pr1.get_files.assert_not_called()

    @patch('pr_reviewer.get_repo')
    def test_large_scope(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        pr1 = self.create_mock_pr(files=31)
        mock_repo.get_pulls.return_value = [pr1]

        pr_reviewer.main()

        pr1.add_to_labels.assert_called_with("needs-human-review")
        pr1.create_issue_comment.assert_called_with("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        pr1.get_commits.assert_not_called()

    @patch('pr_reviewer.get_repo')
    def test_ci_pending(self, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        pr1 = self.create_mock_pr()
        commit = self.create_mock_commit(state="pending")
        pr1.get_commits.return_value = [commit]
        mock_repo.get_pulls.return_value = [pr1]

        pr_reviewer.main()

        pr1.add_to_labels.assert_called_with("needs-human-review")
        pr1.create_issue_comment.assert_called_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.fetch_diff')
    @patch('pr_reviewer.analyze_diff')
    def test_successful_review_and_merge(self, mock_analyze, mock_fetch, mock_get_repo):
        mock_repo = MagicMock()
        mock_repo.full_name = "fake_owner/fake_repo"
        mock_get_repo.return_value = mock_repo

        pr1 = self.create_mock_pr()
        commit = self.create_mock_commit(state="success")
        pr1.get_commits.return_value = [commit]
        # Return pr1 first time, then empty to break loop after re-fetch
        mock_repo.get_pulls.side_effect = [[pr1], []]

        mock_fetch.return_value = "diff text"
        mock_analyze.return_value = {"approved": True, "summary": "Looks good"}

        pr_reviewer.main()

        pr1.merge.assert_called_with(merge_method="squash")
        mock_repo.get_git_ref.assert_called_with("heads/feature-branch")
        mock_repo.get_git_ref().delete.assert_called_once()
        pr1.create_issue_comment.assert_called_with("✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nLooks good")

    @patch('pr_reviewer.get_repo')
    @patch('pr_reviewer.fetch_diff')
    @patch('pr_reviewer.analyze_diff')
    def test_rejected_review(self, mock_analyze, mock_fetch, mock_get_repo):
        mock_repo = MagicMock()
        mock_get_repo.return_value = mock_repo

        pr1 = self.create_mock_pr()
        commit = self.create_mock_commit(state="success")
        pr1.get_commits.return_value = [commit]
        mock_repo.get_pulls.return_value = [pr1]

        mock_fetch.return_value = "diff text"
        mock_analyze.return_value = {"approved": False, "issues": "Bad code."}

        pr_reviewer.main()

        pr1.merge.assert_not_called()
        pr1.add_to_labels.assert_called_with("changes-requested")
        pr1.create_issue_comment.assert_called_with("Bad code.")

if __name__ == '__main__':
    unittest.main()