import unittest
from unittest.mock import patch, MagicMock
import os
import json

# Ensure mock repo is set before importing our module
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
os.environ["PAT"] = "fake_pat"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.Github')
    def test_get_repo(self, mock_github):
        mock_g = MagicMock()
        mock_github.return_value = mock_g
        pr_reviewer.get_repo()
        mock_github.assert_called_with("fake_pat")
        mock_g.get_repo.assert_called_with("fake_owner/fake_repo")

    def test_check_scope_passes(self):
        pr = MagicMock()
        file_mock = MagicMock()
        file_mock.filename = "src/main.py"
        pr.get_files.return_value = [file_mock]
        self.assertTrue(pr_reviewer.check_scope(pr))

    def test_check_scope_fails_file_count(self):
        pr = MagicMock()
        pr.get_files.return_value = [MagicMock() for _ in range(31)]
        self.assertFalse(pr_reviewer.check_scope(pr))

    def test_check_scope_fails_infrastructure(self):
        pr = MagicMock()
        file_mock = MagicMock()
        file_mock.filename = "Dockerfile"
        pr.get_files.return_value = [file_mock]
        self.assertFalse(pr_reviewer.check_scope(pr))

    @patch('pr_reviewer.requests.get')
    def test_get_pr_diff(self, mock_get):
        pr = MagicMock()
        pr.url = "https://api.github.com/repos/fake/fake/pulls/1"
        mock_response = MagicMock()
        mock_response.text = "fake diff"
        mock_get.return_value = mock_response

        diff = pr_reviewer.get_pr_diff(pr)
        self.assertEqual(diff, "fake diff")
        mock_get.assert_called_once()
        args, kwargs = mock_get.call_args
        self.assertEqual(args[0], pr.url)
        self.assertEqual(kwargs['headers']['Accept'], "application/vnd.github.v3.diff")
        self.assertEqual(kwargs['headers']['Authorization'], "token fake_pat")

    @patch('pr_reviewer.OpenAI')
    def test_review_code(self, mock_openai_class):
        mock_client = MagicMock()
        mock_openai_class.return_value = mock_client
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = json.dumps({"passed": True, "feedback": "Looks good!"})
        mock_client.chat.completions.create.return_value = mock_response

        # Test
        passed, feedback = pr_reviewer.review_code("fake diff text")

        # Verify
        self.assertTrue(passed)
        self.assertEqual(feedback, "Looks good!")

if __name__ == '__main__':
    unittest.main()
