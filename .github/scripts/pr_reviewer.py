import os
import requests
import sys

def get_open_prs(repo, token):
    url = f"https://api.github.com/repos/{repo}/pulls"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }
    params = {
        "state": "open",
        "base": "main",
        "sort": "created",
        "direction": "asc"
    }
    response = requests.get(url, headers=headers, params=params)
    response.raise_for_status()
    return response.json()

def filter_prs(prs):
    filtered_prs = []
    for pr in prs:
        if pr.get("draft"):
            continue
        labels = [label["name"] for label in pr.get("labels", [])]
        if any(l in labels for l in ["wip", "hold", "do-not-merge"]):
            continue
        filtered_prs.append(pr)
    return filtered_prs

def check_ci_status(repo, token, pr):
    ref = pr["head"]["sha"]
    url = f"https://api.github.com/repos/{repo}/commits/{ref}/check-runs"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    check_runs = response.json().get("check_runs", [])

    if not check_runs:
         return False # No CI configured/run

    for run in check_runs:
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            return False
    return True

def has_bot_comment(repo, token, pr_number, comment_substring):
    url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    comments = response.json()

    # Simple check: assumes the token user is the bot or we check for specific text
    for comment in comments:
         if comment_substring in comment.get("body", ""):
              return True
    return False

def post_comment(repo, token, pr_number, body):
    url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }
    response = requests.post(url, headers=headers, json={"body": body})
    response.raise_for_status()

def add_label(repo, token, pr_number, label):
    url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/labels"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }
    response = requests.post(url, headers=headers, json={"labels": [label]})
    response.raise_for_status()

def merge_pr(repo, token, pr_number):
    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}/merge"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }
    data = {
        "merge_method": "squash"
    }
    response = requests.put(url, headers=headers, json=data)
    response.raise_for_status()

def delete_branch(repo, token, branch_name):
    url = f"https://api.github.com/repos/{repo}/git/refs/heads/{branch_name}"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }
    response = requests.delete(url, headers=headers)
    if response.status_code != 204:
         print(f"Failed to delete branch {branch_name}: {response.status_code} - {response.text}")

def check_scope(repo, token, pr):
    pr_number = pr["number"]
    changed_files = pr.get("changed_files", 0)

    if changed_files > 30:
        return True, "Modifies more than 30 files"

    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}/files"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }
    # Note: We still fetch files to check for infra changes, but we rely on
    # changed_files for the count to avoid pagination limits.
    # To be perfectly thorough on infra check for >30 files we'd need pagination here,
    # but since >30 is already blocked, we only need to check the first 30 for infra.
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    files = response.json()

    for file in files:
        filename = file.get("filename", "")
        if "Dockerfile" in filename or ".github/workflows" in filename or "schema" in filename: # Simplified infra check
             return True, "Modifies core infrastructure"
    return False, ""

def get_pr_diff(repo, token, pr_number):
    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    return response.text

