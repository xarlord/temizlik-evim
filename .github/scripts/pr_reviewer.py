import os
import sys
import json
import requests
from openai import OpenAI
from github import Github, GithubException

def get_repo():
    """
    Lazy loading the GitHub repository to avoid unauthorized API calls during imports
    """
    token = os.environ.get("PAT")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("PAT or GITHUB_REPOSITORY environment variable is missing")
    g = Github(token)
    return g.get_repo(repo_name)

def check_ci_status(repo, pr):
    """
    Verifies that all status checks on the PR head SHA are explicitly 'Success' / 'Green'.
    Excludes the Automated PR Reviewer itself.
    """
    head_sha = pr.head.sha
    commit = repo.get_commit(head_sha)

    # Check Combined Status (classic commit statuses)
    combined_status = commit.get_combined_status()
    # If there are actual classic statuses and they aren't 'success'
    if combined_status.statuses and combined_status.state != 'success':
        return False, "Pending, Failed, or Skipped classic CI status checks detected."

    # Check Check Runs (GitHub Actions)
    check_runs = commit.get_check_runs()
    for check_run in check_runs:
        if "Automated PR Reviewer" in check_run.name or "pr-reviewer" in check_run.name.lower():
            continue

        if check_run.status != 'completed':
            return False, "Pending check runs detected."
        elif check_run.conclusion != 'success':
            return False, f"Failed or Skipped check runs detected ({check_run.conclusion})."

    return True, ""

def has_merge_conflicts(pr):
    """
    Checks if PR has merge conflicts.
    Note: mergeable might be None if github hasn't calculated it yet,
    so we might need to handle that, but typically checking pr.mergeable is fine.
    """
    if pr.mergeable is False:
        return True
    return False

def check_scope_limits(pr):
    """
    PR modifies more than 30 files or updates core infrastructure
    """
    if pr.changed_files > 30:
        return False, "Large scope change detected (>30 files)."

    # More precise infrastructure checks
    infra_files = ['dockerfile', 'schema.sql']
    infra_dirs = ['.github/workflows/', '.circleci/']

    files = pr.get_files()
    for f in files:
        filename = f.filename.lower()
        # Check exact filename matches for common infra files
        for kw in infra_files:
            if filename.endswith(kw) or filename == kw:
                return False, f"Infrastructure change detected ({f.filename})."

        # Check for paths matching infra directories
        for kw in infra_dirs:
            if kw in filename:
                return False, f"Infrastructure change detected ({f.filename})."

    return True, ""


def get_open_prs_to_review(repo):
    """
    Fetches open PRs against main, filters drafts and specific labels,
    and sorts them chronologically.
    """
    prs = repo.get_pulls(state='open', sort='created', direction='asc', base='main')

    ignore_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

    prs_to_review = []
    for pr in prs:
        if pr.draft:
            continue

        pr_labels = {label.name.lower() for label in pr.get_labels()}
        if ignore_labels.intersection(pr_labels):
            continue

        prs_to_review.append(pr)

    return prs_to_review

def fetch_pr_diff(pr):
    """
    Securely fetch PR diffs via authenticated request using GitHub PAT.
    """
    token = os.environ.get("PAT")
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def review_code_with_openai(diff_text):
    """
    Sends diff to OpenAI API for evaluation.
    """
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("OPENAI_API_KEY environment variable is missing")

    client = OpenAI(api_key=api_key)

    system_prompt = (
        "You are an autonomous code reviewer. Review the provided diff. "
        "Focus ONLY on Security Vulnerabilities, Logic & Edge Cases, Architectural Alignment, and Test Coverage. "
        "Zero Hallucination Policy: Base every rejection on concrete lines of code. "
        "Always output raw JSON with the following structure:\n"
        "{\n"
        "  \"approved\": boolean,\n"
        "  \"summary\": \"concise bulleted summary of changes (if approved)\",\n"
        "  \"issues\": [\"list of specific issues with file/line references if rejected\"]\n"
        "}"
    )

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Here is the diff to review:\n\n{diff_text}"}
        ]
    )

    result_text = response.choices[0].message.content
    return json.loads(result_text)

