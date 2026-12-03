# Evidence format v1

Start with the complete [example manifest](../shipreceipt/example/evidence.json). An evidence bundle consists of its UTF-8 JSON manifest and the specific byte files it names. Use `check --evidence FILE --out NEW_DIR` to replay a bundle offline.

## Fields

| Field | Meaning |
| --- | --- |
| `schema_version`, `repository` | Integer `1` and a GitHub-style `owner/repository` name. |
| `target.sha`, `target.tree` | Intended commit and its tree object ID. Supply full 40- or 64-hex Git IDs offline. The GitHub.com adapter accepts 40-hex SHA-1 IDs. |
| `local.sha`, `local.tree`, `local.dirty` | Locally observed commit, tree and Git worktree cleanliness. `dirty` is boolean or null. |
| `main.sha`, `main.tree` | Observed tip of the remote branch literally named `main` and its committed tree. |
| `expected_tag` | Intended tag name, supplied by the operator. |
| `tag.name`, `tag.kind`, `tag.object_sha`, `tag.commit_sha` | Observed name, `annotated` or `lightweight`, the referenced object's ID, and the final peeled commit. A lightweight tag directly names that commit. |
| `ci.workflow`, `ci.runs[]` | Group of runs for one workflow in the same repository. Each row supplies integer `id`, `run_number`, `run_attempt`, full `head_sha`, `status`, and `conclusion`. Pending conclusions may be null. |
| `expected_assets[]` | Each expected release basename `name` and separate local build `file`, relative to the evidence directory. |
| `release.tag_name`, `draft`, `published_at` | Name, draft flag and timezone-aware publication timestamp from the observed release. |
| `release.assets[]` | For each selected uploaded asset, integer `id`, exact `name`, published byte `size`, `digest` prefixed with `sha256:`, and relative path `file` to the downloaded copy. |
| `collected_at`, `collection_notes` | Optional timezone-aware capture time and short notes about unavailable sources. |

Missing evidence groups or fields may be null or absent. Use `release.assets: null` for an unavailable inventory. An empty observed inventory asserts that it contains no matching asset. Zero selected assets cannot produce an asset pass. Local paths use forward slashes within the bundle. Symbolic links, parent traversal, absolute paths, special files and Windows device names are rejected. Both byte sources must be regular, independent files. Entries in the offline manifest are assertions made by its provider; the checker measures the actual named files itself.

## Reading GitHub evidence

The collector invokes `gh api --hostname github.com --method GET`. The paths below sit under `repos/OWNER/REPO/`. No field in a response supplies a download URL to execute. GitHub CLI handles GitHub's own asset transport redirects. Use an existing GitHub CLI login with repository contents and Actions read access where required. The command never prompts for credentials.

| Observation | GitHub REST resource |
| --- | --- |
| Target and remote main tree | `git/commits/{target}`, `branches/main` |
| Tag object and peeled commit | `git/ref/tags/{tag}`, then `git/tags/{sha}` for each annotated object |
| Workflow history | `actions/workflows/{workflow}/runs?head_sha={target}&per_page=100`; check the workflow path, repository, SHA, run number and attempt |
| Release and selected bytes | `releases/tags/{tag}`, then `releases/assets/{id}` with `Accept: application/octet-stream` |

The tool records observations from successive read requests. A release or branch may change during or after a collection. CI represents only the selected workflow at the exact target commit. Asset equality establishes equality with the expected local file; the relationship between that build and its source needs separate provenance.

[GitHub CLI API](https://cli.github.com/manual/gh_api) · [Git refs](https://docs.github.com/en/rest/git/refs) · [Workflow runs](https://docs.github.com/en/rest/actions/workflow-runs#list-workflow-runs-for-a-workflow) · [Release asset bytes](https://docs.github.com/en/rest/releases/assets#get-a-release-asset)

## Scope and limits

- Offline manifests are capped at 1 MiB, 500 CI records, and 100 assets per list. The checker reads at most 64 MiB per file and 256 MiB of asset bytes per run. An over-limit file yields incomplete evidence.
- Live collection supports up to 8 distinct portable ASCII asset basenames and 8 annotated tag objects. One asset copy is capped at 32 MiB and all copies at 128 MiB. API metadata is capped at 4 MiB per response. A truncated workflow history remains unknown. Each request has a 15-second deadline and the network collection has a 75-second budget.
- Local inspection uses `git rev-parse`, `git config`, `git ls-files` and porcelain `git status`, with optional index locks disabled. Ignored files are outside the Git worktree check. An apparently clean checkout with an opaque index flag or a submodule has unknown cleanliness. Configured clean filters also leave cleanliness unknown. Each command has an 8-second timeout and a 4 MiB output limit.
- The JSON report lists five checks in a stable order. Each includes `status`, `summary`, `proof` and `next_action`. Expand **Evidence** in HTML to see the same proof. A saved report is a point-in-time record.
