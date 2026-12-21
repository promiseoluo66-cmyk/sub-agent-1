import hashlib
import io
import json
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from b2_workspace import B2Workspace, WorkspaceError, is_reserved_workspace_path, migrate_legacy_checkout, requires_legacy_migration, validate_workspace_changes
from runtime_budget import RuntimeBudgetExpired


class MissingObject(Exception):
    def __init__(self):
        self.response = {"Error": {"Code": "NoSuchKey"}, "ResponseMetadata": {"HTTPStatusCode": 404}}


class FakeS3:
    def __init__(self):
        self.objects = {}

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise MissingObject()
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.objects[(Bucket, Key)] = Body if isinstance(Body, bytes) else Body.read()
        return {"ETag": '"fake"'}

    def delete_objects(self, Bucket, Delete):
        for item in Delete.get("Objects", []):
            self.objects.pop((Bucket, item["Key"]), None)
        return {"Deleted": Delete.get("Objects", [])}


class SlowTransfersS3(FakeS3):
    def get_object(self, Bucket, Key):
        if "/objects/" in Key:
            time.sleep(0.03)
        return super().get_object(Bucket, Key)

    def put_object(self, Bucket, Key, Body, **kwargs):
        if "/objects/" in Key:
            time.sleep(0.03)
        return super().put_object(Bucket, Key, Body, **kwargs)