def process_pr(repo, pr):
    print(f"Processing PR #{pr.number}: {pr.title}")

    if has_merge_conflicts(pr):
        print(f"Merge conflict detected for PR #{pr.number}")
        pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
        pr.add_to_labels("needs-human-review")
        return False

    # Determine if we've already commented recently to avoid spam loops
    has_commented_ci_pending = False
    for comment in pr.get_issue_comments():
        if "❌ Merge blocked: CI/CD pipeline must pass completely" in comment.body:
            has_commented_ci_pending = True
            break

    ci_passed, ci_msg = check_ci_status(repo, pr)
    if not ci_passed:
        print(f"CI failed or pending for PR #{pr.number}: {ci_msg}")

        # Only add needs-human-review if CI explicitly failed, not if it's pending
        if "Pending" not in ci_msg:
            if not has_commented_ci_pending:
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
            pr.add_to_labels("needs-human-review")
        else:
            if not has_commented_ci_pending:
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review. (Pending)")

        return False

    scope_passed, scope_msg = check_scope_limits(pr)
    if not scope_passed:
        print(f"Scope limit exceeded for PR #{pr.number}: {scope_msg}")
        pr.create_issue_comment("🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off.")
        pr.add_to_labels("needs-human-review")
        return False

    # All checks passed, move to code review
    try:
        diff_text = fetch_pr_diff(pr)
        review_result = review_code_with_openai(diff_text)
    except Exception as e:
        print(f"Error during code review for PR #{pr.number}: {e}")
        pr.create_issue_comment("⚠️ Automated review encountered an error. Needs human review.")
        pr.add_to_labels("needs-human-review")
        return False

    if review_result.get("approved"):
        summary = review_result.get("summary", "")
        comment_body = (
            "✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. "
            "Proceeding to automated merge.\n\n"
            f"**Summary of changes:**\n{summary}"
        )
        pr.create_issue_comment(comment_body)

        try:
            pr.merge(merge_method="squash")

            # safely delete branch
            try:
                head_ref = pr.head.ref
                # only delete if it's on the same repository
                if pr.head.repo.full_name == repo.full_name:
                    repo.get_git_ref(f"heads/{head_ref}").delete()
            except Exception as e:
                print(f"Failed to delete branch {pr.head.ref}: {e}")

            return True # Indicates successful merge
        except GithubException as e:
            print(f"Failed to merge PR #{pr.number}: {e}")
            pr.create_issue_comment("⚠️ Merge failed (possibly due to branch protection). Needs human review.")
            pr.add_to_labels("needs-human-review")
            return False
    else:
        issues = review_result.get("issues", [])
        issues_text = "\n".join([f"- {issue}" for issue in issues])
        comment_body = (
            "❌ Autonomous Review Failed.\n\n"
            "**Issues found:**\n"
            f"{issues_text}"
        )
        pr.create_issue_comment(comment_body)
        pr.add_to_labels("needs-human-review")
        return False

def main():
    try:
        repo = get_repo()
    except Exception as e:
        print(f"Failed to load repository: {e}")
        sys.exit(1)

    # Loop to sequentially re-evaluate queue after successful merge
    while True:
        prs = get_open_prs_to_review(repo)
        if not prs:
            print("No actionable PRs found. Exiting.")
            break

        merged_any = False
        for pr in prs:
            merged = process_pr(repo, pr)
            if merged:
                print(f"Merged PR #{pr.number}. Re-fetching queue...")
                merged_any = True
                break # break to re-evaluate the queue

        if not merged_any:
            # Reached end of queue without any merges, stop looping
            break

if __name__ == "__main__":
    main()
