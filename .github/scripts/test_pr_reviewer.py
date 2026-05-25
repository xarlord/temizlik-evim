import unittest
import os
import sys

# Adjust the path to import pr_reviewer
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
import pr_reviewer

class TestPRReviewer(unittest.TestCase):

    def test_is_infra_file(self):
        self.assertTrue(pr_reviewer.is_infra_file('Dockerfile'))
        self.assertTrue(pr_reviewer.is_infra_file('Dockerfile.prod'))
        self.assertTrue(pr_reviewer.is_infra_file('.github/workflows/deploy.yml'))
        self.assertTrue(pr_reviewer.is_infra_file('db/schema.rb'))
        self.assertTrue(pr_reviewer.is_infra_file('docker-compose.yml'))

        self.assertFalse(pr_reviewer.is_infra_file('src/app.py'))
        self.assertFalse(pr_reviewer.is_infra_file('README.md'))

    def test_has_comment(self):
        class MockComment:
            def __init__(self, body):
                self.body = body

        class MockPR:
            def get_issue_comments(self):
                return [MockComment("This is a test comment"), MockComment("Another test")]

        pr = MockPR()
        self.assertTrue(pr_reviewer.has_comment(pr, "test comment"))
        self.assertTrue(pr_reviewer.has_comment(pr, "Another test"))
        self.assertFalse(pr_reviewer.has_comment(pr, "missing comment"))

if __name__ == '__main__':
    unittest.main()
