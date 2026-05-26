import os
import requests
from github import Github

def perform_openai_review(diff_text, api_key):
    """Calls OpenAI API to review the diff text."""
    if not api_key:
        print("OPENAI_API_KEY is not set. Skipping OpenAI review.")
        return None

    prompt = f"""
You are a Senior Release Automation and Code Quality AI Agent.
Analyze the following pull request diff and evaluate it against these strict criteria:
1. Security Vulnerabilities: Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
2. Logic & Edge Cases: Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
3. Architectural Alignment: Ensure code patterns match established conventions. Reject over-engineered solutions or unnecessary external dependencies.
4. Test Coverage: Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

If there are any violations, output a structured JSON response with 'status': 'reject' and 'comments': a list of detailed markdown comments specifying the exact files and lines where issues were found, and provide constructive feedback or remediation code blocks.
If there are no violations, output a structured JSON response with 'status': 'approve' and 'summary': a concise bulleted summary of the changes.

Only output valid JSON, with no backticks, no markdown wrapping, no extra text.

Diff:
{diff_text}
"""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    data = {
        "model": "gpt-4",
        "messages": [
            {"role": "system", "content": "You are a code reviewer. Output strictly valid JSON."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.0
    }
    try:
        response = requests.post("https://api.openai.com/v1/chat/completions", headers=headers, json=data)
        response.raise_for_status()
        import json
        content = response.json()["choices"][0]["message"]["content"]
        if content.startswith("```json"):
            content = content[7:]
        if content.startswith("```"):
            content = content[3:]
        if content.endswith("```"):
            content = content[:-3]
        return json.loads(content.strip())
    except Exception as e:
        print(f"Error calling OpenAI API: {e}")
        return None

def process_prs():
    github_token = os.environ.get("GITHUB_TOKEN")
    openai_api_key = os.environ.get("OPENAI_API_KEY")
    repo_name = os.environ.get("GITHUB_REPOSITORY")

    if not github_token:
        print("GITHUB_TOKEN is not set.")
        return
    if not repo_name:
        print("GITHUB_REPOSITORY is not set. Assuming test mode or running locally.")
        return

    g = Github(github_token)
    repo = g.get_repo(repo_name)

    while True:
        # 1. Retrieve all open Pull Requests targeting the main branch.
        prs = list(repo.get_pulls(state='open', base='main', sort='created', direction='asc'))
        if not prs:
            print("No open PRs to process.")
            break

        merged_any = False

        for pr in prs:
            print(f"Processing PR #{pr.number}: {pr.title}")

            # 2. Filter out PRs explicitly marked as draft or labeled with wip, hold, or do-not-merge.
            if pr.draft:
                print(f"Skipping PR #{pr.number} (Draft)")
                continue

            labels = [label.name.lower() for label in pr.get_labels()]
            skip_labels = ['wip', 'hold', 'do-not-merge']
            if any(label in skip_labels for label in labels):
                print(f"Skipping PR #{pr.number} (Has restricted label)")
                continue

            # Check Scope Limit
            files = pr.get_files()
            file_count = files.totalCount
            is_infra_change = False
            for f in files:
                fname = f.filename.lower()
                if 'dockerfile' in fname or '.github/workflows' in fname or 'schema' in fname:
                    is_infra_change = True
                    break

            if file_count > 30 or is_infra_change:
                comment_body = "🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off."
                pr.create_issue_comment(comment_body)
                print(f"Skipped PR #{pr.number} due to scope limit or infrastructure changes.")
                # We skip processing this PR in the future since it shouldn't be automatically merged
                # To prevent commenting repeatedly, we might want to label it. For now, let's just label it to skip it next time.
                try:
                    pr.add_to_labels("needs-human-review")
                except:
                    pass
                continue

            # Check Merge Conflicts
            if pr.mergeable is False:
                pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                print(f"Skipped PR #{pr.number} due to merge conflicts.")
                try:
                    pr.add_to_labels("needs-human-review")
                except:
                    pass
                continue

            # 3. Continuous Integration (CI) Verification
            commits = pr.get_commits()
            if commits.totalCount == 0:
                print(f"Skipped PR #{pr.number} due to no commits.")
                continue

            last_commit = commits[commits.totalCount - 1]
            check_runs = list(last_commit.get_check_runs())
            statuses = list(last_commit.get_statuses())

            ci_passed = True
            has_checks = False

            for run in check_runs:
                has_checks = True
                if run.status != "completed" or run.conclusion != "success":
                    ci_passed = False
                    break

            for status in statuses:
                has_checks = True
                if status.state != "success":
                    ci_passed = False
                    break

            if not ci_passed:
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                print(f"Skipped PR #{pr.number} due to failing or pending CI.")
                # Don't label as needs-human-review here because CI might still be running and could pass later,
                # but if we exit the loop, we will just evaluate it again. But if we comment every time, it's noisy.
                # Ideally we check if we already commented. For simplicity, we just continue.
                continue

            # 4. Automated Code Review
            # Use API URL instead of diff_url to fetch diff for private repos
            headers = {
                'Authorization': f'token {github_token}',
                'Accept': 'application/vnd.github.v3.diff'
            } if github_token else {'Accept': 'application/vnd.github.v3.diff'}

            diff_response = requests.get(pr.url, headers=headers)
            if diff_response.status_code != 200:
                print(f"Failed to fetch diff for PR #{pr.number}")
                continue
            diff_text = diff_response.text

            review_result = perform_openai_review(diff_text, openai_api_key)

            if not review_result:
                 print("Review result was empty or API call failed. Skipping to avoid bad merges.")
                 continue

            # 5. Decision Matrix & Execution
            if review_result.get("status") == "approve":
                summary = review_result.get("summary", "Automated code review passed.")
                if isinstance(summary, list):
                    summary = "\n- ".join([""] + summary)

                pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\nSummary:\n{summary}")

                try:
                    pr.merge(merge_method="squash")
                    # Delete branch if possible
                    head_repo = pr.head.repo
                    if head_repo.full_name == repo.full_name:
                        try:
                            ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                            ref.delete()
                        except Exception as e:
                            print(f"Failed to delete branch {pr.head.ref}: {e}")
                    merged_any = True
                except Exception as e:
                    print(f"Failed to merge PR #{pr.number}: {e}")

                print("Merged a PR. Breaking to re-evaluate remaining PRs.")
                break

            else:
                comments = review_result.get("comments", "Code quality issues found.")
                if isinstance(comments, list):
                    comments_text = "\n\n".join(comments)
                else:
                    comments_text = str(comments)

                pr.create_issue_comment(f"Automated Code Review Failed:\n\n{comments_text}")
                try:
                    pr.add_to_labels("needs-human-review")
                except:
                    pass
                print(f"Rejected PR #{pr.number} due to code quality issues.")

        # If we didn't merge any PR in this pass, we are done
        if not merged_any:
            break

if __name__ == "__main__":
    process_prs()
