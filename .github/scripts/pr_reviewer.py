import os
import time
import json
import requests
from github import Github
from openai import OpenAI

# Labels & Constants
NEEDS_HUMAN_REVIEW_LABEL = "needs-human-review"
IGNORE_LABELS = ["wip", "hold", "do-not-merge", "changes-requested", NEEDS_HUMAN_REVIEW_LABEL]

# Authentication / Initialization
github_token = os.environ.get("PAT") or os.environ.get("GITHUB_TOKEN")
openai_api_key = os.environ.get("OPENAI_API_KEY")
repo_name = os.environ.get("GITHUB_REPOSITORY")

# In production this would require the tokens, but we leave it flexible for testing.
g = Github(github_token)
client = OpenAI(api_key=openai_api_key)

def check_ci_status(repo, pr):
    """
    Verify the CI status checks for the latest commit on the PR.
    Returns True if all checks are successful, False if pending/failed/skipped.
    Excludes the automated PR reviewer action itself.
    """
    commit = repo.get_commit(pr.head.sha)

    # Check both commit statuses and check runs
    statuses = commit.get_statuses()
    check_runs = commit.get_check_runs()

    # If no checks are present, we might want to fail or succeed depending on policy.
    # We will assume CI is required, but if there's literally no check runs/statuses,
    # we'll let it pass or fail if required checks aren't met.

    has_failed_or_pending = False

    for status in statuses:
        if "Automated PR Reviewer" in status.context or "pr-reviewer" in status.context.lower():
            continue
        if status.state in ["pending", "failure", "error"]:
            has_failed_or_pending = True
            break

    if not has_failed_or_pending:
        for run in check_runs:
            if "Automated PR Reviewer" in run.name or "pr-reviewer" in run.name.lower():
                continue
            if run.status in ["queued", "in_progress"]:
                has_failed_or_pending = True
                break
            if run.conclusion in ["failure", "cancelled", "skipped", "action_required", "timed_out"]:
                has_failed_or_pending = True
                break

    return not has_failed_or_pending

def check_scope_and_conflicts(pr):
    """
    Checks if a PR is too large (>30 files), modifies core infrastructure,
    or has merge conflicts.
    Returns (True, reason) if it should be blocked, (False, "") otherwise.
    """
    if pr.mergeable_state == "dirty" or pr.mergeable is False:
        return True, "⚠️ Merge conflict detected. Please rebase with main."

    files = pr.get_files()
    if files.totalCount > 30:
        return True, "🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off."

    core_infrastructure_keywords = ["dockerfile", ".github/workflows", "schema"]
    for file in files:
        filename = file.filename.lower()
        if any(keyword in filename for keyword in core_infrastructure_keywords):
            return True, "🔍 Large scope / infrastructure change detected.\nRouting to a human engineer for manual sign-off."

    return False, ""

def get_open_prs(repo):
    """
    Retrieve open PRs targeting main (or default branch), filtered and sorted chronologically.
    """
    # Fetch all open pull requests targeting the default branch
    base_branch = repo.default_branch
    prs = repo.get_pulls(state="open", sort="created", direction="asc", base=base_branch)

    filtered_prs = []
    for pr in prs:
        # Ignore draft PRs
        if pr.draft:
            continue

        # Ignore PRs with specific labels
        labels = [label.name.lower() for label in pr.get_labels()]
        if any(ignore_label in labels for ignore_label in IGNORE_LABELS):
            continue

        filtered_prs.append(pr)

    return filtered_prs

