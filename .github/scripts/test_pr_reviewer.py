import unittest
from unittest.mock import MagicMock, patch
import json
import os

from pr_reviewer import get_open_prs, check_ci_status, check_scope, perform_review

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        self.repo_mock = MagicMock()

    def test_get_open_prs_filters_correctly(self):
        pr1 = MagicMock(draft=False, number=1)
        label1 = MagicMock()
        label1.name = 'bug'
        pr1.get_labels.return_value = [label1]

        pr2 = MagicMock(draft=True, number=2) # Should be filtered out

        pr3 = MagicMock(draft=False, number=3)
        label3 = MagicMock()
        label3.name = 'wip'
        pr3.get_labels.return_value = [label3] # Should be filtered out

        pr4 = MagicMock(draft=False, number=4)
        label4 = MagicMock()
        label4.name = 'hold'
        pr4.get_labels.return_value = [label4] # Should be filtered out

        pr5 = MagicMock(draft=False, number=5)
        label5 = MagicMock()
        label5.name = 'do-not-merge'
        pr5.get_labels.return_value = [label5] # Should be filtered out

        pr6 = MagicMock(draft=False, number=6)
        label6 = MagicMock()
        label6.name = 'enhancement'
        pr6.get_labels.return_value = [label6]

        self.repo_mock.get_pulls.return_value = [pr1, pr2, pr3, pr4, pr5, pr6]

        filtered_prs = get_open_prs(self.repo_mock)

        self.assertEqual(len(filtered_prs), 2)
        self.assertEqual(filtered_prs[0].number, 1)
        self.assertEqual(filtered_prs[1].number, 6)

    def test_check_ci_status_success(self):
        pr = MagicMock()
        last_commit = MagicMock()
        pr.get_commits.return_value.reversed = [last_commit]

        status = MagicMock()
        status.state = 'success'
        last_commit.get_combined_status.return_value = status

        suite = MagicMock()
        suite.status = 'completed'
        suite.conclusion = 'success'
        last_commit.get_check_suites.return_value = [suite]

        self.assertTrue(check_ci_status(self.repo_mock, pr))
        pr.create_issue_comment.assert_not_called()

    def test_check_ci_status_pending(self):
        pr = MagicMock()
        last_commit = MagicMock()
        pr.get_commits.return_value.reversed = [last_commit]

        status = MagicMock()
        status.state = 'pending'
        last_commit.get_combined_status.return_value = status

        self.assertFalse(check_ci_status(self.repo_mock, pr))
        pr.create_issue_comment.assert_called_once_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")

    def test_check_scope_too_large(self):
        pr = MagicMock()
        # Mock 31 files
        files = [MagicMock(filename=f"file{i}.py") for i in range(31)]
        pr.get_files.return_value = files

        self.assertFalse(check_scope(pr))
        pr.create_issue_comment.assert_called_once_with("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")

    def test_check_scope_infrastructure(self):
        pr = MagicMock()
        file = MagicMock()
        file.filename = ".github/workflows/ci.yml"
        pr.get_files.return_value = [file]

        self.assertFalse(check_scope(pr))
        pr.create_issue_comment.assert_called_once_with("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")

    def test_check_scope_safe(self):
        pr = MagicMock()
        file = MagicMock()
        file.filename = "src/app.js"
        pr.get_files.return_value = [file]

        self.assertTrue(check_scope(pr))
        pr.create_issue_comment.assert_not_called()

    @patch('pr_reviewer.openai.OpenAI')
    @patch.dict(os.environ, {"OPENAI_API_KEY": "fake_key"})
    def test_perform_review_approved(self, mock_openai):
        mock_client = MagicMock()
        mock_openai.return_value = mock_client
        mock_response = MagicMock()
        mock_message = MagicMock()
        mock_message.content = json.dumps({
            "approved": True,
            "summary": "Looks good",
            "issues": ""
        })
        mock_response.choices = [MagicMock(message=mock_message)]
        mock_client.chat.completions.create.return_value = mock_response

        pr = MagicMock()
        file = MagicMock()
        file.filename = "src/app.js"
        file.patch = "+ console.log('hello');"
        pr.get_files.return_value = [file]

        result = perform_review(pr)

        self.assertTrue(result["approved"])
        self.assertEqual(result["summary"], "Looks good")

    @patch('pr_reviewer.openai.OpenAI')
    @patch.dict(os.environ, {"OPENAI_API_KEY": "fake_key"})
    def test_perform_review_rejected(self, mock_openai):
        mock_client = MagicMock()
        mock_openai.return_value = mock_client
        mock_response = MagicMock()
        mock_message = MagicMock()
        mock_message.content = json.dumps({
            "approved": False,
            "summary": "",
            "issues": "Hardcoded secret found."
        })
        mock_response.choices = [MagicMock(message=mock_message)]
        mock_client.chat.completions.create.return_value = mock_response

        pr = MagicMock()
        file = MagicMock()
        file.filename = "src/app.js"
        file.patch = "+ const apiKey = '12345';"
        pr.get_files.return_value = [file]

        result = perform_review(pr)

        self.assertFalse(result["approved"])
        self.assertEqual(result["issues"], "Hardcoded secret found.")

if __name__ == '__main__':
    unittest.main()
