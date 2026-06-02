import os
import sys
import requests
from github import Github, GithubException
from openai import OpenAI

def get_env_vars():
    pat = os.environ.get("PAT")
    openai_key = os.environ.get("OPENAI_API_KEY")
    repo_name = os.environ.get("GITHUB_REPOSITORY")

    if not pat or not openai_key or not repo_name:
        print("Error: Missing required environment variables (PAT, OPENAI_API_KEY, GITHUB_REPOSITORY).")
        sys.exit(1)

    return pat, openai_key, repo_name

def review_pr_with_openai(client, diff_text):
    prompt = f"""
You are an expert Senior Release Automation and Code Quality AI Agent.
Analyze the following code diff for a Pull Request against these strict criteria:

1. **Security Vulnerabilities:** Look for hardcoded secrets/API keys, injection vectors, unauthenticated endpoints, or insecure package dependencies.
2. **Logic & Edge Cases:** Check for unhandled exceptions, resource/memory leaks, infinite loops, and race conditions.
3. **Architectural Alignment:** Ensure code patterns match established repository conventions. Reject over-engineered solutions or unnecessary external dependencies.
4. **Test Coverage:** Verify that new features or critical bug fixes are accompanied by appropriate unit or integration tests within the diff.

If there are any violations, output exactly "REJECT" on the first line, followed by a structural markdown detailing the exact files, lines, issues, and remediation code blocks.
If there are no critical issues, output exactly "APPROVE" on the first line, followed by a concise, bulleted summary of the changes.

Code Diff:
```diff
{diff_text}
```
"""
    try:
        response = client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {"role": "system", "content": "You are a code review agent enforcing strict quality standards."},
                {"role": "user", "content": prompt}
            ],
            temperature=0.1
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        print(f"Error querying OpenAI API: {e}")
        return None

def process_prs():
    pat, openai_key, repo_name = get_env_vars()

    g = Github(pat)
    try:
        repo = g.get_repo(repo_name)
    except GithubException as e:
        print(f"Error accessing repository: {e}")
        sys.exit(1)

    openai_client = OpenAI(api_key=openai_key)

    ignore_labels = {'wip', 'hold', 'do-not-merge', 'changes-requested', 'needs-human-review'}

    processed_prs_this_session = set()

    while True:
        # Get all open PRs targeting main
        open_prs = list(repo.get_pulls(state='open', sort='created', direction='asc', base='main'))

        merged_any = False

        for pr in open_prs:
            if pr.number in processed_prs_this_session:
                continue

            print(f"Processing PR #{pr.number}: {pr.title}")

            if pr.draft:
                print(f"Skipping PR #{pr.number} (draft).")
                processed_prs_this_session.add(pr.number)
                continue

            labels = {label.name.lower() for label in pr.get_labels()}
            if ignore_labels.intersection(labels):
                print(f"Skipping PR #{pr.number} (ignored label).")
                processed_prs_this_session.add(pr.number)
                continue

            # Check CI Status
            commits = pr.get_commits()
            if commits.totalCount == 0:
                print(f"Skipping PR #{pr.number} (no commits).")
                processed_prs_this_session.add(pr.number)
                continue

            latest_commit = commits[commits.totalCount - 1]
            check_runs = latest_commit.get_check_runs()

            ci_passed = True
            has_checks = False

            for check in check_runs:
                if check.name == "Automated PR Reviewer":
                    continue

                has_checks = True

                if check.status != "completed" or check.conclusion != "success":
                    ci_passed = False
                    break

            if not ci_passed:
                print(f"PR #{pr.number} CI checks failed or pending.")
                pr.create_issue_comment("❌ Merge blocked: CI/CD pipeline must pass completely before automated review.")
                processed_prs_this_session.add(pr.number)
                continue

            if pr.mergeable_state == 'dirty' or pr.mergeable is False:
                 print(f"PR #{pr.number} has merge conflicts.")
                 pr.create_issue_comment("⚠️ Merge conflict detected. Please rebase with main.")
                 processed_prs_this_session.add(pr.number)
                 continue

            # Check scope
            files = list(pr.get_files())
            if len(files) > 30:
                print(f"PR #{pr.number} exceeds file limit.")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                processed_prs_this_session.add(pr.number)
                continue

            infra_changes = False
            for f in files:
                lower_filename = f.filename.lower()
                if 'dockerfile' in lower_filename or '.github/workflows' in lower_filename or 'schema' in lower_filename:
                    infra_changes = True
                    break

            if infra_changes:
                print(f"PR #{pr.number} contains infrastructure changes.")
                pr.create_issue_comment("🔍 Large scope / infrastructure change detected. \nRouting to a human engineer for manual sign-off.")
                pr.add_to_labels("needs-human-review")
                processed_prs_this_session.add(pr.number)
                continue

            # Get PR diff
            diff_url = pr.diff_url
            headers = {'Authorization': f'token {pat}'}
            diff_response = requests.get(diff_url, headers=headers)

            if diff_response.status_code != 200:
                 print(f"Failed to fetch diff for PR #{pr.number}")
                 processed_prs_this_session.add(pr.number)
                 continue

            diff_text = diff_response.text

            # Review code
            review_result = review_pr_with_openai(openai_client, diff_text)
            if not review_result:
                print(f"Failed to get review from OpenAI for PR #{pr.number}")
                processed_prs_this_session.add(pr.number)
                continue

            lines = review_result.split('\n')
            decision = lines[0].strip()
            details = '\n'.join(lines[1:]).strip()

            if decision == "APPROVE":
                 print(f"PR #{pr.number} approved.")
                 pr.create_issue_comment(f"✅ Autonomous Review Passed. CI is green, and code quality meets all repo standards. Proceeding to automated merge.\n\n### Summary of Changes:\n{details}")
                 try:
                     pr.merge(merge_method='squash')
                     print(f"PR #{pr.number} merged successfully.")
                     try:
                         ref = repo.get_git_ref(f"heads/{pr.head.ref}")
                         ref.delete()
                         print(f"Branch {pr.head.ref} deleted.")
                     except Exception as e:
                         print(f"Could not delete branch {pr.head.ref} (likely from fork): {e}")
                     merged_any = True
                     print("PR merged. Breaking loop to re-fetch PRs.")
                     break
                 except Exception as e:
                     print(f"Failed to merge PR #{pr.number}: {e}")
                     processed_prs_this_session.add(pr.number)
            else:
                 print(f"PR #{pr.number} rejected.")
                 pr.create_issue_comment(f"### Review Feedback\n\n{details}")
                 pr.add_to_labels("changes-requested")
                 processed_prs_this_session.add(pr.number)

        if not merged_any:
            break

if __name__ == "__main__":
    process_prs()
