import tempfile
import unittest
import uuid
import json
from pathlib import Path

from evipick_agent.runtime.identity import bind_cli_identity, resolve_cli_identity


class CLIIdentityTests(unittest.TestCase):
    def test_local_profile_is_stable_and_not_claimed_as_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = resolve_cli_identity("work", environ={}, identity_root=root)
            second = resolve_cli_identity("work", environ={}, identity_root=root)
            self.assertEqual(first.user_id, second.user_id)
            self.assertFalse(first.verified)
            self.assertEqual(first.profile, "work")
            uuid.UUID(first.user_id)

    def test_environment_override_requires_uuid(self):
        value = str(uuid.uuid4())
        identity = resolve_cli_identity(
            environ={"EVIPICK_CLI_USER_ID": value},
            identity_root=Path("/unused"),
        )
        self.assertEqual(identity.user_id, value)
        with self.assertRaises(ValueError):
            resolve_cli_identity(
                environ={"EVIPICK_CLI_USER_ID": "admin"},
                identity_root=Path("/unused"),
            )

    def test_profile_path_cannot_escape_identity_directory(self):
        with self.assertRaises(ValueError):
            resolve_cli_identity("../other", environ={}, identity_root=Path("/tmp"))

    def test_local_profile_cannot_claim_verified_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.mkdir(parents=True, exist_ok=True)
            (root / "default.json").write_text(
                json.dumps({"user_id": str(uuid.uuid4()), "verified": True}),
                encoding="utf-8",
            )
            identity = resolve_cli_identity("default", environ={}, identity_root=root)
            self.assertFalse(identity.verified)

    def test_local_identity_can_be_mapped_to_internal_user(self):
        class Repository:
            def resolve_or_create(self, provider, external_subject):
                self.call = (provider, external_subject)
                return "0c047e8a-2591-497f-81c8-842d56bfc890"

        with tempfile.TemporaryDirectory() as directory:
            local = resolve_cli_identity(
                "work", environ={}, identity_root=Path(directory)
            )
        repository = Repository()
        mapped = bind_cli_identity(local, repository)
        self.assertEqual(repository.call, ("cli_local", local.user_id))
        self.assertEqual(mapped.user_id, "0c047e8a-2591-497f-81c8-842d56bfc890")
        self.assertFalse(mapped.verified)


if __name__ == "__main__":
    unittest.main()
