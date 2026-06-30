import unittest
from unittest.mock import MagicMock, patch
import json
import os
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def setUp(self):
        # Set environment variables for testing
        os.environ["GITHUB_TOKEN"] = "fake_token"
        os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
        os.environ["OPENAI_API_KEY"] = "fake_openai_key"

    @patch("requests.get")
    def test_get_pr_diff(self, mock_get):
        mock_response = MagicMock()
        mock_response.text = "fake diff content"
        mock_response.raise_for_status.return_value = None
        mock_get.return_value = mock_response

        mock_pr = MagicMock()
        mock_pr.url = "http://fake_url"

        diff = pr_reviewer.get_pr_diff(mock_pr)
        self.assertEqual(diff, "fake diff content")
        mock_get.assert_called_once_with("http://fake_url", headers={
            "Authorization": "token fake_token",
            "Accept": "application/vnd.github.v3.diff"
        })

    def test_check_ci_status(self):
        mock_pr = MagicMock()
        mock_commit = MagicMock()
        mock_status = MagicMock()
        mock_status.state = "success"
        mock_commit.get_combined_status.return_value = mock_status
        mock_pr.get_commits.return_value.reversed = [mock_commit]

        status = pr_reviewer.check_ci_status(mock_pr)
        self.assertEqual(status, "success")

    @patch("pr_reviewer.OpenAI")
    def test_review_code_approved(self, mock_openai):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices[0].message.content = json.dumps({
            "approved": True,
            "summary": "Looks good",
            "comments": "No issues found"
        })
        mock_client.chat.completions.create.return_value = mock_response
        mock_openai.return_value = mock_client

        result = pr_reviewer.review_code("fake diff")
        self.assertTrue(result["approved"])
        self.assertEqual(result["summary"], "Looks good")

    @patch("pr_reviewer.OpenAI")
    def test_review_code_rejected(self, mock_openai):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices[0].message.content = json.dumps({
            "approved": False,
            "summary": "Issues found",
            "comments": "Fix the bugs"
        })
        mock_client.chat.completions.create.return_value = mock_response
        mock_openai.return_value = mock_client

        result = pr_reviewer.review_code("fake diff")
        self.assertFalse(result["approved"])
        self.assertEqual(result["comments"], "Fix the bugs")

    def test_check_infrastructure_files(self):
        mock_file1 = MagicMock()
        mock_file1.filename = "src/main.py"
        mock_file2 = MagicMock()
        mock_file2.filename = "Dockerfile"

        self.assertTrue(pr_reviewer.check_infrastructure_files([mock_file1, mock_file2]))
        self.assertFalse(pr_reviewer.check_infrastructure_files([mock_file1]))

    @patch("pr_reviewer.check_ci_status")
    @patch("pr_reviewer.get_pr_diff")
    @patch("pr_reviewer.review_code")
    def test_process_pr_merge_conflict(self, mock_review, mock_diff, mock_ci):
        mock_pr = MagicMock()
        mock_pr.mergeable_state = "dirty"
        mock_repo = MagicMock()

        result = pr_reviewer.process_pr(mock_pr, mock_repo)

        self.assertFalse(result)
        mock_pr.create_issue_comment.assert_called_once_with("⚠️ Merge conflict detected. Please rebase with main.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")

    @patch("pr_reviewer.check_ci_status")
    @patch("pr_reviewer.get_pr_diff")
    @patch("pr_reviewer.review_code")
    def test_process_pr_large_scope(self, mock_review, mock_diff, mock_ci):
        mock_pr = MagicMock()
        mock_pr.mergeable_state = "clean"
        mock_pr.get_files.return_value = [MagicMock()] * 31
        mock_repo = MagicMock()

        result = pr_reviewer.process_pr(mock_pr, mock_repo)

        self.assertFalse(result)
        mock_pr.create_issue_comment.assert_called_once_with("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")

    @patch("pr_reviewer.check_ci_status")
    @patch("pr_reviewer.get_pr_diff")
    @patch("pr_reviewer.review_code")
    def test_process_pr_ci_failed(self, mock_review, mock_diff, mock_ci):
        mock_pr = MagicMock()
        mock_pr.mergeable_state = "clean"
        mock_pr.get_files.return_value = [MagicMock()]
        mock_ci.return_value = "failure"
        mock_repo = MagicMock()

        result = pr_reviewer.process_pr(mock_pr, mock_repo)

        self.assertFalse(result)
        mock_pr.create_issue_comment.assert_called_once_with("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
        mock_pr.add_to_labels.assert_called_once_with("needs-human-review")

    @patch("pr_reviewer.check_ci_status")
    @patch("pr_reviewer.get_pr_diff")
    @patch("pr_reviewer.review_code")
    def test_process_pr_approved(self, mock_review, mock_diff, mock_ci):
        mock_pr = MagicMock()
        mock_pr.mergeable_state = "clean"
        mock_pr.get_files.return_value = [MagicMock()]
        mock_ci.return_value = "success"

        mock_review.return_value = {
            "approved": True,
            "summary": "Summary"
        }
        mock_diff.return_value = "diff"

        mock_repo = MagicMock()
        mock_pr.head.repo.fork = False
        mock_pr.head.ref = "feature-branch"

        result = pr_reviewer.process_pr(mock_pr, mock_repo)

        self.assertTrue(result)
        mock_pr.create_issue_comment.assert_called_once_with("Summary\n\n✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.")
        mock_pr.merge.assert_called_once_with(merge_method="squash")
        mock_repo.get_git_ref.assert_called_once_with("heads/feature-branch")
        mock_repo.get_git_ref.return_value.delete.assert_called_once()

    @patch("pr_reviewer.check_ci_status")
    @patch("pr_reviewer.get_pr_diff")
    @patch("pr_reviewer.review_code")
    def test_process_pr_rejected(self, mock_review, mock_diff, mock_ci):
        mock_pr = MagicMock()
        mock_pr.mergeable_state = "clean"
        mock_pr.get_files.return_value = [MagicMock()]
        mock_ci.return_value = "success"

        mock_review.return_value = {
            "approved": False,
            "comments": "Fix things"
        }
        mock_diff.return_value = "diff"

        mock_repo = MagicMock()

        result = pr_reviewer.process_pr(mock_pr, mock_repo)

        self.assertFalse(result)
        mock_pr.create_issue_comment.assert_called_once_with("Fix things")
        mock_pr.add_to_labels.assert_called_once_with("changes-requested")

if __name__ == '__main__':
    unittest.main()
