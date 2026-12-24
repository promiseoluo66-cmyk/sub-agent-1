# Sub-Agent-1

## Worker and project storage

This repository contains the worker source code and its GitHub Actions workflows. It does **not** store durable task execution state or generated project files in Git.

- Worker code and workflow definitions remain in this repository.
- Durable task checkpoints and audit history are stored in the private Backblaze B2 bucket under `projects/{project_id}/state/`.
- Generated project files are stored separately under `projects/{project_id}/workspace/`.
- Each GitHub Actions relay loads its task checkpoint from B2 and restores the project workspace from B2 before continuing.
- Local `state.json` and `state/` files may be written during a runner execution for diagnostics/compatibility, but they are ignored by Git and are never used as recovery sources. B2 is authoritative.
- The worker does not commit runtime state to GitHub.

## Backblaze B2 configuration

The configured bucket is private:

| Setting | Value |
|---|---|
| Bucket | `mainboss-workspaces` |
| Region | `us-east-005` |
| S3 endpoint | `https://s3.us-east-005.backblazeb2.com` |
| Object prefix | `projects` |

Add these repository Actions secrets in **Settings → Secrets and variables → Actions**:

| Secret | Value |
|---|---|
| `B2_ACCESS_KEY_ID` | Backblaze application key ID |
| `B2_SECRET_ACCESS_KEY` | Backblaze application key |

The workflow supplies the non-secret endpoint, bucket, region, and prefix. The application key must be restricted to the `mainboss-workspaces` bucket with Read and Write access. Do not put credentials in task payloads, project files, repository files, or workflow YAML.

### Checkpoint layout

- Immutable task snapshots: `projects/{project_id}/state/tasks/{task_id}/snapshots/{sha256}.json`
- Per-task current pointer: `projects/{project_id}/state/tasks/{task_id}/current.json`
- Project current pointer: `projects/{project_id}/state/current.json`

A snapshot is uploaded and verified before its pointers are updated. The worker validates the task/project identity and snapshot SHA-256 digest when loading. `continue_loop` and `resume_blocked` load the requested task directly from B2; they do not fall back to Git-tracked or runner-local state.

### Project identity

Main-Boss accepts an optional `project_id` input. Reuse the same opaque ID when submitting another task for the same project. If omitted, Main-Boss uses the new task UUID as the project ID, creating an isolated workspace for that task.

The future authenticated application/backend must derive the project ID from the authenticated user's project record. It must not trust a client-selected ID as proof of ownership. The current Main-Boss workflow is a development intake path, not a multi-tenant authorization layer.

The current worker uses one writer per project at a time. Do not dispatch the same project ID concurrently to multiple worker repositories; cross-agent locking/conditional manifest updates are not implemented yet.

## Workspace safety and limits

- Reject absolute paths, traversal, symlinks, and file/directory path collisions.
- Reject environment secrets, credential files, and private-key formats. Safe templates such as `.env.example` are allowed.
- Maximum file size: 25 MiB.
- Maximum total workspace size: 250 MiB.
- Maximum files per workspace: 10,000.
- Content hashes are verified when restoring files.
- The manifest is updated only after all new content objects have uploaded successfully.
- Superseded content-addressed objects are cleaned up after the new manifest is committed.

## Validation

Unit tests cover checkpoint integrity, project/task isolation, recovery reconciliation, and workspace safety. The B2 cross-run smoke workflow also verifies that a checkpoint written in one GitHub Actions run can be recovered in a separate run, including completed/pending steps, history, and budgets. The live cross-run test uses isolated smoke-test object keys and deletes them after verification.

Run locally:

```bash
python -m py_compile worker_loop.py b2_task_state.py b2_workspace.py
python -m unittest discover -s tests -v
```
