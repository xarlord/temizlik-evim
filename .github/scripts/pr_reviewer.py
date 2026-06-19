import os
import requests
import json
from github import Github, GithubException
from openai import OpenAI

# Global references for lazy loading
_repo = None
_openai_client = None

def get_repo():
    global _repo
    if _repo is None:
        token = os.environ.get("PAT")
        repo_name = os.environ.get("GITHUB_REPOSITORY")
        if not token or not repo_name:
            raise ValueError("PAT and GITHUB_REPOSITORY environment variables must be set.")
        gh = Github(token)
        _repo = gh.get_repo(repo_name)
    return _repo

def get_openai_client():
    global _openai_client
    if _openai_client is None:
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise ValueError("OPENAI_API_KEY environment variable must be set.")
        _openai_client = OpenAI(api_key=api_key)
    return _openai_client

def get_open_prs_to_review():
    repo = get_repo()
    pulls = repo.get_pulls(state='open', sort='created', direction='asc', base='main')

    skip_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

    prs_to_review = []
    for pr in pulls:
        if pr.draft:
            continue

        pr_labels = {label.name.lower() for label in pr.get_labels()}
        if pr_labels.intersection(skip_labels):
            continue

        prs_to_review.append(pr)

    return prs_to_review

def has_comment(pr, substring):
    for comment in pr.get_issue_comments():
        if substring in comment.body:
            return True
    return False

def check_ci_status(pr):
    repo = get_repo()
    head_commit = repo.get_commit(pr.head.sha)

    # Check status checks
    statuses = head_commit.get_statuses()
    for status in statuses:
        if "Automated PR Reviewer" in status.context:
            continue
        if status.state in ['pending', 'error', 'failure']:
            return False, f"Status check {status.context} is {status.state}"

    # Check check runs
    check_suites = head_commit.get_check_suites()
    for suite in check_suites:
        if suite.app.name == "GitHub Actions" and "Automated PR Reviewer" in suite.head_branch:
             continue
        for run in suite.get_check_runs():
            if "Automated PR Reviewer" in run.name:
                continue
            if run.status != "completed":
                return False, f"Check run {run.name} is pending/in_progress"
            if run.conclusion in ['failure', 'cancelled', 'timed_out', 'action_required', 'skipped']:
                return False, f"Check run {run.name} has conclusion {run.conclusion}"

    return True, "CI is green"

def check_scope_and_infrastructure(pr):
    files = pr.get_files()
    if files.totalCount > 30:
        return False, "PR modifies more than 30 files."

    infra_keywords = ['dockerfile', '.github/workflows', 'schema']
    for f in files:
        filename = f.filename.lower()
        if any(keyword in filename for keyword in infra_keywords):
            return False, f"PR modifies core infrastructure/configuration: {f.filename}"

    return True, "Scope is acceptable."

def get_pr_diff(pr):
    token = os.environ.get("PAT")
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code_with_openai(diff):
    client = get_openai_client()

    system_prompt = """
    You are an automated PR reviewer. Your task is to perform a semantic code review of the provided PR diff.
    Adhere strictly to the Zero Hallucination Policy: do not invent linting rules or security vulnerabilities. Base every rejection on concrete, observable lines of code within the diff.

    Review the code against these criteria:
    1. Security Vulnerabilities: Hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, insecure dependencies.
    2. Logic & Edge Cases: Unhandled exceptions, resource/memory leaks, infinite loops, race conditions.
    3. Architectural Alignment: Over-engineered solutions, unnecessary external dependencies.
    4. Test Coverage: Verify new features or critical bug fixes are accompanied by tests in the diff.

    Always output raw JSON.
    The expected JSON output format is:
    {
      "approved": true or false,
      "summary": "Concise bulleted summary of the changes for the PR timeline.",
      "rejection_reasons": ["List of structural markdown strings detailing exact files and lines where issues were found, with clear constructive feedback or remediation code blocks. Empty if approved."]
    }
    """

    try:
        response = client.chat.completions.create(
            model="gpt-4-1106-preview",
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Review this diff:\n\n{diff}"}
            ]
        )
        content = response.choices[0].message.content
        return json.loads(content)
    except Exception as e:
        print(f"OpenAI API error: {e}")
        return {
            "approved": False,
            "summary": "Review failed due to an error calling OpenAI.",
            "rejection_reasons": [f"Error during automated review generation: {e}"]
        }

def process_pr(pr):
    repo = get_repo()

    # 1. CI Status Checks
    ci_passed, ci_msg = check_ci_status(pr)
    if not ci_passed:
        err_msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
        if not has_comment(pr, err_msg):
            pr.create_issue_comment(err_msg)
            pr.add_to_labels("needs-human-review")
        print(f"PR #{pr.number} skipped: {ci_msg}")
        return False

    # 2. Merge Conflict Checks
    if pr.mergeable is False:
        err_msg = "⚠️ Merge conflict detected. Please rebase with main."
        if not has_comment(pr, err_msg):
            pr.create_issue_comment(err_msg)
            pr.add_to_labels("needs-human-review")
        print(f"PR #{pr.number} skipped: Merge conflict detected")
        return False

    # 3. Scope / Infrastructure Checks
    scope_passed, scope_msg = check_scope_and_infrastructure(pr)
    if not scope_passed:
        err_msg = f"🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.\nReason: {scope_msg}"
        if not has_comment(pr, err_msg):
            pr.create_issue_comment(err_msg)
            pr.add_to_labels("needs-human-review")
        print(f"PR #{pr.number} skipped: {scope_msg}")
        return False

    print(f"PR #{pr.number} passed initial checks. Ready for review.")

    # 4. Fetch PR diff
    diff = get_pr_diff(pr)

    # 5. Review with OpenAI
    review_result = review_code_with_openai(diff)
    print(f"Review result for PR #{pr.number}: {review_result}")

    # 6. Act on review
    if review_result.get("approved"):
        # Approved: post summary, merge, delete branch
        msg = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes:\n{review_result.get('summary', '')}"
        pr.create_issue_comment(msg)

        pr.merge(merge_method='squash')
        print(f"PR #{pr.number} merged successfully.")

        # Delete branch if it belongs to this repository
        head_repo_id = pr.head.repo.id if pr.head.repo else None
        base_repo_id = pr.base.repo.id if pr.base.repo else None

        if head_repo_id == base_repo_id:
            try:
                ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                ref.delete()
                print(f"Branch {pr.head.ref} deleted.")
            except Exception as e:
                print(f"Failed to delete branch {pr.head.ref}: {e}")

        return True # Return True to indicate a merge happened and trigger queue reload
    else:
        # Rejected: post feedback and add label
        reasons = "\n".join(review_result.get("rejection_reasons", []))
        msg = f"❌ Automated Review Failed. Please address the following issues:\n\n{reasons}"
        pr.create_issue_comment(msg)
        pr.add_to_labels("changes-requested")
        print(f"PR #{pr.number} rejected.")
        return False

def main():
    processed_prs = set()

    while True:
        prs = get_open_prs_to_review()

        merged_any = False

        for pr in prs:
            if pr.number in processed_prs:
                continue

            processed_prs.add(pr.number)

            print(f"Processing PR #{pr.number}: {pr.title}")

            merged = process_pr(pr)

            if merged:
                merged_any = True
                break

        if not merged_any:
            break

if __name__ == "__main__":
    main()
