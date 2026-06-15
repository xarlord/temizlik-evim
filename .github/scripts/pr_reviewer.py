import os
import sys
import json
import time
import requests
from github import Github
from openai import OpenAI

# Exclude specific workflow/check-run names that shouldn't block PRs
EXCLUDED_CHECK_RUNS = ["Automated PR Reviewer"]

# Define ignore labels
IGNORE_LABELS = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

# Core infrastructure files/directories
INFRA_FILES = ['Dockerfile', '.github/', 'docker-compose', 'kubernetes/', 'schema.sql', 'migrations/']


def get_github_repo():
    """Lazy load the GitHub repository object."""
    token = os.environ.get("GITHUB_TOKEN")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPOSITORY must be set.")
    g = Github(token)
    return g.get_repo(repo_name)


def get_pr_diff(pr):
    """Securely fetch PR diff using authenticating request."""
    token = os.environ.get("GITHUB_TOKEN")
    url = pr.url
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    return response.text


def is_infrastructure_change(filename):
    for infra in INFRA_FILES:
        if infra in filename:
            return True
    return False


def review_pr_with_openai(diff):
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    prompt = f"""
You are a Senior Release Automation and Code Quality AI Agent.
Analyze the following code diff against strict quality criteria:
1. Security Vulnerabilities: Hardcoded secrets, injection vectors, etc.
2. Logic & Edge Cases: Unhandled exceptions, memory leaks, race conditions.
3. Architectural Alignment: Over-engineered solutions or bad patterns.
4. Test Coverage: Lack of tests for new features.

Always output raw JSON with the following structure:
{{
  "pass": true/false,
  "summary": "Concise bulleted summary of changes.",
  "issues": [
    {{"file": "filename", "line": "line or range", "comment": "Issue description"}}
  ]
}}

Zero Hallucination Policy: Base every rejection on concrete lines of code.
Diff:
{diff}
"""
    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": "Always output raw JSON."},
            {"role": "user", "content": prompt}
        ]
    )
    return json.loads(response.choices[0].message.content)


def check_ci_status(repo, pr):
    # Fetch latest commit
    commit = repo.get_commit(pr.head.sha)

    # Check runs
    check_runs = commit.get_check_runs()
    for run in check_runs:
        if run.name in EXCLUDED_CHECK_RUNS:
            continue
        if run.status in ["in_progress", "queued"]:
            return False, "Pending"
        if run.conclusion in ["failure", "cancelled", "timed_out", "action_required", "stale"]:
            return False, "Failed"
        if run.conclusion == "skipped":
            return False, "Skipped"

    # Commit statuses
    statuses = commit.get_statuses()
    for status in statuses:
        if status.context in EXCLUDED_CHECK_RUNS:
            continue
        if status.state == "pending":
            return False, "Pending"
        if status.state in ["error", "failure"]:
            return False, "Failed"

    return True, "Success"


def process_prs():
    repo = get_github_repo()
    processed_prs = set()

    while True:
        # Fetch open PRs targeting main/default branch
        prs = repo.get_pulls(state='open', base=repo.default_branch, sort='created', direction='asc')
        pr_list = list(prs)

        merged_any = False

        for pr in pr_list:
            if pr.number in processed_prs:
                continue

            processed_prs.add(pr.number)

            # 1. Triage
            if pr.draft:
                continue

            labels = {label.name for label in pr.get_labels()}
            if labels.intersection(IGNORE_LABELS):
                continue

            # 2. Scope Limit Check
            files = list(pr.get_files())
            if len(files) > 30 or any(is_infrastructure_change(f.filename) for f in files):
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                continue

            # 3. Merge Conflict Check
            # Sometimes GitHub hasn't calculated mergeability yet
            if pr.mergeable is None:
                # wait a little bit and refetch
                time.sleep(2)
                pr.update()

            if pr.mergeable is False:
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                continue

            # 4. CI Status Verification
            ci_passed, ci_state = check_ci_status(repo, pr)
            if not ci_passed:
                pr.create_issue_comment(f"❌ Merge blocked: CI/CD pipeline must pass completely before automated review. (Status: {ci_state})")
                continue

            # 5. Automated Review
            diff = get_pr_diff(pr)
            try:
                review_result = review_pr_with_openai(diff)
            except Exception as e:
                print(f"Error calling OpenAI API: {e}")
                continue

            if review_result.get("pass"):
                summary = review_result.get("summary", "No summary provided.")
                pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary of changes:\n{summary}")

                # Merge PR
                try:
                    pr.merge(merge_method='squash')
                    merged_any = True

                    # Delete branch if on same repo
                    if pr.head.repo.full_name == repo.full_name:
                        try:
                            ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                            ref.delete()
                        except Exception as e:
                            print(f"Branch might already be deleted or failed to delete: {e}")

                    break # Break out to refetch queue from scratch
                except Exception as e:
                    print(f"Error merging PR: {e}")
            else:
                # Fails review
                issues = review_result.get("issues", [])
                comment_body = "❌ Automated Code Review Failed.\n\n"
                for issue in issues:
                    comment_body += f"- **{issue.get('file', 'Unknown')}** (Line {issue.get('line', 'Unknown')}): {issue.get('comment', 'Unknown')}\n"

                pr.create_issue_comment(comment_body)
                pr.add_to_labels("changes-requested")

        # If we went through all PRs and didn't merge any, we are done
        if not merged_any:
            break


if __name__ == "__main__":
    process_prs()
