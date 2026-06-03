import unittest
from unittest.mock import MagicMock, patch
import os
import pr_reviewer

class TestPRReviewerSetup(unittest.TestCase):
    @patch('pr_reviewer.Github')
    @patch('pr_reviewer.OpenAI')
    @patch.dict(os.environ, {
        "GITHUB_TOKEN": "fake_token",
        "OPENAI_API_KEY": "fake_openai_key",
        "GITHUB_REPOSITORY": "fake_owner/fake_repo"
    })
    def test_setup_clients_success(self, mock_openai, mock_github):
        mock_gh_instance = MagicMock()
        mock_github.return_value = mock_gh_instance

        mock_repo = MagicMock()
        mock_gh_instance.get_repo.return_value = mock_repo

        mock_openai_instance = MagicMock()
        mock_openai.return_value = mock_openai_instance

        repo, openai_client = pr_reviewer.setup_clients()

        mock_github.assert_called_once_with("fake_token")
        mock_gh_instance.get_repo.assert_called_once_with("fake_owner/fake_repo")
        mock_openai.assert_called_once_with(api_key="fake_openai_key")
        self.assertEqual(repo, mock_repo)
        self.assertEqual(openai_client, mock_openai_instance)

class TestPRFiltering(unittest.TestCase):
    def test_get_prs_to_review(self):
        mock_repo = MagicMock()

        pr_draft = MagicMock()
        pr_draft.draft = True

        pr_wip = MagicMock()
        pr_wip.draft = False
        label_wip = MagicMock()
        label_wip.name = "wip"
        pr_wip.get_labels.return_value = [label_wip]

        pr_valid = MagicMock()
        pr_valid.draft = False
        label_other = MagicMock()
        label_other.name = "enhancement"
        pr_valid.get_labels.return_value = [label_other]

        mock_repo.get_pulls.return_value = [pr_draft, pr_wip, pr_valid]

        prs = pr_reviewer.get_prs_to_review(mock_repo)

        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0], pr_valid)

class TestCIChecking(unittest.TestCase):
    def test_ci_status_no_commits(self):
        pr = MagicMock()
        commits = MagicMock()
        commits.totalCount = 0
        pr.get_commits.return_value = commits

        passed, msg = pr_reviewer.check_ci_status(None, pr)
        self.assertFalse(passed)
        self.assertEqual(msg, "No commits found in PR.")

    def test_ci_status_passed(self):
        pr = MagicMock()
        commits = MagicMock()
        commits.totalCount = 1
        commit = MagicMock()
        commits.__getitem__.return_value = commit
        pr.get_commits.return_value = commits

        status = MagicMock()
        status.context = "ci/tests"
        status.state = "success"
        commit.get_statuses.return_value = [status]
        commit.get_check_runs.return_value = []

        passed, msg = pr_reviewer.check_ci_status(None, pr)
        self.assertTrue(passed)
        self.assertEqual(msg, "CI checks passed.")

    def test_ci_status_failed(self):
        pr = MagicMock()
        commits = MagicMock()
        commits.totalCount = 1
        commit = MagicMock()
        commits.__getitem__.return_value = commit
        pr.get_commits.return_value = commits

        status = MagicMock()
        status.context = "ci/tests"
        status.state = "failure"
        commit.get_statuses.return_value = [status]
        commit.get_check_runs.return_value = []

        passed, msg = pr_reviewer.check_ci_status(None, pr)
        self.assertFalse(passed)
        self.assertIn("❌ Merge blocked", msg)

class TestScopingAndReview(unittest.TestCase):
    def test_check_scope_too_many_files(self):
        pr = MagicMock()
        pr.changed_files = 31

        passed, msg = pr_reviewer.check_scope(pr)
        self.assertFalse(passed)
        self.assertIn("Large scope", msg)

    def test_check_scope_core_infra(self):
        pr = MagicMock()
        pr.changed_files = 5
        file_mock = MagicMock()
        file_mock.filename = "Dockerfile"
        pr.get_files.return_value = [file_mock]

        passed, msg = pr_reviewer.check_scope(pr)
        self.assertFalse(passed)
        self.assertIn("Large scope", msg)

    def test_check_scope_ok(self):
        pr = MagicMock()
        pr.changed_files = 5
        file_mock = MagicMock()
        file_mock.filename = "src/main.py"
        pr.get_files.return_value = [file_mock]

        passed, msg = pr_reviewer.check_scope(pr)
        self.assertTrue(passed)

    @patch('pr_reviewer.requests.get')
    def test_perform_openai_review_approve(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "+ def test(): pass"
        mock_get.return_value = mock_response

        mock_client = MagicMock()
        mock_completion = MagicMock()
        mock_choice = MagicMock()
        mock_choice.message.content = "APPROVE\nLooks good."
        mock_completion.choices = [mock_choice]
        mock_client.chat.completions.create.return_value = mock_completion

        pr = MagicMock()
        pr.url = "http://api.github.com/repos/fake/fake/pulls/1"

        passed, feedback = pr_reviewer.perform_openai_review(mock_client, pr, "fake_token")
        self.assertTrue(passed)
        self.assertEqual(feedback, "Looks good.")
        mock_get.assert_called_once_with(
            "http://api.github.com/repos/fake/fake/pulls/1",
            headers={
                'Authorization': 'token fake_token',
                'Accept': 'application/vnd.github.v3.diff'
            }
        )

    @patch('pr_reviewer.requests.get')
    def test_perform_openai_review_reject(self, mock_get):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = "+ hardcoded_secret = '123'"
        mock_get.return_value = mock_response

        mock_client = MagicMock()
        mock_completion = MagicMock()
        mock_choice = MagicMock()
        mock_choice.message.content = "REJECT\nSecret found."
        mock_completion.choices = [mock_choice]
        mock_client.chat.completions.create.return_value = mock_completion

        pr = MagicMock()
        pr.url = "http://api.github.com/repos/fake/fake/pulls/2"

        passed, feedback = pr_reviewer.perform_openai_review(mock_client, pr, "fake_token")
        self.assertFalse(passed)
        self.assertEqual(feedback, "Secret found.")
        mock_get.assert_called_once_with(
            "http://api.github.com/repos/fake/fake/pulls/2",
            headers={
                'Authorization': 'token fake_token',
                'Accept': 'application/vnd.github.v3.diff'
            }
        )
