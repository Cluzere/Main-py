# Clouzer GitHub Plugin — Parity Audit

**Reference inventory:** 89 GitHub operations exposed by the ChatGPT GitHub connector in this audit session.  
**Clouzer catalog:** 110 unique operations after this branch's changes (101 extended workspace operations + 9 base account/file operations).  
**Working branch:** `feat/github-parity-audit-20261227`  
**Pull request:** #58 — https://github.com/Cluzere/Main-py/pull/58

## Scope and honest parity boundary

This maps every ChatGPT connector operation to the Clouzer operation that provides the closest equivalent. "Equivalent" means same user-facing capability, not identical OAuth scopes, response envelope, or connector runtime. Clouzer uses a per-Discord-user GitHub App installation token; it cannot impersonate the user's personal GitHub OAuth session.

## Operation-by-operation mapping

| ChatGPT connector operation | Clouzer equivalent / limitation |
|---|---|
| `add_comment_to_issue` | github_comment_issue — equivalent |
| `add_issue_assignees` | github_add_issue_assignees — equivalent |
| `add_issue_labels` | github_add_issue_labels — equivalent |
| `add_reaction_to_issue_comment` | github_add_reaction_to_issue_comment — equivalent |
| `add_reaction_to_pr` | github_add_reaction_to_pr — equivalent |
| `add_reaction_to_pr_review_comment` | github_add_reaction_to_pr_review_comment — equivalent |
| `add_review_to_pr` | github_create_pull_request_review — equivalent |
| `compare_commits` | github_compare_commits — equivalent |
| `convert_pull_request_to_draft` | github_convert_pull_request_to_draft — equivalent |
| `create_blob` | github_create_blob — equivalent |
| `create_branch` | github_create_branch — equivalent |
| `create_commit` | github_create_commit — equivalent |
| `create_file` | github_create_file — equivalent |
| `create_issue` | github_create_issue — equivalent |
| `create_pull_request` | github_create_pull_request — equivalent |
| `create_tree` | github_create_tree — equivalent |
| `delete_file` | github_delete_file — equivalent |
| `dismiss_pull_request_review` | github_dismiss_pull_request_review — equivalent |
| `download_user_content` | github_download_user_content — GitHub attachment/private-image hosts, validated source PR/issue, safe redirects, 1 MB bound |
| `download_workflow_artifact` | github_download_workflow_artifact — bounded ZIP/text extraction, binary metadata + temporary URL |
| `enable_auto_merge` | github_enable_auto_merge — equivalent GraphQL mutation |
| `fetch` | github_fetch — allowlisted api.github.com/raw.githubusercontent.com GET only |
| `fetch_blob` | github_fetch_blob — equivalent |
| `fetch_commit` | github_get_commit — equivalent |
| `fetch_commit_workflow_runs` | github_fetch_commit_workflow_runs — equivalent |
| `fetch_file` | github_read_file + github_read_file_segment — full verified chunk read plus explicit partial offsets; no direct line-range parameters |
| `fetch_issue` | github_get_issue — equivalent |
| `fetch_issue_comments` | github_fetch_issue_comments — equivalent |
| `fetch_pr` | github_get_pull_request — equivalent |
| `fetch_pr_comments` | github_fetch_pr_comments — equivalent |
| `fetch_pr_file_patch` | github_fetch_pr_file_patch — equivalent |
| `fetch_pr_patch` | github_fetch_pr_patch — equivalent |
| `fetch_workflow_job_logs` | github_get_workflow_job_logs — bounded log extraction |
| `fetch_workflow_job_steps` | github_fetch_workflow_job_steps — equivalent |
| `fetch_workflow_run_artifacts` | github_list_workflow_artifacts — equivalent |
| `fetch_workflow_run_jobs` | github_list_workflow_jobs — equivalent |
| `get_commit_combined_status` | github_get_combined_status — equivalent |
| `get_issue_comment_reactions` | github_get_issue_comment_reactions — equivalent |
| `get_pr_diff` | github_get_pr_diff — diff output; patch variant separate |
| `get_pr_info` | github_get_pull_request — equivalent |
| `get_pr_reactions` | github_get_pr_reactions — equivalent |
| `get_pr_review_comment_reactions` | github_get_pr_review_comment_reactions — equivalent |
| `get_profile` | github_get_profile — public profile lookup |
| `get_repo` | github_get_repository — equivalent |
| `get_repo_collaborator_permission` | github_get_repo_collaborator_permission — equivalent |
| `get_user_login` | github_get_user_login — current Discord user's linked installation account |
| `get_users_recent_prs_in_repo` | github_get_users_recent_prs_in_repo — repository recent PR listing |
| `label_pr` | github_add_issue_labels — equivalent label operation |
| `list_installations` | Not exposed to ordinary users — would reveal all Clouzer App installations across Discord users |
| `list_installed_accounts` | Not exposed to ordinary users — same cross-user installation privacy boundary |
| `list_pr_changed_filenames` | github_get_pull_request_files — includes filenames and patch metadata |
| `list_pull_request_review_threads` | github_list_pull_request_review_threads — GraphQL equivalent |
| `list_pull_request_reviews` | github_list_pull_request_reviews — equivalent |
| `list_recent_issues` | github_list_recent_issues — repository-scoped |
| `list_repositories` | github_list_repositories — per-user installation pagination |
| `list_repositories_by_affiliation` | No exact equivalent — requires GitHub OAuth user affiliation context, not an installation token |
| `list_repositories_by_installation` | github_list_repositories_by_installation — scoped to current Discord user's installation |
| `list_user_org_memberships` | No exact equivalent — private membership requires GitHub OAuth user token |
| `list_user_orgs` | github_list_user_orgs — public organization list only |
| `lock_issue_conversation` | github_lock_issue_conversation — equivalent |
| `mark_pull_request_ready_for_review` | github_mark_pull_request_ready_for_review — equivalent |
| `merge_pull_request` | github_merge_pull_request — approval-gated |
| `remove_issue_assignees` | github_remove_issue_assignees — equivalent |
| `remove_issue_label` | github_remove_issue_label — equivalent |
| `remove_pull_request_reviewers` | github_remove_pull_request_reviewers — equivalent |
| `remove_reaction_from_issue_comment` | github_remove_reaction_from_issue_comment — equivalent |
| `remove_reaction_from_pr` | github_remove_reaction_from_pr — equivalent |
| `remove_reaction_from_pr_review_comment` | github_remove_reaction_from_pr_review_comment — equivalent |
| `reply_to_review_comment` | github_reply_to_review_comment — equivalent |
| `request_pull_request_reviewers` | github_request_pull_request_reviewers — equivalent |
| `rerun_failed_workflow_run_jobs` | github_rerun_failed_workflow_run — equivalent |
| `rerun_workflow_job` | github_rerun_workflow_job — equivalent |
| `resolve_review_thread` | github_resolve_review_thread — equivalent GraphQL mutation |
| `search` | Specialized search tools — repositories, code, branches, commits, issues and PRs |
| `search_branches` | github_search_branches — equivalent |
| `search_commits` | github_search_commits — equivalent |
| `search_installed_repositories_streaming` | github_search_installed_repositories_streaming — per-user installation cursor |
| `search_installed_repositories_v2` | github_search_installed_repositories_v2 — per-user installation pagination |
| `search_issues` | github_search_issues — equivalent |
| `search_prs` | github_search_pull_requests — equivalent |
| `search_repositories` | github_search_repositories — equivalent |
| `unlock_issue_conversation` | github_unlock_issue_conversation — equivalent |
| `unresolve_review_thread` | github_unresolve_review_thread — equivalent GraphQL mutation |
| `update_file` | github_update_file — current blob SHA + working branch |
| `update_issue` | github_update_issue — equivalent |
| `update_issue_comment` | github_update_issue_comment — equivalent |
| `update_pull_request` | github_update_pull_request — equivalent |
| `update_ref` | github_update_ref — default-branch movement blocked |
| `update_review_comment` | github_update_review_comment — equivalent |

