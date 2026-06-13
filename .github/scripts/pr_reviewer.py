import os
import sys
import json
import requests
from github import Github
from openai import OpenAI

GITHUB_TOKEN = os.getenv('PAT')
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')
GITHUB_REPOSITORY = os.getenv('GITHUB_REPOSITORY')

if not all([GITHUB_TOKEN, OPENAI_API_KEY, GITHUB_REPOSITORY]):
    print("Missing necessary environment variables (PAT, OPENAI_API_KEY, GITHUB_REPOSITORY).")
    sys.exit(1)

gh = Github(GITHUB_TOKEN)

# Lazy load repo to avoid API calls during module import for testing
def get_repo():
    return gh.get_repo(GITHUB_REPOSITORY)

client = OpenAI(api_key=OPENAI_API_KEY)

SKIP_LABELS = ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']
INFRA_KEYWORDS = ['Dockerfile', '.github/workflows/', 'schema', 'migrations/']

def has_skip_label(pr):
    pr_labels = [label.name.lower() for label in pr.get_labels()]
    for sl in SKIP_LABELS:
        if sl in pr_labels:
            return True
    return False

def check_ci_status(pr):
    commits = pr.get_commits()
    if commits.totalCount == 0:
        return False, "No commits found."
    last_commit = commits[commits.totalCount - 1]

    check_runs = last_commit.get_check_runs()
    statuses = last_commit.get_statuses()

    for run in check_runs:
        if run.name == 'Automated PR Reviewer':
            continue
        if run.status != 'completed':
            return False, f"Check run {run.name} is pending."
        if run.conclusion not in ['success', 'neutral']:
            return False, f"Check run {run.name} failed or skipped."

    for status in statuses:
        if status.context == 'Automated PR Reviewer':
            continue
        if status.state == 'pending':
            return False, f"Status {status.context} is pending."
        if status.state != 'success':
            return False, f"Status {status.context} failed."

    return True, "CI passed."

def get_pr_diff(pr):
    url = pr.url
    headers = {
        'Authorization': f'token {GITHUB_TOKEN}',
        'Accept': 'application/vnd.github.v3.diff'
    }
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        return response.text
    return None

def check_scope(pr):
    files = pr.get_files()
    if files.totalCount > 30:
        return False, "🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off."

    for f in files:
        for keyword in INFRA_KEYWORDS:
            if keyword in f.filename:
                return False, "🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off."

    return True, "Scope is acceptable."

def analyze_diff(diff):
    system_prompt = '''You are a Senior Release Automation and Code Quality AI Agent.
Analyze the following code diff. Look for:
1. Security Vulnerabilities
2. Logic & Edge Cases
3. Architectural Alignment
4. Test Coverage

Always output raw JSON. Do not include markdown formatting like ```json.
The JSON must have this structure:
{
  "approved": boolean,
  "issues": [
    {"file": "filename", "line": "line or lines", "description": "issue description", "suggestion": "suggested code"}
  ],
  "summary": "Concise bulleted summary of the changes"
}
If there are any critical issues, set "approved" to false. Otherwise true.
'''
    try:
        response = client.chat.completions.create(
            model="gpt-4-1106-preview",
            response_format={ "type": "json_object" },
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": diff}
            ]
        )
        content = response.choices[0].message.content
        return json.loads(content)
    except Exception as e:
        return {"approved": False, "issues": [{"description": f"Failed to parse AI response or API error: {str(e)}"}], "summary": "Error in automated review."}

def process_prs():
    repo = get_repo()
    while True:
        pulls = repo.get_pulls(state='open', base='main', sort='created', direction='asc')
        open_prs = [p for p in pulls if not p.draft and not has_skip_label(p)]

        if not open_prs:
            print("No more PRs to process.")
            break

        merged_a_pr = False

        for pr in open_prs:
            print(f"Processing PR #{pr.number}: {pr.title}")

            if pr.mergeable_state == 'dirty' or pr.mergeable is False:
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                continue

            ci_ok, ci_msg = check_ci_status(pr)
            if not ci_ok:
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
                continue

            scope_ok, scope_msg = check_scope(pr)
            if not scope_ok:
                pr.create_issue_comment(scope_msg)
                pr.add_to_labels("needs-human-review")
                continue

            diff = get_pr_diff(pr)
            if not diff:
                pr.create_issue_comment("Failed to fetch PR diff securely.")
                pr.add_to_labels("needs-human-review")
                continue

            review = analyze_diff(diff)

            if review.get("approved"):
                summary = review.get("summary", "No summary provided.")
                comment_body = f"{summary}\n\n✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge."
                pr.create_issue_comment(comment_body)

                pr.merge(merge_method='squash')

                head_repo = pr.head.repo
                if head_repo and head_repo.full_name == get_repo().full_name:
                    try:
                        ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        ref.delete()
                    except Exception as e:
                        print(f"Could not delete branch {pr.head.ref}: {e}")

                print(f"Merged PR #{pr.number}. Restarting PR evaluation loop.")
                merged_a_pr = True
                break
            else:
                issues = review.get("issues", [])
                comment_body = "Automated Review Failed. Please address the following issues:\n\n"
                for issue in issues:
                    file = issue.get("file", "unknown")
                    line = issue.get("line", "unknown")
                    desc = issue.get("description", "")
                    sugg = issue.get("suggestion", "")

                    comment_body += f"**File:** `{file}` (Line: {line})\n"
                    comment_body += f"**Issue:** {desc}\n"
                    if sugg:
                        comment_body += f"**Suggestion:**\n```\n{sugg}\n```\n"
                    comment_body += "\n"

                pr.create_issue_comment(comment_body)
                pr.add_to_labels("needs-human-review")

        if not merged_a_pr:
            break

if __name__ == '__main__':
    process_prs()
