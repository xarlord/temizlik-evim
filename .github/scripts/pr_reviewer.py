import os
import requests
from github import Github
from github.Repository import Repository

def get_repo() -> Repository:
    """Lazy loads the GitHub repository object."""
    github_token = os.getenv("GITHUB_TOKEN")
    repo_name = os.getenv("GITHUB_REPOSITORY")
    if not github_token or not repo_name:
        raise ValueError("GITHUB_TOKEN and GITHUB_REPOSITORY must be set.")
    g = Github(github_token)
    return g.get_repo(repo_name)

def fetch_pr_diff(pr_url: str) -> str:
    """Securely fetches the PR diff."""
    github_token = os.getenv("GITHUB_TOKEN")
    headers = {
        "Authorization": f"token {github_token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr_url, headers=headers)
    response.raise_for_status()
    return response.text

def check_ci_status(commit) -> str:
    """Checks the CI status of the commit, excluding the Automated PR Reviewer."""
    status = commit.get_combined_status()
    if status.total_count > 0:
        if status.state == "pending":
            return "pending"
        if status.state in ["failure", "error"]:
            return "failed"

    check_runs = commit.get_check_runs()
    all_success = True
    has_checks = False

    for check in check_runs:
        if check.name == "Automated PR Reviewer" or check.name == "review":
            continue
        has_checks = True
        if check.status != "completed":
            return "pending"
        if check.conclusion in ["failure", "timed_out", "action_required", "cancelled", "stale"]:
            return "failed"
        if check.conclusion == "skipped":
            return "failed" # Skipped is considered failed/blocked per instructions
        if check.conclusion != "success":
            all_success = False

    # Also handle combined status from old-style statuses
    if not has_checks and status.state == "success":
        return "success"

    if has_checks and all_success:
        return "success"

    if not has_checks and status.state == "pending":
        return "pending"

    return "success" if (all_success and has_checks) or (status.state == "success" and not has_checks) else "pending"

def evaluate_diff_with_openai(diff: str) -> dict:
    """Evaluates the PR diff using OpenAI."""
    from openai import OpenAI
    import json

    client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

    system_prompt = (
        "You are a Senior Release Automation and Code Quality AI Agent. "
        "Review the provided PR diff. Check for:\n"
        "1. Security Vulnerabilities\n"
        "2. Logic & Edge Cases\n"
        "3. Architectural Alignment\n"
        "4. Test Coverage\n\n"
        "Always output raw JSON with the following schema:\n"
        "{\n"
        "  \"passed\": boolean,\n"
        "  \"summary\": \"concise bulleted summary of changes\",\n"
        "  \"issues\": \"markdown string detailing issues with files and lines if failed, or null if passed\"\n"
        "}\n"
        "Base your decision solely on the code diff (Zero Hallucination Policy)."
    )

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Here is the diff:\n{diff}"}
        ]
    )

    return json.loads(response.choices[0].message.content)

def has_bot_comment(pr, marker_text: str) -> bool:
    """Checks if the bot has already posted a comment with the given text."""
    for comment in pr.get_issue_comments():
        if marker_text in comment.body:
            return True
    return False

def is_large_or_infra_change(pr) -> bool:
    """Checks if the PR modifies > 30 files or changes core infrastructure."""
    files = list(pr.get_files())
    if len(files) > 30:
        return True

    infra_keywords = ["Dockerfile", ".github/workflows", "docker-compose", "schema"]
    for f in files:
        for keyword in infra_keywords:
            if keyword in f.filename:
                return True
    return False

def process_prs():
    """Main evaluation loop for processing PRs."""
    repo = get_repo()

    while True:
        # Fetch open PRs targeting main/default branch
        # Sort by oldest first for sequential dependency resolution
        prs = repo.get_pulls(state="open", base=repo.default_branch, sort="created", direction="asc")

        merged_any = False

        for pr in prs:
            if pr.draft:
                continue

            labels = [l.name.lower() for l in pr.get_labels()]
            if any(label in labels for label in ["wip", "hold", "do-not-merge", "changes-requested", "needs-human-review"]):
                continue

            # Check for merge conflicts
            if pr.mergeable_state == "dirty" or pr.mergeable is False:
                conflict_msg = "⚠️ Merge conflict detected. Please rebase with main."
                if not has_bot_comment(pr, conflict_msg):
                    pr.create_issue_comment(conflict_msg)
                    pr.add_to_labels("needs-human-review")
                continue

            # Check for large scope or infrastructure changes
            if is_large_or_infra_change(pr):
                infra_msg = "🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off."
                if not has_bot_comment(pr, infra_msg):
                    pr.create_issue_comment(infra_msg)
                    pr.add_to_labels("needs-human-review")
                continue

            # Check CI status
            last_commit = repo.get_commit(pr.head.sha)
            ci_status = check_ci_status(last_commit)

            if ci_status == "pending":
                pending_msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_bot_comment(pr, pending_msg):
                    pr.create_issue_comment(pending_msg)
                continue

            if ci_status == "failed":
                failed_msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_bot_comment(pr, failed_msg):
                    pr.create_issue_comment(failed_msg)
                    pr.add_to_labels("needs-human-review")
                continue

            if ci_status != "success":
                continue # Safety fallback

            # Automated Code Review
            diff = fetch_pr_diff(pr.url)
            evaluation = evaluate_diff_with_openai(diff)

            if not evaluation.get("passed", False):
                issues = evaluation.get("issues", "Unknown issues.")
                pr.create_issue_comment(f"Review Failed.\n\n{issues}")
                pr.add_to_labels("changes-requested")
                continue

            # Passed Review
            summary = evaluation.get("summary", "No summary provided.")
            success_msg = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary of changes:\n{summary}"

            if not has_bot_comment(pr, "✅ Autonomous Review Passed"):
                pr.create_issue_comment(success_msg)

            # Merge
            try:
                pr.merge(merge_method="squash")
                merged_any = True

                # Delete feature branch safely
                try:
                    head_repo = pr.head.repo
                    # Only delete if it's on the same repo (not a fork)
                    if head_repo.full_name == repo.full_name:
                        ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        ref.delete()
                except Exception as e:
                    print(f"Failed to delete branch {pr.head.ref}: {e}")

                break # Break out to re-fetch the queue
            except Exception as e:
                print(f"Failed to merge PR #{pr.number}: {e}")

        if not merged_any:
            break # Exit the loop if we did a full pass without merging anything

if __name__ == "__main__":
    process_prs()