class B2WorkspaceTests(unittest.TestCase):
    def make_workspace(self, client, root, project_id="project-123"):
        return B2Workspace(client, "test-bucket", project_id, root)

    def test_slow_restore_expires_without_exposing_partial_workspace(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            source.mkdir()
            (source / "one.txt").write_text("one", encoding="utf-8")
            (source / "two.txt").write_text("two", encoding="utf-8")
            self.make_workspace(client, source).publish()

            slow = SlowTransfersS3()
            slow.objects = dict(client.objects)
            root = Path(temporary) / "restored"
            workspace = self.make_workspace(slow, root)
            with self.assertRaises(RuntimeBudgetExpired):
                workspace.restore(deadline=time.monotonic() + 0.01)

            self.assertFalse(root.exists(), "partial restore must not create the live workspace root")
            self.assertFalse(list(Path(temporary).glob(".restored.restore-*")))

    def test_slow_publish_expires_before_manifest_commit(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            target = root / "app.txt"
            target.write_text("version one", encoding="utf-8")
            workspace = self.make_workspace(client, root)
            workspace.publish()
            manifest_before = client.objects[("test-bucket", workspace.manifest_key)]
            target.write_text("version two", encoding="utf-8")

            slow = SlowTransfersS3()
            slow.objects = client.objects
            workspace.client = slow
            with self.assertRaises(RuntimeBudgetExpired):
                workspace.publish(deadline=time.monotonic() + 0.01)

            self.assertEqual(
                slow.objects[("test-bucket", workspace.manifest_key)],
                manifest_before,
                "the prior manifest must remain the committed snapshot",
            )
            committed = json.loads(manifest_before.decode("utf-8"))
            old_key = committed["files"]["app.txt"]["key"]
            self.assertEqual(slow.objects[("test-bucket", old_key)], b"version one")

    def test_from_env_fails_closed_when_b2_credentials_are_missing(self):
        with patch.dict("os.environ", {
            "B2_ACCESS_KEY_ID": "",
            "B2_SECRET_ACCESS_KEY": "",
            "B2_BUCKET": "",
            "B2_ENDPOINT": "",
            "B2_REGION": "",
        }):
            with tempfile.TemporaryDirectory() as temporary:
                with self.assertRaisesRegex(WorkspaceError, "B2 is not configured"):
                    B2Workspace.from_env("project-123", Path(temporary), client=FakeS3())

    def test_from_env_rejects_unsafe_prefix(self):
        with patch.dict("os.environ", {
            "B2_ENDPOINT": "https://s3.us-east-005.backblazeb2.com",
            "B2_REGION": "us-east-005",
            "B2_ACCESS_KEY_ID": "access",
            "B2_SECRET_ACCESS_KEY": "secret",
            "B2_BUCKET": "bucket",
            "B2_PREFIX": "../outside",
        }):
            with tempfile.TemporaryDirectory() as temporary:
                with self.assertRaisesRegex(WorkspaceError, "unsafe path segment"):
                    B2Workspace.from_env("project-123", Path(temporary), client=FakeS3())

    def test_round_trip_restores_content_and_verifies_manifest(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            source.mkdir()
            (source / "src").mkdir()
            (source / "src" / "main.py").write_text("print('hello')\n", encoding="utf-8")
            (source / "README.md").write_text("# Demo\n", encoding="utf-8")
            writer = self.make_workspace(client, source)
            self.assertEqual(writer.publish()["files"], 2)

            restored = self.make_workspace(client, Path(temporary) / "restored")
            self.assertEqual(restored.restore(), 2)
            self.assertEqual(
                (Path(temporary) / "restored" / "src" / "main.py").read_text(encoding="utf-8"),
                "print('hello')\n",
            )

    def test_manifest_is_published_after_content_objects(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            (root / "app.txt").write_text("v1", encoding="utf-8")
            workspace = self.make_workspace(client, root)
            workspace.publish()
            manifest_key = ("test-bucket", workspace.manifest_key)
            manifest_before = client.objects[manifest_key]

            (root / "app.txt").write_text("v2", encoding="utf-8")
            workspace.publish()
            manifest_after = json.loads(client.objects[manifest_key].decode("utf-8"))
            self.assertNotEqual(manifest_before, client.objects[manifest_key])
            self.assertEqual(
                hashlib.sha256(client.objects[("test-bucket", manifest_after["files"]["app.txt"]["key"])]).hexdigest(),
                manifest_after["files"]["app.txt"]["sha256"],
            )

    def test_removed_local_files_are_removed_from_published_manifest(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            (root / "remove.txt").write_text("old", encoding="utf-8")
            workspace = self.make_workspace(client, root)
            workspace.publish()
            old_object_key = workspace.manifest["files"]["remove.txt"]["key"]
            (root / "remove.txt").unlink()
            workspace.publish()
            manifest = json.loads(client.objects[("test-bucket", workspace.manifest_key)].decode("utf-8"))
            self.assertEqual(manifest["files"], {})
            self.assertNotIn(("test-bucket", old_object_key), client.objects)

    def test_sensitive_environment_files_block_publication_but_safe_templates_are_allowed(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            (root / ".env").write_text("SECRET=do-not-upload", encoding="utf-8")
            (root / ".env.example").write_text("PUBLIC=value", encoding="utf-8")
            (root / "app.py").write_text("print('ok')", encoding="utf-8")
            workspace = self.make_workspace(client, root)
            with self.assertRaisesRegex(WorkspaceError, "sensitive file"):
                workspace.publish()
            self.assertNotIn(("test-bucket", workspace.manifest_key), client.objects)
            (root / ".env").unlink()
            workspace.publish()
            manifest = json.loads(client.objects[("test-bucket", workspace.manifest_key)].decode("utf-8"))
            self.assertIn(".env.example", manifest["files"])
            self.assertIn("app.py", manifest["files"])

    def test_private_key_files_are_rejected(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            (root / "server.pem").write_text("PRIVATE KEY", encoding="utf-8")
            with self.assertRaisesRegex(WorkspaceError, "sensitive file"):
                self.make_workspace(client, root).publish()

    def test_restore_rejects_traversal_manifest_before_writing(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.make_workspace(client, Path(temporary) / "workspace")
            document = {
                "schema_version": 1,
                "project_id": "project-123",
                "files": {"../outside.txt": {"key": "x", "sha256": "a" * 64, "size": 1}},
            }
            client.objects[("test-bucket", workspace.manifest_key)] = json.dumps(document).encode("utf-8")
            with self.assertRaises(WorkspaceError):
                workspace.restore()
            self.assertFalse((Path(temporary) / "outside.txt").exists())

    def test_restore_rejects_corrupted_content(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.make_workspace(client, Path(temporary) / "workspace")
            digest = hashlib.sha256(b"expected").hexdigest()
            object_key = f"{workspace.prefix_root}/objects/{digest}"
            client.objects[("test-bucket", object_key)] = b"tampered"
            manifest = {
                "schema_version": 1,
                "project_id": "project-123",
                "files": {"app.txt": {"key": object_key, "sha256": digest, "size": 8}},
            }
            client.objects[("test-bucket", workspace.manifest_key)] = json.dumps(manifest).encode("utf-8")
            with self.assertRaisesRegex(WorkspaceError, "integrity"):
                workspace.restore()

    def test_restore_requires_empty_workspace(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            (root / "unexpected.txt").write_text("existing", encoding="utf-8")
            with self.assertRaisesRegex(WorkspaceError, "empty"):
                self.make_workspace(client, root).restore()

    def test_rejects_symlink_directories(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            outside = Path(temporary) / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_text("private", encoding="utf-8")
            (root / "linked").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(WorkspaceError, "symlink directories"):
                self.make_workspace(client, root).publish()

    def test_manifest_rejects_file_directory_path_conflicts(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.make_workspace(client, Path(temporary) / "workspace")
            digest = hashlib.sha256(b"x").hexdigest()
            object_key = f"{workspace.prefix_root}/objects/{digest}"
            entry = {"key": object_key, "sha256": digest, "size": 1}
            manifest = {
                "schema_version": 1,
                "project_id": "project-123",
                "files": {"app": entry, "app/main.py": entry},
            }
            client.objects[("test-bucket", workspace.manifest_key)] = json.dumps(manifest).encode("utf-8")
            with self.assertRaisesRegex(WorkspaceError, "path conflicts"):
                workspace.restore()

    def test_legacy_migration_copies_only_task_project_files(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "checkout"
            project = root / "final_e2e_acceptance"
            project.mkdir(parents=True)
            (project / "task_store.py").write_text("class TaskStore: pass\n", encoding="utf-8")
            (project / "cli.py").write_text("def main(): pass\n", encoding="utf-8")
            (root / "README.md").write_text("project contract\n", encoding="utf-8")
            (root / "state.json").write_text('{"task_id":"not-project-data"}', encoding="utf-8")
            (root / ".env").write_text("SECRET=hidden", encoding="utf-8")
            (root / "state").mkdir()
            (root / "state" / "private.json").write_text("worker state", encoding="utf-8")
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / ".github" / "workflows" / "agent.yml").write_text("worker workflow", encoding="utf-8")

            workspace = self.make_workspace(client, Path(temporary) / "workspace")
            workspace.restore()
            migrated = migrate_legacy_checkout(
                workspace,
                {
                    "steps": [
                        {"target_file": "final_e2e_acceptance/cli.py", "context_files": ["README.md"]}
                    ]
                },
                root,
            )
            self.assertEqual(migrated, 3)
            self.assertTrue((workspace.root / "final_e2e_acceptance" / "task_store.py").is_file())
            self.assertTrue((workspace.root / "final_e2e_acceptance" / "cli.py").is_file())
            self.assertTrue((workspace.root / "README.md").is_file())
            self.assertFalse((workspace.root / "state.json").exists())
            self.assertFalse((workspace.root / "state").exists())
            self.assertFalse((workspace.root / ".github").exists())
            self.assertFalse((workspace.root / ".env").exists())
            workspace.publish()

    def test_workspace_change_validation_allows_only_planned_paths(self):
        changed = validate_workspace_changes(
            {"README.md": "old"},
            {"README.md": "new", "src/app.py": "hash"},
            {"README.md", "src/app.py"},
        )
        self.assertEqual(changed, {"README.md", "src/app.py"})

    def test_workspace_change_validation_rejects_unplanned_new_or_modified_files(self):
        with self.assertRaisesRegex(WorkspaceError, "outside planned deliverables"):
            validate_workspace_changes(
                {"README.md": "old"},
                {"README.md": "new", "secrets.txt": "hash"},
                {"README.md"},
            )

    def test_legacy_migration_remains_pending_after_project_id_is_persisted(self):
        self.assertTrue(requires_legacy_migration({"task_id": "legacy-task"}))
        self.assertTrue(requires_legacy_migration({
            "task_id": "legacy-task",
            "project_id": "legacy-task",
            "legacy_workspace_migration_pending": True,
        }))
        self.assertFalse(requires_legacy_migration({
            "task_id": "new-task",
            "project_id": "project-123",
            "legacy_workspace_migration_pending": False,
        }))

    def test_workspace_path_policy_blocks_runtime_and_secret_paths(self):
        for value in ("node_modules/pkg/index.js", "dist/app.js", ".git/config", ".env", "private.pem"):
            with self.subTest(value=value):
                self.assertTrue(is_reserved_workspace_path(value))
        for value in ("src/app.py", ".github/workflows/deploy.yml", ".env.example", "state/store.json"):
            with self.subTest(value=value):
                self.assertFalse(is_reserved_workspace_path(value))

    def test_rejects_unsafe_project_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(WorkspaceError):
                self.make_workspace(FakeS3(), Path(temporary), "../other-project")


if __name__ == "__main__":
    unittest.main()
