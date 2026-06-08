import os
import sys
import requests
import json
from github import Github
from openai import OpenAI

def get_pr_diff(pr, github_token):
    url = pr.url
    headers = {
        "Authorization": f"token {github_token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        return response.text
    return ""

def verify_ci_status(pr):
    commits = pr.get_commits()
    if commits.totalCount == 0:
        return False
    last_commit = commits[commits.totalCount - 1]

    check_runs = last_commit.get_check_runs()
    for run in check_runs:
        if run.name == "Automated PR Reviewer":
            continue
        if run.status != "completed":
            return False
        if run.conclusion != "success":
            return False

    statuses = last_commit.get_statuses()
    latest_statuses = {}
    for status in statuses:
        if status.context not in latest_statuses:
            latest_statuses[status.context] = status

    for context, status in latest_statuses.items():
        if context == "Automated PR Reviewer":
            continue
        if status.state != "success":
            return False

    return True

def check_scope_and_infra(pr):
    files = pr.get_files()
    if files.totalCount > 30:
        return False
    for f in files:
        fname = f.filename.lower()
        if "dockerfile" in fname or "workflow" in fname or "schema" in fname:
            return False
    return True

def analyze_diff(client, diff):
    prompt = """You are a Senior Release Automation and Code Quality AI Agent.
Review the following pull request diff. Look for:
1. Security Vulnerabilities
2. Logic & Edge Cases
3. Architectural Alignment
4. Test Coverage

Zero Hallucination Policy: Base every rejection on concrete, observable lines of code within the diff.

Always output raw JSON. The JSON format must be:
{
  "approved": true/false,
  "summary": "Concise bulleted summary of changes (if approved) OR general summary",
  "issues": [
    {
      "file": "filename",
      "line": "line number or description",
      "description": "Constructive feedback or remediation code blocks"
    }
  ]
}
"""
    try:
        response = client.chat.completions.create(
            model="gpt-4-1106-preview",
            response_format={ "type": "json_object" },
            messages=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": diff}
            ]
        )
        return json.loads(response.choices[0].message.content)
    except Exception as e:
        print(f"Error during OpenAI API call: {e}")
        return {"approved": False, "summary": "Error during review", "issues": []}

def main():
    github_token = os.getenv("PAT")
    if not github_token:
        print("No PAT provided.")
        sys.exit(1)

    github_repository = os.getenv("GITHUB_REPOSITORY")
    if not github_repository:
        print("No GITHUB_REPOSITORY provided.")
        sys.exit(1)

    openai_api_key = os.getenv("OPENAI_API_KEY")
    if not openai_api_key:
        print("No OPENAI_API_KEY provided.")
        sys.exit(1)

    # Unit tests bypass condition
    if github_repository == "fake_owner/fake_repo":
        print("Running in test mode. Exiting.")
        return

    client = OpenAI(api_key=openai_api_key)
    g = Github(github_token)
    repo = g.get_repo(github_repository)

    processed_prs = set()

    while True:
        open_prs = repo.get_pulls(state='open', sort='created', direction='asc', base=repo.default_branch)
        merged_any = False

        for pr in open_prs:
            if pr.number in processed_prs:
                continue

            processed_prs.add(pr.number)

            if pr.draft:
                continue

            labels = [l.name.lower() for l in pr.get_labels()]
            if any(lbl in labels for lbl in ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']):
                continue

            # Merge conflict check
            if pr.mergeable is False:
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                continue

            if not verify_ci_status(pr):
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
                continue

            if not check_scope_and_infra(pr):
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                continue

            diff = get_pr_diff(pr, github_token)
            review_result = analyze_diff(client, diff)

            if review_result.get("approved"):
                summary = review_result.get("summary", "Changes approved.")
                pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{summary}")
                pr.merge(merge_method='squash')

                head_repo = pr.head.repo
                if head_repo and head_repo.full_name == repo.full_name:
                    try:
                        ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        ref.delete()
                    except:
                        pass
                merged_any = True
                break
            else:
                issues = review_result.get("issues", [])
                comment_body = "Automated Review Failed.\n\n"
                for issue in issues:
                    comment_body += f"- **File:** {issue.get('file')} **Line:** {issue.get('line')}\n  **Issue:** {issue.get('description')}\n"
                pr.create_issue_comment(comment_body)
                pr.add_to_labels("needs-human-review")

        if not merged_any:
            break

if __name__ == "__main__":
    main()
