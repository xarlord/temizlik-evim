import os
import json
import requests
from github import Github
from openai import OpenAI

# Lazy load GitHub repository
def get_repo():
    token = os.environ.get("GITHUB_TOKEN")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPOSITORY must be set.")
    g = Github(token)
    return g.get_repo(repo_name)

def get_diff(pr):
    token = os.environ.get("GITHUB_TOKEN")
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code_with_openai(diff):
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    prompt = f"""
You are an autonomous code reviewer agent. Follow the Zero Hallucination Policy: do not invent issues, base feedback solely on the provided diff.
Analyze the following diff against these criteria:
1. Security Vulnerabilities
2. Logic & Edge Cases
3. Architectural Alignment
4. Test Coverage

Output must be in JSON format with two keys:
- "passed": boolean (true if it passes all criteria, false otherwise)
- "summary": string (a concise summary of changes if passed, or detailed issues/remediation if failed)
Always output raw JSON.

Diff:
{diff}
"""
    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": "Always output raw JSON."},
            {"role": "user", "content": prompt}
        ],
        temperature=0.0
    )
    result = response.choices[0].message.content
    try:
        return json.loads(result)
    except json.JSONDecodeError:
        return {"passed": False, "summary": "Failed to parse OpenAI response as JSON."}

def has_bot_commented(pr, match_text):
    for comment in pr.get_issue_comments():
        if match_text in comment.body:
            return True
    return False

def check_large_scope(pr):
    files = pr.get_files()
    if files.totalCount > 30:
        return True

    for f in files:
        if "Dockerfile" in f.filename or ".github/workflows/" in f.filename or "schema" in f.filename.lower():
            return True
    return False

def main():
    repo = get_repo()

    while True:
        # Fetch PRs sequentially
        prs = repo.get_pulls(state='open', sort='created', direction='asc')
        processed_any = False

        for pr in prs:
            if pr.base.ref not in ['main', 'master']:
                continue

            if pr.draft:
                continue

            labels = [l.name.lower() for l in pr.labels]
            if any(l in labels for l in ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']):
                continue

            # Step 1: Merge conflicts
            if pr.mergeable is False:
                msg = "⚠️ Merge conflict detected. Please rebase with main."
                if not has_bot_commented(pr, "Merge conflict detected"):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("needs-human-review")
                continue

            # Step 2: Scope Limit
            if check_large_scope(pr):
                msg = "🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off."
                if not has_bot_commented(pr, "Large scope / infrastructure change detected"):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("needs-human-review")
                continue

            # Step 3: CI Status
            last_commit = pr.get_commits().reversed[0]

            # Legacy statuses
            status = last_commit.get_combined_status()
            relevant_statuses = [s for s in status.statuses if "Automated PR Reviewer" not in s.context]

            # Modern check runs
            try:
                check_runs = list(last_commit.get_check_runs())
                relevant_checks = [c for c in check_runs if c.name != "Automated PR Reviewer"]
            except Exception:
                relevant_checks = []

            ci_failed = (
                any(s.state in ['failure', 'error'] for s in relevant_statuses) or
                any(c.conclusion in ['failure', 'timed_out', 'action_required'] for c in relevant_checks if c.status == 'completed')
            )
            ci_pending = (
                any(s.state == 'pending' for s in relevant_statuses) or
                any(c.status in ['queued', 'in_progress'] for c in relevant_checks)
            )
            ci_skipped = any(c.conclusion == 'skipped' for c in relevant_checks if c.status == 'completed')

            if ci_failed or ci_pending or ci_skipped:
                msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_bot_commented(pr, "Merge blocked: CI/CD pipeline must pass completely"):
                    pr.create_issue_comment(msg)
                    if ci_failed:
                        pr.add_to_labels("needs-human-review")
                continue

            # Check explicit success
            is_success = True
            if len(relevant_statuses) > 0 and not all(s.state == 'success' for s in relevant_statuses):
                is_success = False
            if len(relevant_checks) > 0 and not all(c.conclusion == 'success' for c in relevant_checks if c.status == 'completed'):
                is_success = False

            if not is_success and (len(relevant_statuses) > 0 or len(relevant_checks) > 0):
                continue

            # Step 4: Code Review
            diff = get_diff(pr)
            review = review_code_with_openai(diff)

            if review.get("passed"):
                msg = "✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge."
                if not has_bot_commented(pr, "Autonomous Review Passed"):
                    pr.create_issue_comment(f"{msg}\n\nSummary:\n{review.get('summary', '')}")

                # Merge PR
                try:
                    pr.merge(merge_method='squash')

                    # Delete branch post-merge with try/except
                    if pr.head.repo.full_name == repo.full_name:
                        try:
                            ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                            ref.delete()
                        except Exception as delete_err:
                            print(f"Failed to delete branch: {delete_err}")

                    processed_any = True
                    break # Re-fetch queue to maintain sequential dependency resolution
                except Exception as e:
                    print(f"Failed to merge PR: {e}")
                    if not has_bot_commented(pr, "Automated merge failed"):
                        pr.create_issue_comment(f"⚠️ Automated merge failed: {e}")
                        pr.add_to_labels("needs-human-review")
                    continue
            else:
                if not has_bot_commented(pr, "Code review failed"):
                    pr.create_issue_comment(f"❌ Code review failed.\n\nIssues:\n{review.get('summary', '')}")
                    pr.add_to_labels("changes-requested")

        if not processed_any:
            break

if __name__ == "__main__":
    # Do not execute main when imported for tests
    if os.environ.get("GITHUB_REPOSITORY") != "fake_owner/fake_repo" or os.environ.get("RUN_MAIN") == "1":
        main()