def get_pr_diff(pr):
    """
    Securely fetch PR diff by making an authenticated request.
    """
    url = pr.url
    headers = {
        "Authorization": f"token {github_token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(url, headers=headers)
    if response.status_code == 200:
        return response.text
    return None

def analyze_code_with_openai(diff_text):
    """
    Analyze the diff files of the PR against strict quality criteria using OpenAI.
    """
    system_prompt = (
        "You are a Senior Release Automation and Code Quality AI Agent. "
        "Review the provided PR diff. "
        "Your criteria:\n"
        "1. Security Vulnerabilities: Look for hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies.\n"
        "2. Logic & Edge Cases: unhandled exceptions, resource leaks, infinite loops, race conditions.\n"
        "3. Architectural Alignment: matches conventions, no over-engineered solutions.\n"
        "4. Test Coverage: new features/fixes must have tests in the diff.\n\n"
        "Zero Hallucination Policy: Do not invent rules. Base rejection strictly on the diff.\n\n"
        "Always output raw JSON with this exact schema:\n"
        "{\n"
        '  "approved": true/false,\n'
        '  "summary": "concise bulleted summary of changes (if approved)",\n'
        '  "issues": "structural markdown detailing exact files/lines and constructive feedback (if rejected)"\n'
        "}"
    )

    try:
        response = client.chat.completions.create(
            model="gpt-4-1106-preview",
            response_format={ "type": "json_object" },
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Here is the diff to review:\n\n{diff_text}"}
            ],
            temperature=0.0
        )
        return json.loads(response.choices[0].message.content)
    except json.JSONDecodeError:
        return {
            "approved": False,
            "issues": "Failed to parse AI response into JSON. Manual review required."
        }
    except Exception as e:
        return {
            "approved": False,
            "issues": f"Failed to contact OpenAI API. Needs human review. Error: {str(e)}"
        }

def process_queue():
    if not repo_name:
        print("GITHUB_REPOSITORY env var missing.")
        return

    repo = g.get_repo(repo_name)

    while True:
        open_prs = get_open_prs(repo)
        if not open_prs:
            print("No open PRs to process. Exiting.")
            break

        merged_any = False

        for pr in open_prs:
            print(f"Evaluating PR #{pr.number}: {pr.title}")

            # Check CI Status
            if not check_ci_status(repo, pr):
                print(f"PR #{pr.number} CI blocked.")
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                pr.add_to_labels(NEEDS_HUMAN_REVIEW_LABEL)
                continue

            # Check Scope and Conflicts
            blocked, reason = check_scope_and_conflicts(pr)
            if blocked:
                print(f"PR #{pr.number} blocked by scope/conflict: {reason}")
                pr.create_issue_comment(reason)
                pr.add_to_labels(NEEDS_HUMAN_REVIEW_LABEL)
                continue

            # Fetch Diff
            diff_text = get_pr_diff(pr)
            if not diff_text:
                print(f"PR #{pr.number} diff fetch failed.")
                pr.create_issue_comment("⚠️ Could not securely fetch the PR diff. Needs human review.")
                pr.add_to_labels(NEEDS_HUMAN_REVIEW_LABEL)
                continue

            # Analyze with OpenAI
            analysis = analyze_code_with_openai(diff_text)

            if analysis.get("approved"):
                summary = analysis.get("summary", "No summary provided.")
                comment = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes:\n{summary}"
                pr.create_issue_comment(comment)

                # Merge the PR
                try:
                    pr.merge(merge_method="squash")
                    print(f"Merged PR #{pr.number}.")
                    merged_any = True

                    # Delete the branch if it's on the base repository
                    head_repo = pr.head.repo
                    if head_repo and head_repo.full_name == repo.full_name:
                        try:
                            ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                            ref.delete()
                            print(f"Deleted branch {pr.head.ref}.")
                        except Exception as e:
                            print(f"Failed to delete branch {pr.head.ref}: {e}")

                    # Break loop to re-fetch queue
                    break
                except Exception as e:
                    print(f"Merge failed for PR #{pr.number}: {e}")
                    pr.create_issue_comment("⚠️ Automated merge failed. Please check branch protection rules.")
                    pr.add_to_labels(NEEDS_HUMAN_REVIEW_LABEL)
            else:
                issues = analysis.get("issues", "Quality standards not met. Needs human review.")
                pr.create_issue_comment(issues)
                pr.add_to_labels(NEEDS_HUMAN_REVIEW_LABEL)
                print(f"PR #{pr.number} review failed. Added comments and label.")

        # If we didn't merge anything in this pass, the queue is fully processed
        if not merged_any:
            break


if __name__ == "__main__":
    process_queue()
