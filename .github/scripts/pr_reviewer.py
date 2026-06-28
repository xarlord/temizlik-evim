import os
import json
import requests
from github import Github
from openai import OpenAI

def get_repo():
    token = os.getenv("PAT")
    repo_name = os.getenv("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("Missing PAT or GITHUB_REPOSITORY environment variable")
    g = Github(token)
    return g.get_repo(repo_name)

def get_openai_client():
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("Missing OPENAI_API_KEY environment variable")
    return OpenAI(api_key=api_key)

def has_commented(pr, match_texts):
    for comment in pr.get_issue_comments():
        for text in match_texts:
            if text in comment.body:
                return True
    return False

def check_ci_status(pr):
    last_commit = pr.get_commits().reversed[0]

    status = last_commit.get_combined_status()
    for s in status.statuses:
        if "Automated PR Reviewer" in s.context:
            continue
        if s.state in ["pending", "failure", "error"]:
            return False

    for run in last_commit.get_check_runs():
        if "Automated PR Reviewer" in run.name:
            continue
        if run.status != "completed":
            return False
        if run.conclusion in ["failure", "cancelled", "timed_out", "action_required", "stale", "skipped"]:
            return False

    return True

def check_scope(pr):
    files = list(pr.get_files())
    if len(files) > 30:
        return False
    for f in files:
        fname = f.filename.lower()
        if 'dockerfile' in fname or 'workflow' in fname or 'schema' in fname:
            return False
    return True

def get_pr_diff(pr):
    token = os.getenv("PAT")
    url = pr.url
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code(diff_text):
    client = get_openai_client()
    system_prompt = (
        "You are a Senior Release Automation and Code Quality AI Agent.\n"
        "Always output raw JSON.\n"
        "Your JSON must have the following structure:\n"
        "{\n"
        '  "passed": true/false,\n'
        '  "feedback": "Concise bulleted summary of changes if passed, OR detailed markdown structural feedback specifying files and lines if failed."\n'
        "}\n\n"
        "Analyze the diff against these strict criteria:\n"
        "1. Security Vulnerabilities: hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies.\n"
        "2. Logic & Edge Cases: unhandled exceptions, memory leaks, infinite loops, race conditions.\n"
        "3. Architectural Alignment: conventions, no over-engineered solutions or unnecessary external dependencies.\n"
        "4. Test Coverage: new features or critical bug fixes must be accompanied by unit/integration tests within the diff.\n\n"
        "Zero Hallucination Policy: Do not invent linting rules or vulnerabilities. Base every rejection on concrete, observable lines of code in the diff."
    )
    try:
        response = client.chat.completions.create(
            model="gpt-4-1106-preview",
            response_format={ "type": "json_object" },
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Review this diff:\n\n{diff_text}"}
            ]
        )
        result = json.loads(response.choices[0].message.content)
        return result.get("passed", False), result.get("feedback", "No feedback provided.")
    except Exception as e:
        return False, f"Failed to parse OpenAI response or API error: {str(e)}"

def process_prs():
    while True:
        repo = get_repo()
        prs = list(repo.get_pulls(state='open', sort='created', direction='asc', base='main'))

        merged_any = False

        for pr in prs:
            if pr.draft:
                continue

            labels = [l.name.lower() for l in pr.get_labels()]
            if any(lbl in labels for lbl in ['wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review']):
                continue

            if pr.mergeable is False:
                msg = "⚠️ Merge conflict detected. Please rebase with main."
                if not has_commented(pr, ["⚠️ Merge conflict detected."]):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("needs-human-review")
                continue

            if not check_ci_status(pr):
                msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_commented(pr, ["❌ Merge blocked: CI/CD pipeline must pass completely"]):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("needs-human-review")
                continue

            if not check_scope(pr):
                msg = "🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off."
                if not has_commented(pr, ["🔍 Large scope / infrastructure change detected."]):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("needs-human-review")
                continue

            diff_text = get_pr_diff(pr)
            passed, feedback = review_code(diff_text)

            if passed:
                msg = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{feedback}"
                if not has_commented(pr, ["✅ Autonomous Review Passed."]):
                    pr.create_issue_comment(msg)
                    pr.merge(merge_method='squash')
                    try:
                        if pr.head.repo.full_name == repo.full_name:
                            repo.get_git_ref(f"heads/{pr.head.ref}").delete()
                    except Exception as e:
                        print(f"Failed to delete branch {pr.head.ref}: {e}")
                    merged_any = True
                    break
            else:
                msg = f"Automated code review failed.\n\n{feedback}"
                if not has_commented(pr, ["Automated code review failed."]):
                    pr.create_issue_comment(msg)
                    pr.add_to_labels("changes-requested")

        if not merged_any:
            break

if __name__ == "__main__":
    process_prs()
