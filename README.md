# Sub-Agent-1

## Project workspace storage

Generated project files are stored in Cloudflare R2, not committed to this worker repository.

- Worker code, GitHub Actions workflows, and task execution state remain in this repository.
- Project files are restored from and published to R2 at `projects/{project_id}/workspace/`.
- The R2 workspace uses a content-addressed object layout and a manifest published last. A failed upload therefore cannot publish a partially written workspace snapshot.
- Each GitHub Actions relay restores the same project workspace before planning, building, recovery, coherence checks, or end-to-end verification.
- Worker Git commits are restricted to `state.json` and `state/`; generated project deliverables are outside the checkout in the runner temporary directory.

### Required GitHub Actions secrets

Create a private R2 bucket, then create an R2 S3 API token with Object Read & Write access limited to that bucket. Add these repository Actions secrets in **Settings → Secrets and variables → Actions**:

| Secret | Value |
|---|---|
| `R2_ACCOUNT_ID` | Cloudflare account ID (32-character hex ID) |
| `R2_ACCESS_KEY_ID` | R2 S3 access key ID |
| `R2_SECRET_ACCESS_KEY` | R2 S3 secret access key |
| `R2_BUCKET_NAME` | Existing R2 bucket name |

The workflow sets `R2_PREFIX=projects`. Do not put R2 credentials in task payloads, project files, or repository files.

### Project identity

Main-Boss accepts an optional `project_id` input. Reuse the same opaque ID when submitting another task for the same project. If omitted, Main-Boss uses the new task UUID as the project ID, creating an isolated workspace for that task.

The future authenticated application/backend must derive the project ID from the authenticated user's project record. It must not trust a client-selected ID as proof of ownership. The current Main-Boss workflow is a development intake path, not a multi-tenant authorization layer.
The current worker uses one writer per project at a time. Do not dispatch the same project ID concurrently to multiple worker repositories; cross-agent locking/conditional manifest updates are not implemented yet.

### Workspace safety and limits

- Reject absolute paths, traversal, symlinks, and file/directory path collisions.
- Reject environment secrets, credential files, and private-key formats. Safe templates such as `.env.example` are allowed.
- Maximum file size: 25 MiB.
- Maximum total workspace size: 250 MiB.
- Maximum files per workspace: 10,000.
- Content hashes are verified when restoring files.
- The manifest is updated only after all new content objects have uploaded successfully.
- Superseded content-addressed objects are cleaned up after the new manifest is committed.

Task execution state and audit history remain in the worker repository for now. Moving task state to a database is a separate backend integration milestone.

### Validation

The R2 adapter tests use a fake S3-compatible client. They validate restore/publish round trips, manifest integrity, project isolation, traversal and symlink rejection, secret-file rejection, file deletion, and path-conflict handling. They do not contact a live Cloudflare account or consume LLM credits.

Run locally:

```bash
python -m py_compile worker_loop.py r2_workspace.py
python -m unittest discover -s tests -v
```
