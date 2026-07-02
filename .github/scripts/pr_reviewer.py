import os
import sys
import json
import time
import requests
from github import Github, GithubException
from openai import OpenAI

# Global flag to track if we're in a test environment
IS_TEST_ENV = os.environ.get('GITHUB_REPOSITORY') == 'fake_owner/fake_repo'

# Lazy load GitHub repository object
_repo = None
def get_repo():
    global _repo
    if _repo is not None:
        return _repo

    if IS_TEST_ENV:
        return None

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Error: GITHUB_TOKEN environment variable not set.")
        sys.exit(1)

    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not repo_name:
        print("Error: GITHUB_REPOSITORY environment variable not set.")
        sys.exit(1)

    g = Github(token)
    _repo = g.get_repo(repo_name)
    return _repo

def has_blocking_comment(pr, block_text):
    for comment in pr.get_issue_comments():
        if block_text in comment.body:
            return True
    return False

def evaluate_ci_status(pr):
    last_commit = pr.get_commits().reversed[0]

    # Get combined status (legacy)
    combined_status = last_commit.get_combined_status()
    legacy_states = [status.state for status in combined_status.statuses if status.context != 'Automated PR Reviewer']

    # Get check runs (modern Actions)
    check_runs = last_commit.get_check_runs()
    run_states = [run.conclusion for run in check_runs if run.name != 'Automated PR Reviewer' and run.name != 'review']
    run_statuses = [run.status for run in check_runs if run.name != 'Automated PR Reviewer' and run.name != 'review']

    if not legacy_states and not run_states and not run_statuses:
         # No CI checks at all
         return 'success'

    # Check for failures or skipped
    if 'error' in legacy_states or 'failure' in legacy_states or 'failure' in run_states or 'skipped' in run_states or 'cancelled' in run_states:
        return 'failed'

    # Check for pending
    if 'pending' in legacy_states or 'in_progress' in run_statuses or 'queued' in run_statuses:
        return 'pending'

    return 'success'

def check_scope_limit(pr):
    files = pr.get_files()
    if files.totalCount > 30:
        return True

    for file in files:
        filename = file.filename.lower()
        if 'dockerfile' in filename or '.github/workflows' in filename or 'schema' in filename:
            return True

    return False

def fetch_open_prs(repo):
    """
    Fetch open PRs targeting the main branch chronologically (oldest first).
    Ignores drafts and PRs labeled 'wip', 'hold', 'do-not-merge', 'changes-requested', or 'needs-human-review'.
    """
    # Exclude drafts and specific labels
    ignore_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

    # Get all open pull requests against main/default branch
    prs = repo.get_pulls(state='open', sort='created', direction='asc', base=repo.default_branch)

    valid_prs = []
    for pr in prs:
        if pr.draft:
            continue

        labels = {label.name.lower() for label in pr.get_labels()}
        if ignore_labels.intersection(labels):
            continue

        valid_prs.append(pr)

    return valid_prs

def get_pr_diff(pr):
    url = pr.url
    headers = {
        'Authorization': f'token {os.environ.get("GITHUB_TOKEN")}',
        'Accept': 'application/vnd.github.v3.diff'
    }
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    return response.text

def analyze_code_with_openai(diff):
    client = OpenAI(api_key=os.environ.get('OPENAI_API_KEY'))

    system_prompt = """
    You are a Senior Release Automation and Code Quality AI Agent.
    Review the provided code diff for:
    1. Security Vulnerabilities: hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies.
    2. Logic & Edge Cases: unhandled exceptions, resource/memory leaks, infinite loops, race conditions.
    3. Architectural Alignment: matches conventions, no over-engineered solutions or unnecessary dependencies.
    4. Test Coverage: verify new features or bug fixes have tests within the diff.

    Zero Hallucination Policy: Do not invent issues. Base everything on concrete lines of code in the diff.

    Always output raw JSON.
    The output must match this JSON schema:
    {
      "passed": boolean,
      "summary": "Concise bulleted summary of the changes",
      "issues": [
        {
          "file": "filename",
          "line": "line number or range",
          "description": "description of the issue",
          "suggestion": "constructive feedback or remediation code block"
        }
      ]
    }
    """

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Review this PR diff:\n\n{diff}"}
        ]
    )

    return json.loads(response.choices[0].message.content)

def process_prs():
    repo = get_repo()

    while True:
        valid_prs = fetch_open_prs(repo)
        if not valid_prs:
            break

        merged_any = False

        for pr in valid_prs:
            # 1. Scope limits
            if check_scope_limit(pr):
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels('needs-human-review')
                continue

            # 2. CI Verification
            ci_status = evaluate_ci_status(pr)
            if ci_status == 'pending':
                block_msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_blocking_comment(pr, block_msg):
                    pr.create_issue_comment(block_msg)
                continue
            elif ci_status == 'failed':
                block_msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_blocking_comment(pr, block_msg):
                    pr.create_issue_comment(block_msg)
                pr.add_to_labels('needs-human-review')
                continue

            # Merge conflicts
            if pr.mergeable_state == 'dirty':
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels('needs-human-review')
                continue

            # 3. Code Review
            try:
                diff = get_pr_diff(pr)
                review_result = analyze_code_with_openai(diff)
            except Exception as e:
                print(f"Error reviewing PR {pr.number}: {e}")
                continue

            if review_result.get('passed', False):
                # Approve and Merge
                summary = review_result.get('summary', 'No summary provided.')
                approval_msg = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes\n{summary}"
                pr.create_issue_comment(approval_msg)

                try:
                    pr.merge(merge_method='squash')
                    merged_any = True

                    # Try to delete branch
                    try:
                        if pr.head.repo.full_name == repo.full_name:
                            ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                            ref.delete()
                    except Exception as branch_e:
                        print(f"Failed to delete branch for PR {pr.number}: {branch_e}")

                    break # Break out of valid_prs loop to re-fetch queue from scratch

                except Exception as merge_e:
                    print(f"Failed to merge PR {pr.number}: {merge_e}")
                    # Let it continue loop, it failed to merge
            else:
                # Reject
                issues = review_result.get('issues', [])
                rejection_msg = "❌ Automated Review Failed. Please address the following issues:\n\n"
                for issue in issues:
                    rejection_msg += f"- **{issue.get('file')} (Line {issue.get('line')})**: {issue.get('description')}\n"
                    rejection_msg += f"  - *Suggestion*: {issue.get('suggestion')}\n\n"

                pr.create_issue_comment(rejection_msg)
                pr.add_to_labels('changes-requested')

        if not merged_any:
            break

if __name__ == "__main__":
    if not IS_TEST_ENV:
        process_prs()
