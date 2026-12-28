"""
Unit tests for app.im.groups module.
"""


from app.im.groups import Group
from app.im.user_groups import UserGroup


class TestUserGroup:
    """Test cases for UserGroup class."""

    def test_user_group_creation(self):
        group = UserGroup("test_group", ["user1", "user2"])

        assert group.name == "test_group"
        assert group.users == ["user1", "user2"]

    def test_user_group_with_empty_users(self):
        group = UserGroup("empty_group", [])

        assert group.name == "empty_group"
        assert group.users == []

    def test_user_group_with_single_user(self):
        group = UserGroup("single_group", ["user1"])

        assert group.name == "single_group"
        assert group.users == ["user1"]
        assert len(group.users) == 1


def test_user_group_serializes_declared_names():
    assert UserGroup("ops", ["alice", "bob"]).serialize() == {"users": ["alice", "bob"]}


class TestGroup:
    """Test cases for Group class."""

    def test_group_creation_with_all_fields(self):
        """Test creating a Group instance with all fields."""
        group = Group(
            config_name="test_group",
            name="Real Group Name",
            id_="G123456",
            exists=True
        )

        assert group.config_name == "test_group"
        assert group.name == "Real Group Name"
        assert group.id == "G123456"
        assert group.exists is True
        assert group.defined is True

    def test_group_creation_minimal(self):
        """Test creating a Group instance with minimal fields."""
        group = Group(config_name="test_group")

        assert group.config_name == "test_group"
        assert group.name is None
        assert group.id is None
        assert group.exists is False
        assert group.defined is True

    def test_group_repr_with_name(self):
        """Test __repr__ when group has real name from API."""
        group = Group(
            config_name="config_group",
            name="API Group Name",
            id_="G123",
            exists=True
        )

        assert repr(group) == "API Group Name"

    def test_group_repr_without_name(self):
        """Test __repr__ when group has no real name (falls back to config_name)."""
        group = Group(
            config_name="config_group",
            id_="G123",
            exists=False
        )

        assert repr(group) == "config_group"

    def test_group_with_existing_id_but_no_name(self):
        """Test group that exists but name wasn't fetched."""
        group = Group(
            config_name="test_group",
            name=None,
            id_="G123",
            exists=True
        )

        assert group.config_name == "test_group"
        assert group.name is None
        assert group.id == "G123"
        assert group.exists is True
        assert repr(group) == "test_group"  # Falls back to config_name

    def test_group_serialize_keeps_configured_id_when_missing(self):
        group = Group(
            config_name="group_1",
            name=None,
            id_="S0A3WML2S7P",
            exists=False,
        )

        assert group.serialize() == {
            "exists": False,
            "id": "S0A3WML2S7P",
        }