## Safety and limits

- Writes are classified separately and routed through the existing per-user plugin permission policy plus one-shot Discord DM approval.
- File create/update operations require a non-default working branch and current blob SHA. Default-branch deletion and ref movement are blocked. Workflow file writes request the GitHub App `workflows:write` permission.
- Git Data API blob/tree/commit creation is exposed; moving a ref is guarded against the repository default branch.
- Actions support includes workflow listing, dispatch, run polling, job/step/log inspection, artifact listing/download, and reruns. Artifact ZIP extraction is bounded; text files are previewed and binary files are returned as metadata plus a temporary URL.
- Generic fetch is GET-only and restricted to HTTPS GitHub hosts/routes. Redirects and arbitrary hosts are rejected.
- User attachment download validates the source PR/issue, follows only allowlisted GitHub-owned redirects, and is capped at 1 MB.
- Verified file reads use sequential chunks, stable blob SHA, exact offset/length checks and EOF verification. Full-reader ceiling is 1,500,000 characters; default model-context budget is 700,000 characters and is separately configurable up to 1,500,000. Larger files can be inspected through explicit verified segments without claiming full-file completion.
- The old 450,000-character ceiling is removed. A 504,730-character master-memory-sized file is covered by regression tests.
- Global installation enumeration is intentionally withheld from ordinary Discord users because it would expose other users' connected accounts. Private organization memberships and repository affiliation filters require user OAuth context and are not falsely claimed as supported.

## Validation

- GitHub Actions: Plugin Platform Tests, Clouzer Runtime Syntax, and GitHub Finalization Regression Tests.
- Regression coverage includes catalog uniqueness, write classification, Git Data schemas, default-branch protection, PR diff parsing, GraphQL review-thread operations, bounded artifact extraction, allowlisted fetch, installed-repository filtering, and full reads above 450,000 characters.
- CI status must be checked against the latest PR head SHA before merge. This audit does not authorize merging or deployment.
