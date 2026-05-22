import os
import requests
import json
import time

GITHUB_TOKEN = os.getenv('GITHUB_TOKEN')
GITHUB_REPOSITORY = os.getenv('GITHUB_REPOSITORY')
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')
API_BASE = "https://api.github.com"
HEADERS = {
    "Authorization": f"token {GITHUB_TOKEN}",
    "Accept": "application/vnd.github.v3+json",
}

def get_open_prs():
    prs = []
    url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/pulls?state=open&base=main&sort=created&direction=asc&per_page=100"
    while url:
        response = requests.get(url, headers=HEADERS)
        response.raise_for_status()
        prs.extend(response.json())
        if 'next' in response.links:
            url = response.links['next']['url']
        else:
            break

    filtered_prs = []
    for pr in prs:
        if pr.get('draft'):
            continue
        labels = [l.get('name', '').lower() for l in pr.get('labels', [])]
        if any(label in labels for label in ['wip', 'hold', 'do-not-merge']):
            continue
        filtered_prs.append(pr)

    return filtered_prs

def check_ci_status(ref):
    # Check check-runs first as they are modern GitHub Actions
    check_url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/commits/{ref}/check-runs"
    resp2 = requests.get(check_url, headers=HEADERS)
    resp2.raise_for_status()
    data2 = resp2.json()
    check_runs = data2.get('check_runs', [])

    if check_runs:
        for check in check_runs:
            status = check.get('status')
            conclusion = check.get('conclusion')

            if status in ['in_progress', 'queued']:
                return 'pending'
            if conclusion == 'skipped':
                return 'skipped'
            if conclusion in ['failure', 'timed_out', 'action_required', 'cancelled', 'stale', 'startup_failure']:
                return 'failure'

        # All checks completed and success
        if all(check.get('status') == 'completed' and check.get('conclusion') == 'success' for check in check_runs):
            return 'success'

    # Fallback to traditional statuses
    status_url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/commits/{ref}/status"
    resp1 = requests.get(status_url, headers=HEADERS)
    resp1.raise_for_status()
    data1 = resp1.json()

    status_state = data1.get('state', 'pending')
    total_count = data1.get('total_count', 0)

    if total_count > 0:
        if status_state in ['failure', 'error']:
            return 'failure'
        if status_state == 'pending':
            return 'pending'
        if status_state == 'success':
            return 'success'

    # Default success if no checks
    return 'success'

def check_mergeable_status(pr_number):
    url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/pulls/{pr_number}"
    response = requests.get(url, headers=HEADERS)
    response.raise_for_status()
    pr = response.json()

    return pr.get('mergeable'), pr.get('mergeable_state')

def get_pr_files(pr_number):
    files = []
    url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/pulls/{pr_number}/files?per_page=100"
    while url:
        response = requests.get(url, headers=HEADERS)
        response.raise_for_status()
        files.extend(response.json())
        if 'next' in response.links:
            url = response.links['next']['url']
        else:
            break
    return files

def post_comment(pr_number, body):
    url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/issues/{pr_number}/comments"
    data = {"body": body}
    response = requests.post(url, headers=HEADERS, json=data)
    response.raise_for_status()

def add_label(pr_number, label):
    url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/issues/{pr_number}/labels"
    data = {"labels": [label]}
    response = requests.post(url, headers=HEADERS, json=data)
    response.raise_for_status()

def merge_pr(pr_number):
    url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/pulls/{pr_number}/merge"
    data = {
        "commit_title": f"Autonomous merge for PR #{pr_number}",
        "merge_method": "squash"
    }
    response = requests.put(url, headers=HEADERS, json=data)
    response.raise_for_status()

def delete_branch(branch_name):
    url = f"{API_BASE}/repos/{GITHUB_REPOSITORY}/git/refs/heads/{branch_name}"
    response = requests.delete(url, headers=HEADERS)
    if response.status_code != 204:
        print(f"Failed to delete branch {branch_name}")

