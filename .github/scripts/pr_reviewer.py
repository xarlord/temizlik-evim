import os
import re
import sys
import json
import time
import requests
from github import Github, GithubException

# Constants
IGNORE_LABELS = {'wip', 'hold', 'do-not-merge'}
LARGE_SCOPE_FILES = 30
INFRA_PATTERNS = [r'Dockerfile.*', r'\.github/workflows/.*', r'.*schema.*', r'docker-compose.*']

def is_infra_file(filename):
    for pattern in INFRA_PATTERNS:
        if re.match(pattern, filename, re.IGNORECASE):
            return True
    return False

def check_ci_status(commit):
    statuses = commit.get_statuses()
    check_runs = commit.get_check_runs()

    # Check statuses
    for status in statuses:
        if status.state in ['pending', 'failure', 'error']:
            return False, f"❌ Merge blocked: CI/CD pipeline must pass completely before automated review."

    # Check check_runs
    for run in check_runs:
        if run.status != 'completed':
            return False, f"❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
        if run.conclusion in ['failure', 'cancelled', 'timed_out', 'action_required', 'stale', 'skipped']:
            return False, f"❌ Merge blocked: CI/CD pipeline must pass completely before automated review."

    return True, "Success"

def perform_openai_review(diff, openai_key):
    headers = {
        "Authorization": f"Bearer {openai_key}",
        "Content-Type": "application/json"
    }

    prompt = f"""You are a Senior Release Automation and Code Quality AI Agent.
Review the following code diff based on these criteria:
1. Security Vulnerabilities (hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies).
2. Logic & Edge Cases (unhandled exceptions, leaks, infinite loops, race conditions).
3. Architectural Alignment (conventions, over-engineered solutions, unnecessary dependencies).
4. Test Coverage (ensure appropriate tests are present in the diff).

Do not hallucinate. Base rejection on concrete, observable lines of code within the diff.
Respond in JSON format with the following keys:
- "passed": boolean
- "summary": string (a concise, bulleted summary of the changes if passed)
- "feedback": string (structural markdown comment detailing exact files and lines if failed)

Diff:
{diff}
"""

    data = {
        "model": "gpt-4o",
        "messages": [
            {"role": "system", "content": "You are a code review assistant that outputs valid JSON."},
            {"role": "user", "content": prompt}
        ],
        "response_format": { "type": "json_object" }
    }

    response = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=data)
    if response.status_code == 200:
        result_content = response.json()['choices'][0]['message']['content']
        return json.loads(result_content)
    else:
        raise Exception(f"OpenAI API error: {response.text}")

def has_comment(pr, body_substr):
    for comment in pr.get_issue_comments():
        if body_substr in comment.body:
            return True
    return False

def process_pr(repo, pr_number, github_token, openai_api_key):
    pr = repo.get_pull(pr_number)
    print(f"Processing PR #{pr.number}: {pr.title}")

    if pr.draft:
        print("PR is a draft. Skipping.")
        return False

    labels = {label.name.lower() for label in pr.get_labels()}
    if labels.intersection(IGNORE_LABELS):
        print(f"PR has ignore labels ({labels}). Skipping.")
        return False

    retries = 3
    while pr.mergeable is None and retries > 0:
        time.sleep(2)
        pr = repo.get_pull(pr_number)
        retries -= 1

    if pr.mergeable is False:
        print("Merge conflict detected.")
        msg = "⚠️ Merge conflict detected. Please rebase with main."
        if not has_comment(pr, msg):
            pr.create_issue_comment(msg)
        return False

    files = list(pr.get_files())
    is_large_scope = len(files) > LARGE_SCOPE_FILES
    has_infra_changes = any(is_infra_file(f.filename) for f in files)

    if is_large_scope or has_infra_changes:
        print("Large scope or infra change detected.")
        msg = "🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off."
        if not has_comment(pr, msg):
            pr.create_issue_comment(msg)
            try:
                pr.add_to_labels("needs-human-review")
            except GithubException:
                pass
        return False

    commit = repo.get_commit(pr.head.sha)
    ci_pass, ci_msg = check_ci_status(commit)
    if not ci_pass:
        print(f"CI Check failed: {ci_msg}")
        if not has_comment(pr, ci_msg):
            pr.create_issue_comment(ci_msg)
        return False

    headers = {"Authorization": f"token {github_token}", "Accept": "application/vnd.github.v3.diff"}
    diff_response = requests.get(pr.url, headers=headers)
    diff = diff_response.text

    if not diff.strip():
        print("Empty diff.")
        return False

    print("Sending diff to OpenAI...")
    try:
        review_result = perform_openai_review(diff, openai_api_key)
    except Exception as e:
        print(f"Error calling OpenAI: {e}")
        return False

    if review_result.get("passed"):
        summary = review_result.get("summary", "✅ Autonomous Review Passed.")
        msg = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary\n{summary}"
        pr.create_review(body=msg, event="APPROVE")
        try:
            pr.merge(merge_method="squash")
            print(f"Merged PR #{pr.number}")
            ref = repo.get_git_ref(f"heads/{pr.head.ref}")
            ref.delete()
            print(f"Deleted branch {pr.head.ref}")
            return True
        except GithubException as e:
            print(f"Error merging PR: {e}")
            return False
    else:
        feedback = review_result.get("feedback", "Automated review failed.")
        if not has_comment(pr, feedback):
            pr.create_issue_comment(feedback)
        try:
            pr.add_to_labels("changes-requested")
            pr.add_to_labels("needs-human-review")
        except GithubException:
            pass
        return False

def main():
    github_token = os.environ.get("GITHUB_TOKEN")
    openai_api_key = os.environ.get("OPENAI_API_KEY")
    repo_name = os.environ.get("GITHUB_REPOSITORY")

    if not github_token or not openai_api_key or not repo_name:
        print("Missing required environment variables.")
        sys.exit(1)

    g = Github(github_token)
    repo = g.get_repo(repo_name)

    pulls = repo.get_pulls(state='open', base=repo.default_branch, sort='created', direction='asc')
    pr_numbers = [pr.number for pr in pulls]

    for pr_number in pr_numbers:
        merged = process_pr(repo, pr_number, github_token, openai_api_key)
        if merged:
            print(f"PR #{pr_number} merged. Checking next PR with updated base.")

if __name__ == "__main__":
    main()