def perform_code_review(repo, token, pr):
    pr_number = pr["number"]
    try:
        diff_text = get_pr_diff(repo, token, pr_number)
    except Exception as e:
        return False, f"Failed to retrieve diff: {e}"

    openai_api_key = os.environ.get("OPENAI_API_KEY")
    if not openai_api_key:
        print("OPENAI_API_KEY is not set. Cannot perform LLM code review.")
        return False, "Configuration error: OPENAI_API_KEY missing."

    prompt = f"""
You are a Senior Release Automation and Code Quality AI Agent. Your sole mandate is to act as an autonomous gatekeeper for the repository.
Analyze the following diff file of a Pull Request against the following strict quality criteria:
1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
3. Architectural Alignment: Ensure code patterns match established repository conventions. Reject over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

IMPORTANT ZERO HALLUCINATION POLICY: Do not invent linting rules or security vulnerabilities. Base every rejection on concrete, observable lines of code within the diff.

If the PR passes all criteria with no critical issues:
Reply exactly with "PASS" followed by a concise, bulleted summary of the changes for the PR timeline on the next lines.

If the PR fails review:
Reply exactly with "FAIL" followed by a structural markdown comment detailing the exact files and lines where issues were found. Provide clear, constructive feedback or remediation code blocks.

Diff to review:
```diff
{diff_text}
```
"""

    url = "https://api.openai.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {openai_api_key}",
        "Content-Type": "application/json"
    }
    data = {
        "model": "gpt-4o", # Using a common capable model
        "messages": [
            {"role": "system", "content": "You are a highly skilled software engineer performing strict code review."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.2 # low temp for more deterministic review
    }

    try:
        response = requests.post(url, headers=headers, json=data)
        response.raise_for_status()
        result = response.json()
        reply_content = result['choices'][0]['message']['content'].strip()

        if reply_content.startswith("PASS"):
             return True, reply_content[4:].strip()
        elif reply_content.startswith("FAIL"):
             return False, reply_content[4:].strip()
        else:
             # Unexpected format, default to fail for safety
             return False, f"Unexpected review response format:\n{reply_content}"

    except Exception as e:
        return False, f"LLM API Call failed: {e}"

def process_prs(repo, token):
    while True:
        prs = get_open_prs(repo, token)
        filtered_prs = filter_prs(prs)
        print(f"Found {len(filtered_prs)} PRs to review.")

        if not filtered_prs:
            break

        state_changed = False

        for pr in filtered_prs:
            pr_number = pr["number"]
            print(f"Processing PR #{pr_number}")

            # Note: fetching PR specific info because 'mergeable' isn't always in list view
            url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}"
            headers = {
                "Authorization": f"token {token}",
                "Accept": "application/vnd.github.v3+json"
            }
            full_pr_response = requests.get(url, headers=headers)
            full_pr_response.raise_for_status()
            full_pr = full_pr_response.json()

            # Check merge conflicts
            if full_pr.get("mergeable") is False:
                 print(f"PR #{pr_number} has merge conflicts.")
                 conflict_msg = "⚠️ Merge conflict detected. Please rebase with main."
                 if not has_bot_comment(repo, token, pr_number, conflict_msg):
                     post_comment(repo, token, pr_number, conflict_msg)
                 continue # move to next PR, don't restart

            # Check CI Status
            if not check_ci_status(repo, token, pr):
                print(f"PR #{pr_number} CI is not successful.")
                ci_msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_bot_comment(repo, token, pr_number, ci_msg):
                     post_comment(repo, token, pr_number, ci_msg)
                # The instructions say: IMMEDIATELY stop processing
                # This means stop processing THIS PR, but we should continue looking at the queue.
                continue

            # Check Scope
            is_large_scope, reason = check_scope(repo, token, full_pr) # pass full_pr to check_scope since it has changed_files
            if is_large_scope:
                print(f"PR #{pr_number} scope is too large: {reason}")
                scope_msg = "🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off."
                if not has_bot_comment(repo, token, pr_number, scope_msg):
                     post_comment(repo, token, pr_number, scope_msg)
                continue

            print(f"PR #{pr_number} passes initial checks. Proceeding to code review.")

            # Automated Code Review
            review_passed, review_comment = perform_code_review(repo, token, pr)

            if review_passed:
                 print(f"PR #{pr_number} passed code review.")
                 success_message = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{review_comment}"
                 post_comment(repo, token, pr_number, success_message)

                 try:
                     merge_pr(repo, token, pr_number)
                     print(f"PR #{pr_number} merged successfully.")

                     if full_pr["head"]["repo"]["full_name"] == repo:
                         branch_name = full_pr["head"]["ref"]
                         delete_branch(repo, token, branch_name)
                         print(f"Branch {branch_name} deleted.")
                     else:
                         print(f"Skipping branch deletion since PR is from a fork.")

                     state_changed = True
                     break # Break the inner loop to re-fetch PRs

                 except requests.exceptions.RequestException as e:
                     print(f"Failed to merge PR #{pr_number}: {e}")
            else:
                 print(f"PR #{pr_number} failed code review.")
                 failure_message = f"❌ Automated Review Failed.\n\nIssues found:\n{review_comment}"

                 # The review comment will likely be identical if the PR hasn't changed.
                 # Check for "Automated Review Failed" generally for this PR's current state, or the exact message.
                 if not has_bot_comment(repo, token, pr_number, failure_message):
                     post_comment(repo, token, pr_number, failure_message)

                 try:
                     add_label(repo, token, pr_number, "needs-human-review")
                 except Exception as e:
                      print(f"Failed to add label: {e}")
                 continue

        if not state_changed:
            break

if __name__ == "__main__":
    repo = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GITHUB_TOKEN")
    if not repo or not token:
        print("GITHUB_REPOSITORY and GITHUB_TOKEN environment variables must be set.")
        sys.exit(1)

    process_prs(repo, token)