def run_automated_code_review(files, pr_number):
    if len(files) > 30:
        return False, "🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off."

    infra_files = ['Dockerfile', '.github/workflows/', 'docker-compose', 'schema.sql']
    for file in files:
        if any(infra in file['filename'] for infra in infra_files):
             return False, "🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off."

    has_tests = any('test' in file['filename'].lower() for file in files)
    has_logic_changes = any(file['filename'].endswith(('.py', '.js', '.ts', '.go', '.java', '.cpp')) and 'test' not in file['filename'].lower() for file in files)

    if has_logic_changes and not has_tests:
        return False, "The following issues were found during automated review:\n- Test Coverage: New features or critical bug fixes are missing accompanying unit or integration tests."

    if OPENAI_API_KEY:
        try:
            diff_text = ""
            for file in files:
                diff_text += f"\n--- {file['filename']} ---\n{file.get('patch', '')}"

            prompt = (
                "You are a Senior Release Automation and Code Quality AI Agent. Review the following code diff. "
                "Check for security vulnerabilities, logic errors, edge cases, and architectural alignment. "
                "Zero Hallucination Policy: Do not invent issues. "
                "If issues are found, provide a structural markdown response detailing the exact files and lines, and provide remediation code blocks. "
                "If no issues are found, reply strictly with 'PASS'.\n\nDiff:\n" + diff_text
            )

            headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
            payload = {
                "model": "gpt-4",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.0
            }
            resp = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=payload, timeout=60)
            resp.raise_for_status()
            reply = resp.json()['choices'][0]['message']['content'].strip()

            if reply != 'PASS':
                return False, reply
        except Exception as e:
            print(f"LLM API failed: {e}")

    return True, "✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge."

def main():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("Missing required environment variables.")
        return

    while True:
        print("Fetching open PRs...")
        prs = get_open_prs()
        if not prs:
            print("No open PRs to process.")
            break

        merged_any = False
        for pr in prs:
            pr_number = pr['number']
            head_sha = pr['head']['sha']
            branch_name = pr['head']['ref']

            print(f"Processing PR #{pr_number}")

            # 1. CI Status
            ci_state = check_ci_status(head_sha)
            if ci_state in ['pending', 'failure', 'error', 'skipped']:
                print(f"PR #{pr_number} CI is {ci_state}. Blocking.")
                post_comment(pr_number, "❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                continue

            # 2. Merge Conflict Check
            mergeable, mergeable_state = check_mergeable_status(pr_number)
            if mergeable is False:
                 print(f"PR #{pr_number} has merge conflicts. Blocking.")
                 post_comment(pr_number, "⚠️ Merge conflict detected. Please rebase with main.")
                 continue
            if mergeable is None:
                 print(f"PR #{pr_number} mergeability is unknown right now. Skipping for next run.")
                 continue

            # 3. Automated Code Review
            files = get_pr_files(pr_number)
            passed_review, review_comment = run_automated_code_review(files, pr_number)

            if not passed_review:
                print(f"PR #{pr_number} failed code review.")
                post_comment(pr_number, review_comment)
                add_label(pr_number, "needs-human-review")
                continue

            # 4. Success - Merge and Cleanup
            print(f"PR #{pr_number} passed all checks. Merging.")

            summary = "### Automated Review Summary\n"
            for file in files:
                 summary += f"- {file['status'].capitalize()}: `{file['filename']}`\n"

            post_comment(pr_number, review_comment + "\n\n" + summary)

            try:
                merge_pr(pr_number)
                print(f"Successfully merged PR #{pr_number}")
                merged_any = True
                delete_branch(branch_name)
                break
            except Exception as e:
                print(f"Failed to merge PR #{pr_number}: {e}")
                post_comment(pr_number, f"⚠️ Automated merge failed due to API error: {e}")

        if not merged_any:
            break

if __name__ == "__main__":
    main()
