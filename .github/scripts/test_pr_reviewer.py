import unittest
from unittest.mock import patch, MagicMock
import json
import os
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    def test_process_prs_no_token(self, mock_env_get, mock_github):
        mock_env_get.return_value = None
        pr_reviewer.process_prs()
        mock_github.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    def test_process_prs_draft_skip(self, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = True
        mock_repo.get_pulls.return_value = [mock_pr]

        mock_github.return_value.get_repo.return_value = mock_repo

        pr_reviewer.process_prs()

        mock_pr.get_labels.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    def test_process_prs_label_skip(self, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False

        mock_label = MagicMock()
        mock_label.name = "wip"
        mock_pr.get_labels.return_value = [mock_label]

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_github.return_value.get_repo.return_value = mock_repo

        pr_reviewer.process_prs()

        mock_pr.get_files.assert_not_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    def test_process_prs_scope_limit(self, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []

        mock_files = MagicMock()
        mock_files.totalCount = 31
        mock_file = MagicMock()
        mock_file.filename = "somefile.py"
        mock_files.__iter__.return_value = [mock_file]

        mock_pr.get_files.return_value = mock_files

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_github.return_value.get_repo.return_value = mock_repo

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    def test_process_prs_infra_change(self, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []

        mock_files = MagicMock()
        mock_files.totalCount = 1
        mock_file = MagicMock()
        mock_file.filename = "Dockerfile"
        mock_files.__iter__.return_value = [mock_file]

        mock_pr.get_files.return_value = mock_files

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_github.return_value.get_repo.return_value = mock_repo

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    def test_process_prs_merge_conflict(self, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []

        mock_files = MagicMock()
        mock_files.totalCount = 1
        mock_file = MagicMock()
        mock_file.filename = "normal.py"
        mock_files.__iter__.return_value = [mock_file]
        mock_pr.get_files.return_value = mock_files

        mock_pr.mergeable = False

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_github.return_value.get_repo.return_value = mock_repo

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("⚠️ Merge conflict detected. Please rebase with main.")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    def test_process_prs_ci_failed(self, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []

        mock_files = MagicMock()
        mock_files.totalCount = 1
        mock_file = MagicMock()
        mock_file.filename = "normal.py"
        mock_files.__iter__.return_value = [mock_file]
        mock_pr.get_files.return_value = mock_files

        mock_pr.mergeable = True

        mock_commits = MagicMock()
        mock_commits.totalCount = 1
        mock_commit = MagicMock()

        mock_run = MagicMock()
        mock_run.status = "completed"
        mock_run.conclusion = "failure"
        mock_commit.get_check_runs.return_value = [mock_run]
        mock_commit.get_statuses.return_value = []

        mock_commits.__getitem__.return_value = mock_commit
        mock_pr.get_commits.return_value = mock_commits

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_github.return_value.get_repo.return_value = mock_repo

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    def test_process_prs_ci_neutral(self, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []

        mock_files = MagicMock()
        mock_files.totalCount = 1
        mock_file = MagicMock()
        mock_file.filename = "normal.py"
        mock_files.__iter__.return_value = [mock_file]
        mock_pr.get_files.return_value = mock_files

        mock_pr.mergeable = True

        mock_commits = MagicMock()
        mock_commits.totalCount = 1
        mock_commit = MagicMock()

        mock_run = MagicMock()
        mock_run.status = "completed"
        mock_run.conclusion = "neutral"
        mock_commit.get_check_runs.return_value = [mock_run]
        mock_commit.get_statuses.return_value = []

        mock_commits.__getitem__.return_value = mock_commit
        mock_pr.get_commits.return_value = mock_commits

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_github.return_value.get_repo.return_value = mock_repo

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.perform_openai_review')
    def test_process_prs_approve_merge(self, mock_openai, mock_requests_get, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.url = "http://api.github.com/repos/test/repo/pulls/1"

        mock_files = MagicMock()
        mock_files.totalCount = 1
        mock_file = MagicMock()
        mock_file.filename = "normal.py"
        mock_files.__iter__.return_value = [mock_file]
        mock_pr.get_files.return_value = mock_files

        mock_pr.mergeable = True

        mock_commits = MagicMock()
        mock_commits.totalCount = 1
        mock_commit = MagicMock()

        mock_run = MagicMock()
        mock_run.status = "completed"
        mock_run.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_run]
        mock_commit.get_statuses.return_value = []

        mock_commits.__getitem__.return_value = mock_commit
        mock_pr.get_commits.return_value = mock_commits

        # Mock repo to return 1 PR on first call, empty on second call to simulate PR being merged
        mock_repo.get_pulls.side_effect = [[mock_pr], []]
        mock_repo.full_name = "test/repo"

        mock_head_repo = MagicMock()
        mock_head_repo.full_name = "test/repo"
        mock_pr.head.repo = mock_head_repo
        mock_pr.head.ref = "feature-branch"

        mock_github.return_value.get_repo.return_value = mock_repo

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "diff text"
        mock_requests_get.return_value = mock_response

        mock_openai.return_value = {"status": "approve", "summary": ["Looks good"]}

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n\n- Looks good")
        mock_pr.merge.assert_called_with(merge_method="squash")
        mock_repo.get_git_ref.assert_called_with("heads/feature-branch")
        mock_repo.get_git_ref.return_value.delete.assert_called()

    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.os.environ.get')
    @patch('pr_reviewer.requests.get')
    @patch('pr_reviewer.perform_openai_review')
    def test_process_prs_reject(self, mock_openai, mock_requests_get, mock_env_get, mock_github):
        mock_env_get.side_effect = lambda k: "dummy" if k in ["GITHUB_TOKEN", "OPENAI_API_KEY", "GITHUB_REPOSITORY"] else None

        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_pr.number = 1
        mock_pr.draft = False
        mock_pr.get_labels.return_value = []
        mock_pr.url = "http://api.github.com/repos/test/repo/pulls/1"

        mock_files = MagicMock()
        mock_files.totalCount = 1
        mock_file = MagicMock()
        mock_file.filename = "normal.py"
        mock_files.__iter__.return_value = [mock_file]
        mock_pr.get_files.return_value = mock_files

        mock_pr.mergeable = True

        mock_commits = MagicMock()
        mock_commits.totalCount = 1
        mock_commit = MagicMock()

        mock_run = MagicMock()
        mock_run.status = "completed"
        mock_run.conclusion = "success"
        mock_commit.get_check_runs.return_value = [mock_run]
        mock_commit.get_statuses.return_value = []

        mock_commits.__getitem__.return_value = mock_commit
        mock_pr.get_commits.return_value = mock_commits

        mock_repo.get_pulls.return_value = [mock_pr]
        mock_github.return_value.get_repo.return_value = mock_repo

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "diff text"
        mock_requests_get.return_value = mock_response

        mock_openai.return_value = {"status": "reject", "comments": ["Hardcoded secret found"]}

        pr_reviewer.process_prs()

        mock_pr.create_issue_comment.assert_called_with("Automated Code Review Failed:\n\nHardcoded secret found")
        mock_pr.add_to_labels.assert_called_with("needs-human-review")
        mock_pr.merge.assert_not_called()

if __name__ == '__main__':
    unittest.main()
