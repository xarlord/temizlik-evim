import unittest
from unittest.mock import patch, MagicMock
import os
import json

# Setup env variables before importing pr_reviewer
os.environ["GITHUB_REPOSITORY"] = "fake_owner/fake_repo"
os.environ["GITHUB_TOKEN"] = "fake_token"
os.environ["OPENAI_API_KEY"] = "fake_openai_key"

import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    @patch('pr_reviewer.get_repo')
    def test_lazy_load_repo(self, mock_get_repo):
        repo = pr_reviewer.get_repo()
        self.assertIsNotNone(repo)

    @patch('pr_reviewer.requests.get')
    def test_get_diff(self, mock_get):
        mock_response = MagicMock()
        mock_response.text = "diff content"
        mock_response.raise_for_status.return_value = None
        mock_get.return_value = mock_response

        pr_mock = MagicMock()
        pr_mock.url = "http://fake_url"

        diff = pr_reviewer.get_diff(pr_mock)
        self.assertEqual(diff, "diff content")

    @patch('pr_reviewer.OpenAI')
    def test_review_code_with_openai_passed(self, mock_openai_class):
        mock_client = MagicMock()
        mock_openai_class.return_value = mock_client

        mock_response = MagicMock()
        mock_message = MagicMock()
        mock_message.content = '{"passed": true, "summary": "Looks good."}'
        mock_response.choices = [MagicMock(message=mock_message)]
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.review_code_with_openai("fake diff")
        self.assertTrue(result["passed"])
        self.assertEqual(result["summary"], "Looks good.")

    @patch('pr_reviewer.OpenAI')
    def test_review_code_with_openai_failed(self, mock_openai_class):
        mock_client = MagicMock()
        mock_openai_class.return_value = mock_client

        mock_response = MagicMock()
        mock_message = MagicMock()
        mock_message.content = '{"passed": false, "summary": "Security vulnerability detected."}'
        mock_response.choices = [MagicMock(message=mock_message)]
        mock_client.chat.completions.create.return_value = mock_response

        result = pr_reviewer.review_code_with_openai("fake diff")
        self.assertFalse(result["passed"])
        self.assertEqual(result["summary"], "Security vulnerability detected.")

    def test_check_large_scope(self):
        pr_mock = MagicMock()
        files_mock = MagicMock()
        files_mock.totalCount = 31
        pr_mock.get_files.return_value = files_mock

        self.assertTrue(pr_reviewer.check_large_scope(pr_mock))

        files_mock.totalCount = 10
        file_mock = MagicMock()
        file_mock.filename = "Dockerfile"
        files_mock.__iter__.return_value = [file_mock]

        self.assertTrue(pr_reviewer.check_large_scope(pr_mock))

        file_mock.filename = "normal_file.py"
        self.assertFalse(pr_reviewer.check_large_scope(pr_mock))

if __name__ == '__main__':
    unittest.main()
