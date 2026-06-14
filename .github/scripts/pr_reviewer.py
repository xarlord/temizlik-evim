import os
import requests
import json
import time
from github import Github
from openai import OpenAI

# Global Constants
OPENAI_MODEL = "gpt-4-1106-preview"
IGNORE_LABELS = {"wip", "hold", "do-not-merge", "changes-requested", "needs-human-review"}
INFRA_SUBSTRINGS = {"Dockerfile", ".github/workflows", "schema"}
MAX_FILES = 30

def get_github_repo():
    token = os.environ.get("PAT")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("Missing PAT or GITHUB_REPOSITORY environment variable")
    g = Github(token)
    return g.get_repo(repo_name)

def fetch_pr_diff(pr_url, token):
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr_url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code_with_openai(diff):
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    prompt = """You are a Senior Release Automation and Code Quality AI Agent with a Zero Hallucination Policy.
Review the following code diff based strictly on these criteria:
1. Security Vulnerabilities: hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, insecure dependencies.
2. Logic & Edge Cases: unhandled exceptions, resource/memory leaks, infinite loops, race conditions.
3. Architectural Alignment: established conventions, no over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: ensure appropriate unit/integration tests accompany new features or bug fixes.

Do not invent linting rules or security vulnerabilities. Base every rejection on concrete, observable lines of code within the diff.
Always output raw JSON. Your JSON must follow this exact format:
{
    "passed": true|false,
    "summary": "- point 1\\n- point 2",
    "issues": "If passed is false, structural markdown comment detailing exact files and lines where issues were found, with clear feedback or remediation code blocks. If passed is true, this can be empty."
}
"""
    response = client.chat.completions.create(
        model=OPENAI_MODEL,
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Here is the code diff:\n\n{diff}"}
        ]
    )
    return json.loads(response.choices[0].message.content)

def main():
    while True:
        repo = get_github_repo()
        token = os.environ.get("PAT")
        prs = list(repo.get_pulls(state='open', base='main', sort='created', direction='asc'))

        merged_a_pr = False
        for pr in prs:
            if pr.draft:
                continue

            labels = {label.name.lower() for label in pr.get_labels()}
            if IGNORE_LABELS.intersection(labels):
                continue

            if pr.mergeable is None:
                # Force Github to calculate mergeability
                try:
                    pr.update()
                    time.sleep(2)
                    pr = repo.get_pull(pr.number)
                except Exception:
                    pass

            if pr.mergeable is False or pr.mergeable_state == 'dirty':
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                pr.add_to_labels("needs-human-review")
                continue

            # Check CI status
            head_commit = repo.get_commit(pr.head.sha)
            check_runs = head_commit.get_check_runs()
            ci_failed = False
            for check in check_runs:
                if check.name == "Automated PR Reviewer" or check.name == "review-prs":
                    continue
                if check.status != "completed":
                    ci_failed = True
                    break
                if check.conclusion in ["failure", "cancelled", "timed_out", "action_required", "skipped", "stale"]:
                    ci_failed = True
                    break

            if not ci_failed:
                statuses = head_commit.get_statuses()
                for status in statuses:
                    if "Automated PR Reviewer" in status.context:
                        continue
                    if status.state in ["pending", "error", "failure"]:
                        ci_failed = True
                        break

            if ci_failed:
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels("needs-human-review")
                continue

            # Check files changed
            files = list(pr.get_files())
            if len(files) > 30:
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                continue

            infra_change = False
            for f in files:
                for substr in INFRA_SUBSTRINGS:
                    if substr in f.filename:
                        infra_change = True
                        break
                if infra_change:
                    break

            if infra_change:
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                continue

            # Fetch Diff
            try:
                diff = fetch_pr_diff(pr.url, token)
            except Exception as e:
                print(f"Failed to fetch diff for PR {pr.number}: {e}")
                continue

            # Review with OpenAI
            try:
                review_result = review_code_with_openai(diff)
            except Exception as e:
                print(f"Error reviewing PR #{pr.number}: {e}")
                continue

            if review_result.get("passed"):
                summary = review_result.get("summary", "No summary provided.")
                comment_body = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of changes:\n{summary}"
                pr.create_issue_comment(comment_body)

                # Merge
                pr.merge(merge_method="squash")

                # Delete branch if on same repo
                try:
                    if pr.head.repo and pr.base.repo and pr.head.repo.full_name == pr.base.repo.full_name:
                        ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        ref.delete()
                except Exception as e:
                    print(f"Failed to delete branch for PR {pr.number}: {e}")

                merged_a_pr = True
                break # Break out to sequentially re-evaluate
            else:
                issues = review_result.get("issues", "Issues found during review.")
                pr.create_issue_comment(issues)
                pr.add_to_labels("needs-human-review")

        if not merged_a_pr:
            break

if __name__ == "__main__":
    main()
