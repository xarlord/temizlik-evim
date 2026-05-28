import os
import sys
import json
import requests
from github import Github

def perform_code_review(diff_text, openai_api_key):
    url = "https://api.openai.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {openai_api_key}",
        "Content-Type": "application/json"
    }

    prompt = f"""
    You are an automated code reviewer. Review the following diff against these criteria:
    1. Security Vulnerabilities: Hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies.
    2. Logic & Edge Cases: Unhandled exceptions, resource/memory leaks, infinite loops, race conditions.
    3. Architectural Alignment: Repo conventions, over-engineered solutions, unnecessary external dependencies.
    4. Test Coverage: New features or bug fixes must have appropriate tests in the diff.

    Zero Hallucination Policy: Do not invent linting rules or vulnerabilities. Base every rejection on concrete lines of code.

    Diff:
    {diff_text}

    If the code passes all criteria with no critical issues, return a JSON object: {{"result": "pass"}}
    If it fails, return a JSON object: {{"result": "fail", "comment": "Structured markdown comment detailing files, lines, and remediation code blocks."}}
    Only return valid JSON without any markdown formatting wrappers.
    """

    payload = {
        "model": "gpt-4",
        "messages": [
            {"role": "system", "content": "You are a strict, objective code reviewer."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.0
    }

    try:
        response = requests.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        content = data['choices'][0]['message']['content']
        # Remove any potential markdown block formatting from the response
        if content.startswith('```json'):
            content = content[7:-3]
        elif content.startswith('```'):
            content = content[3:-3]

        result = json.loads(content)
        return result.get('result', 'fail'), result.get('comment', 'Unknown error.')
    except Exception as e:
        return 'fail', f"Code review failed: {str(e)}"

def generate_summary(diff_text, openai_api_key):
    url = "https://api.openai.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {openai_api_key}",
        "Content-Type": "application/json"
    }

    prompt = f"Generate a concise, bulleted summary of the changes in this PR based on the diff:\n\n{diff_text}"

    payload = {
        "model": "gpt-4",
        "messages": [
            {"role": "system", "content": "You summarize PR changes."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.0
    }

    try:
        response = requests.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        return data['choices'][0]['message']['content']
    except Exception:
        return "Summary generation failed."

def main():
    pat = os.environ.get("PAT")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    openai_api_key = os.environ.get("OPENAI_API_KEY")

    if not pat or not repo_name or not openai_api_key:
        print("Missing required environment variables.")
        sys.exit(1)

    g = Github(pat)
    repo = g.get_repo(repo_name)

    open_prs = repo.get_pulls(state='open', base=repo.default_branch, sort='created', direction='asc')
    pr_list = list(open_prs)

    for pr in pr_list:
        # Re-fetch PR to get latest status (important if previous PR was merged)
        pr = repo.get_pull(pr.number)

        if pr.draft:
            continue

        labels = [l.name.lower() for l in pr.get_labels()]
        if any(lbl in ['wip', 'hold', 'do-not-merge'] for lbl in labels):
            continue

        files = pr.get_files()
        file_names = [f.filename for f in files]

        is_large_scope = len(file_names) > 30
        is_infrastructure = any(
            'Dockerfile' in name or
            '.github/workflows' in name or
            'schema' in name.lower()
            for name in file_names
        )

        if is_large_scope or is_infrastructure:
            pr.create_issue_comment("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")
            continue

        if pr.mergeable is False:
            pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
            continue

        head_commit = repo.get_commit(pr.head.sha)
        statuses = head_commit.get_statuses()
        check_runs = head_commit.get_check_runs()

        ci_passed = True
        has_checks = False

        for status in statuses:
            has_checks = True
            if status.state in ['pending', 'failure', 'error']:
                ci_passed = False
                break

        if ci_passed:
            for run in check_runs:
                # Ignore this action itself if it runs on PR commit
                if 'Automated PR Reviewer' in run.name or 'review_prs' in run.name:
                    continue
                has_checks = True
                if run.status != 'completed' or run.conclusion in ['failure', 'skipped', 'cancelled', 'timed_out', 'action_required']:
                    ci_passed = False
                    break

        if not ci_passed or not has_checks:
            pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
            continue

        diff_url = pr.diff_url
        headers = {'Authorization': f'token {pat}'}
        diff_resp = requests.get(diff_url, headers=headers)
        if diff_resp.status_code != 200:
            print(f"Failed to fetch diff for PR #{pr.number}")
            continue

        diff_text = diff_resp.text

        review_result, review_comment = perform_code_review(diff_text, openai_api_key)

        if review_result == 'pass':
            summary = generate_summary(diff_text, openai_api_key)
            pr.create_issue_comment(f"{summary}\n\n✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.")

            pr.merge(merge_method='squash')

            try:
                repo.get_git_ref(f"heads/{pr.head.ref}").delete()
            except Exception as e:
                print(f"Could not delete branch {pr.head.ref}: {e}")

        else:
            pr.create_issue_comment(review_comment)
            try:
                pr.add_to_labels("changes-requested")
            except Exception:
                pass

if __name__ == "__main__":
    main()
