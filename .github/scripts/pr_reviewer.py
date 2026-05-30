import os
import sys
from github import Github
from openai import OpenAI

def check_ci_status(repo, pr):
    # Get the latest commit of the PR
    commits = list(pr.get_commits())
    if not commits:
        return False, "No commits found in PR."
    latest_commit = commits[-1]

    # Get combined status for the commit
    status = latest_commit.get_combined_status()

    # Check runs (Actions)
    check_runs = latest_commit.get_check_runs()

    if status.state == "pending":
        return False, "CI checks are Pending."
    if status.state == "failure":
        return False, "CI checks have Failed."
    if status.state == "error":
        return False, "CI checks have Error."

    # Check runs can override combined status if there are specific action checks
    for run in check_runs:
        if run.status in ["in_progress", "queued"]:
            return False, "CI checks are Pending."
        if run.conclusion in ["failure", "cancelled", "timed_out", "action_required", "stale"]:
            return False, f"CI check {run.name} Failed/Skipped."

    # Assuming success if we reach here and it's not pending/failure.
    # Note: We should explicitly look for success.

    # Make sure we actually have passing checks if required
    if status.state == "success":
        return True, "CI checks are Success."

    # If no status contexts but check runs succeed
    all_success = True
    has_checks = False
    for run in check_runs:
        has_checks = True
        if run.conclusion != "success":
            all_success = False
            break

    if has_checks and all_success:
        return True, "CI checks are Success."

    return False, "CI checks are not explicitly Success."


def analyze_with_openai(diff_content):
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return False, "Missing OPENAI_API_KEY.", ""

    client = OpenAI(api_key=api_key)
    prompt = f"""
Analyze the following pull request diff against these strict quality criteria:
1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
3. Architectural Alignment: Ensure code patterns match established repository conventions. Reject over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

Zero Hallucination Policy: Do not invent linting rules or security vulnerabilities. Base every rejection on concrete, observable lines of code within the diff.

If the PR passes all criteria with no critical issues, respond with: "PASS: <A concise, bulleted summary of the changes>"
If any criteria are violated, respond with: "FAIL: <A structural markdown comment detailing the exact files and lines where issues were found. Provide clear, constructive feedback or remediation code blocks.>"

Diff:
{diff_content[:10000]} # Truncated for safety, although diffs shouldn't be huge
"""
    try:
        response = client.chat.completions.create(
            model="gpt-3.5-turbo",
            messages=[
                {"role": "system", "content": "You are a Senior Release Automation and Code Quality AI Agent. Your sole mandate is to act as an autonomous gatekeeper for the repository."},
                {"role": "user", "content": prompt}
            ]
        )
        result = response.choices[0].message.content.strip()
        if result.startswith("PASS:"):
            return True, "Passed", result[5:].strip()
        elif result.startswith("FAIL:"):
            return False, "Failed", result[5:].strip()
        else:
            # Fallback if model didn't follow format exactly
            return False, "Failed (Unclear format)", result

    except Exception as e:
        return False, f"OpenAI API Error", f"OpenAI API Error: {str(e)}"

def main():
    token = os.getenv("GITHUB_TOKEN")
    repo_name = os.getenv("GITHUB_REPOSITORY")

    if not token or not repo_name:
        print("Missing GITHUB_TOKEN or GITHUB_REPOSITORY environment variable.")
        sys.exit(1)

    g = Github(token)
    repo = g.get_repo(repo_name)

    while True:
        # Fetch open pull requests targeting main branch
        prs = list(repo.get_pulls(state='open', sort='created', direction='asc', base='main'))

        if not prs:
            print("No open PRs targeting main found.")
            break

        merged_any = False

        for pr in prs:
            print(f"Evaluating PR #{pr.number}: {pr.title}")

            # 1. Filter out draft PRs
            if pr.draft:
                print(f"Skipping PR #{pr.number}: It is a draft.")
                continue

            # 2. Filter out PRs with specific labels
            labels = [label.name.lower() for label in pr.get_labels()]
            if any(skip_label in labels for skip_label in ['wip', 'hold', 'do-not-merge']):
                print(f"Skipping PR #{pr.number}: It has a blocking label ({labels}).")
                continue

            print(f"PR #{pr.number} is ready for further checks.")

            # 3. Check CI Status
            ci_passed, ci_msg = check_ci_status(repo, pr)
            if not ci_passed:
                print(f"Skipping PR #{pr.number}: {ci_msg}")
                pr.create_issue_comment(f"❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                continue

            # 4. Check scope limit (files > 30 or infrastructure changes)
            files = list(pr.get_files())
            if len(files) > 30:
                print(f"Skipping PR #{pr.number}: Large scope (>30 files).")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                continue

            infrastructure_files = ["Dockerfile", "schema", ".github/workflows/"]
            has_infra_changes = False
            for f in files:
                if any(infra_path in f.filename for infra_path in infrastructure_files):
                    has_infra_changes = True
                    break

            if has_infra_changes:
                print(f"Skipping PR #{pr.number}: Infrastructure changes detected.")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
                continue

            # 5. Check Merge Conflicts
            if pr.mergeable_state == 'dirty' or pr.mergeable is False:
                print(f"Skipping PR #{pr.number}: Merge conflicts.")
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                continue

            # 6. Automated Code Review with OpenAI
            import requests
            diff_url = f"https://api.github.com/repos/{repo_name}/pulls/{pr.number}"
            headers = {
                'Authorization': f'token {token}',
                'Accept': 'application/vnd.github.v3.diff'
            }
            diff_response = requests.get(diff_url, headers=headers)

            if diff_response.status_code != 200:
                print(f"Failed to fetch diff for PR #{pr.number}")
                continue

            diff_content = diff_response.text
            passed, msg, review_summary = analyze_with_openai(diff_content)

            if not passed:
                print(f"PR #{pr.number} Failed Automated Review.")
                pr.create_issue_comment(f"{review_summary}")
                # Add label if possible
                try:
                    pr.add_to_labels("changes-requested")
                except:
                    pass
                continue

            print(f"PR #{pr.number} Passed Automated Review.")
            # 7. Merge PR
            pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{review_summary}")

            try:
                pr.merge(merge_method='squash')
                print(f"PR #{pr.number} merged successfully.")
            except Exception as e:
                print(f"Failed to merge PR #{pr.number}: {e}")
                pr.create_issue_comment(f"Failed to merge PR autonomously: {e}")
                continue

            # Try to delete branch, but don't fail if it's a fork
            try:
                ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                ref.delete()
                print(f"Deleted branch {pr.head.ref}")
            except Exception as e:
                print(f"Could not delete branch {pr.head.ref} (might be a fork): {e}")

            # Re-fetch PRs as the state has changed
            print("Re-fetching PRs as main branch was updated.")
            merged_any = True
            break

        if not merged_any:
            break

if __name__ == "__main__":
    main()
