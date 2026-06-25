import os
import json
import requests
from github import Github
from openai import OpenAI

def get_repo():
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("PAT")
    repo_name = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo_name:
        raise ValueError("Missing required environment variables for GitHub auth.")
    g = Github(token)
    return g.get_repo(repo_name)

def fetch_diff(pr):
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("PAT")
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(pr.url, headers=headers)
    response.raise_for_status()
    return response.text

def check_ci_status(last_commit):
    status = last_commit.get_combined_status()
    if status.state == "pending":
        return "pending"
    if status.state == "failure":
        return "failure"

    check_runs = list(last_commit.get_check_runs())
    if not check_runs and status.state != "success":
        return "pending"

    for run in check_runs:
        if "Automated PR Reviewer" in run.name or "pr-reviewer" in run.name:
            continue
        if run.status != "completed":
            return "pending"
        if run.conclusion in ["failure", "timed_out", "action_required", "cancelled", "stale"]:
            return "failure"
        if run.conclusion == "skipped":
            return "failure" # as per instructions, skipped blocks merge.

    return "success"

def has_bot_commented(pr, text):
    for comment in pr.get_issue_comments():
        if text in comment.body:
            return True
    return False

def analyze_diff(diff_text):
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    system_prompt = (
        "You are a Senior Release Automation and Code Quality AI Agent. "
        "Review the following code diff. "
        "Strict quality criteria:\n"
        "1. Security Vulnerabilities: Look for hardcoded secrets, injection vectors, unauthenticated endpoints, insecure dependencies.\n"
        "2. Logic & Edge Cases: unhandled exceptions, memory leaks, infinite loops, race conditions.\n"
        "3. Architectural Alignment: Match established conventions. Reject over-engineered solutions.\n"
        "4. Test Coverage: Verify new features/fixes are accompanied by tests.\n"
        "Zero Hallucination Policy: Do not invent linting rules or security vulnerabilities. Base every rejection on concrete lines of code.\n"
        "Always output raw JSON. "
        "The JSON must have the following structure:\n"
        "{\n"
        "  \"approved\": boolean,\n"
        "  \"summary\": \"bulleted markdown summary of changes if approved\",\n"
        "  \"issues\": \"structural markdown detailing exact files and lines where issues were found, with feedback/remediation if rejected\"\n"
        "}"
    )

    response = client.chat.completions.create(
        model="gpt-4-1106-preview",
        response_format={ "type": "json_object" },
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Here is the diff:\n\n{diff_text}"}
        ]
    )

    return json.loads(response.choices[0].message.content)

def main():
    repo = get_repo()

    while True:
        print("Fetching open PRs...")
        prs = repo.get_pulls(state="open", sort="created", direction="asc", base="main")

        merged_any = False

        for pr in prs:
            labels = [l.name for l in pr.get_labels()]
            if pr.draft or any(l in labels for l in ["wip", "hold", "do-not-merge", "changes-requested", "needs-human-review"]):
                continue

            print(f"Evaluating PR #{pr.number}: {pr.title}")

            # Check merge conflicts
            if pr.mergeable_state == "dirty" or pr.mergeable is False:
                pr.add_to_labels("needs-human-review")
                msg = "⚠️ Merge conflict detected. Please rebase with main."
                if not has_bot_commented(pr, msg):
                    pr.create_issue_comment(msg)
                continue

            # Check scope
            files = list(pr.get_files())
            large_scope = len(files) > 30
            infra_change = any(any(x in f.filename for x in ["Dockerfile", ".github/workflows", "schema"]) for f in files)

            if large_scope or infra_change:
                pr.add_to_labels("needs-human-review")
                msg = "🔍 Large scope / infrastructure change detected. Routing to a human engineer for manual sign-off."
                if not has_bot_commented(pr, msg):
                    pr.create_issue_comment(msg)
                continue

            # Check CI
            commits = list(pr.get_commits())
            if not commits:
                continue
            last_commit = commits[-1]
            ci_status = check_ci_status(last_commit)

            if ci_status in ["pending", "failure"]:
                pr.add_to_labels("needs-human-review")
                msg = "❌ Merge blocked: CI/CD pipeline must pass completely before automated review."
                if not has_bot_commented(pr, msg):
                    pr.create_issue_comment(msg)
                continue

            # CI is green. Fetch diff and analyze.
            diff_text = fetch_diff(pr)
            if not diff_text.strip():
                print(f"PR #{pr.number} has empty diff, skipping.")
                continue

            analysis = analyze_diff(diff_text)

            if analysis.get("approved"):
                summary = analysis.get("summary", "No summary provided.")
                msg = f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n{summary}"
                pr.create_issue_comment(msg)
                pr.merge(merge_method="squash")

                # Try to delete branch safely
                if pr.head.repo.full_name == repo.full_name:
                    try:
                        head_ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                        head_ref.delete()
                    except Exception as e:
                        print(f"Failed to delete branch {pr.head.ref}: {e}")

                merged_any = True
                break # Break out to re-fetch queue sequentially
            else:
                issues = analysis.get("issues", "Issues found but no details provided.")
                pr.create_issue_comment(issues)
                pr.add_to_labels("changes-requested")

        if not merged_any:
            break

if __name__ == "__main__":
    main()